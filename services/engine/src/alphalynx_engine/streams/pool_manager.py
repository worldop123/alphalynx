"""私有数据流连接池管理器：一致性哈希分片、Redis 分布式锁、60s REST 校对与动态增减连接。"""

import asyncio
import bisect
import contextlib
import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import Bot, ExchangeAccount
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.logging import bind_log_context, get_logger
from alphalynx_shared.types import ZERO, from_utc_ms, to_utc_ms, utc_now
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.ssot import (
    extract_usdt_equity_from_balances,
    fetch_account_bills_compat,
    fetch_all_open_orders_compat,
    fetch_all_wallets_compat,
    merge_balance_delta,
    merge_open_orders_snapshot,
    normalize_order_dict,
    symbol_match_key,
)
from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError, ExchangeMaintenanceError
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_engine.realtime.events import channel_for_user, serialize_decimal_payload
from alphalynx_engine.realtime.normalizer import (
    AccountStateSnapshotStore,
    EventNormalizer,
    StandardRealtimeEvent,
)
from alphalynx_engine.streams.binance_ws import BinancePrivateStreamClient, ParsedPrivateMessage
from alphalynx_engine.streams.ccxt_pro_ws import CcxtProPrivateStreamClient
from alphalynx_engine.streams.metrics import (
    PRIVATE_ACTIVE_CONNECTIONS,
    PRIVATE_RECONCILE_DIFFS_TOTAL,
    PRIVATE_WS_RECONNECT_TOTAL,
)
from alphalynx_engine.streams.okx_ws import OkxPrivateStreamClient

logger = get_logger(__name__)

_RELEASE_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) else return 0 end"
)


class ConsistentHashRing:
    """基于虚拟节点的一致性哈希环，将 account_id 稳定分片到多个 engine 进程。"""

    def __init__(self, nodes: list[str], *, replicas: int = 64) -> None:
        if not nodes:
            raise ValueError("一致性哈希节点列表不能为空")
        self._ring: list[tuple[int, str]] = []
        self._keys: list[int] = []
        for node in sorted(set(nodes)):
            for idx in range(replicas):
                digest = hashlib.sha256(f"{node}#{idx}".encode()).digest()
                token = int.from_bytes(digest[:8], "big")
                self._ring.append((token, node))
        self._ring.sort(key=lambda item: item[0])
        self._keys = [item[0] for item in self._ring]

    def get_node(self, key: str) -> str:
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        token = int.from_bytes(digest[:8], "big")
        pos = bisect.bisect_left(self._keys, token)
        if pos >= len(self._ring):
            pos = 0
        return self._ring[pos][1]


class RedisDistributedLock:
    """基于 Redis SET NX EX + Lua 安全释放的账户唯一连接分布式锁。"""

    def __init__(
        self,
        redis_client: Redis,
        key: str,
        owner: str,
        *,
        ttl_seconds: int = 30,
    ) -> None:
        self._redis = redis_client
        self._key = key
        self._owner = owner
        self._ttl = ttl_seconds

    async def acquire(self) -> bool:
        ok = await self._redis.set(self._key, self._owner, nx=True, ex=self._ttl)
        return bool(ok)

    async def refresh(self) -> bool:
        current = await self._redis.get(self._key)
        curr_str = current.decode("utf-8") if isinstance(current, bytes) else current
        if curr_str != self._owner:
            return False
        await self._redis.set(self._key, self._owner, ex=self._ttl)
        return True

    async def release(self) -> None:
        with contextlib.suppress(Exception):
            await self._redis.eval(_RELEASE_LUA, 1, self._key, self._owner)  # type: ignore[misc]


@dataclass(slots=True)
class _RunningWorker:
    account: ExchangeAccount
    stop_event: asyncio.Event
    task: asyncio.Task[None]


EventCallback = Callable[[StandardRealtimeEvent], Awaitable[None]]
WsClientFactory = Callable[
    [ExchangeAccount, str, str, str | None],
    list[Any],
]
RestAdapterFactory = Callable[[ExchangeAccount, str, str, str | None], ExchangeAdapter]


class PrivateStreamPoolManager:
    """多进程一致性哈希分片 + Redis 锁 + 全量/增量私有 WS 连接池管理器。"""

    def __init__(
        self,
        *,
        worker_id: str,
        cluster_nodes: list[str],
        redis_client: Redis,
        decryptor: EngineAccountDecryptor,
        normalizer: EventNormalizer,
        snapshots: AccountStateSnapshotStore,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        reconcile_interval_seconds: float = 60.0,
        wallet_scan_interval_seconds: float = 20.0,
        bills_interval_seconds: float = 600.0,
        lock_ttl_seconds: int = 60,
        reconnect_base_delay: float = 0.5,
        ws_client_factory: WsClientFactory | None = None,
        rest_adapter_factory: RestAdapterFactory | None = None,
        on_event: EventCallback | None = None,
    ) -> None:
        self.worker_id = worker_id
        self._ring = ConsistentHashRing(cluster_nodes)
        self._redis = redis_client
        self._decryptor = decryptor
        self._normalizer = normalizer
        self._snapshots = snapshots
        self._session_factory = session_factory
        self._reconcile_interval = reconcile_interval_seconds
        self._wallet_scan_interval = wallet_scan_interval_seconds
        self._bills_interval = bills_interval_seconds
        self._lock_ttl = lock_ttl_seconds
        self._reconnect_base = reconnect_base_delay
        self._ws_client_factory = ws_client_factory
        self._rest_adapter_factory = rest_adapter_factory
        self._on_event = on_event
        self._workers: dict[str, _RunningWorker] = {}
        self._lock = asyncio.Lock()
        self._reconcile_locks: dict[str, asyncio.Lock] = {}
        self._last_msg_ts_ms: dict[str, int] = {}
        self._last_reconcile_ts_ms: dict[str, int] = {}
        self._last_bill_ts_ms: dict[str, int] = {}
        self._seen_trade_ids: dict[str, set[str]] = {}
        self._bot_prefixes: dict[str, dict[str, str]] = {}
        self._account_adapters: dict[str, tuple[ExchangeAccount, ExchangeAdapter]] = {}

    def owns_account(self, account_id: str) -> bool:
        """判断当前 worker 节点是否负责托管指定 account_id。"""
        return self._ring.get_node(account_id) == self.worker_id

    def active_account_ids(self) -> set[str]:
        return set(self._workers.keys())

    async def sync_accounts(self, accounts: list[ExchangeAccount]) -> None:
        """根据最新 active ExchangeAccount 列表动态增减当前分片的私有 WS 连接。"""
        desired: dict[str, ExchangeAccount] = {}
        for acc in accounts:
            acc_id = str(acc.id)
            if acc.status != "active":
                continue
            if acc.env not in {
                AccountEnvironment.LIVE.value,
                AccountEnvironment.DEMO.value,
                AccountEnvironment.TESTNET.value,
            }:
                continue
            if self.owns_account(acc_id):
                desired[acc_id] = acc

        async with self._lock:
            to_stop = [aid for aid in self._workers if aid not in desired]
            to_start = [acc for aid, acc in desired.items() if aid not in self._workers]

        for aid in to_stop:
            await self.remove_account(aid)
        for acc in to_start:
            await self.add_account(acc)

    async def add_account(self, account: ExchangeAccount) -> bool:
        """为单个活跃交易所账户启动私有数据流工作协程。"""
        acc_id = str(account.id)
        if not self.owns_account(acc_id) or account.status != "active":
            return False
        async with self._lock:
            if acc_id in self._workers:
                return False
            stop_ev = asyncio.Event()
            task = asyncio.create_task(
                self._account_supervisor(account, stop_ev),
                name=f"private-ws:{account.exchange}:{account.env}:{acc_id}",
            )
            self._workers[acc_id] = _RunningWorker(account=account, stop_event=stop_ev, task=task)
            return True

    async def remove_account(self, account_id: str) -> bool:
        """停止并移除指定账户的私有 WS 连接。"""
        async with self._lock:
            worker = self._workers.pop(account_id, None)
        if worker is None:
            return False
        worker.stop_event.set()
        worker.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker.task
        return True

    def _build_rest_adapter(
        self,
        account: ExchangeAccount,
        api_key: str,
        api_secret: str,
        passphrase: str | None,
    ) -> ExchangeAdapter:
        if self._rest_adapter_factory is not None:
            return self._rest_adapter_factory(account, api_key, api_secret, passphrase)
        return ExchangeAdapterFactory.create(
            account.exchange,
            env=account.env,
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            user_id=str(account.user_id),
        )

    def _build_ws_clients(
        self,
        account: ExchangeAccount,
        api_key: str,
        api_secret: str,
        passphrase: str | None,
    ) -> list[Any]:
        if self._ws_client_factory is not None:
            return self._ws_client_factory(account, api_key, api_secret, passphrase)

        ex = account.exchange.strip().lower()
        env = AccountEnvironment(account.env)
        if ex == "binance":
            return [
                BinancePrivateStreamClient(env=env, api_key=api_key, scope="spot"),
                BinancePrivateStreamClient(env=env, api_key=api_key, scope="usdm"),
            ]
        if ex == "okx":
            return [
                OkxPrivateStreamClient(
                    env=env,
                    api_key=api_key,
                    api_secret=api_secret,
                    passphrase=passphrase or "",
                )
            ]
        return [
            CcxtProPrivateStreamClient(
                exchange=ex,
                env=env,
                api_key=api_key,
                api_secret=api_secret,
                passphrase=passphrase,
            )
        ]

    async def _emit_and_notify(
        self,
        *,
        account: ExchangeAccount,
        event_type: str,
        exchange_ts: int,
        symbol: str | None,
        payload: dict[str, Any],
        snapshot_section: str | None = None,
        snapshot_data: Any | None = None,
    ) -> StandardRealtimeEvent:
        std = await self._normalizer.emit(
            event_type=event_type,
            exchange=account.exchange,
            env=account.env,
            channel=channel_for_user(str(account.user_id)),
            payload={
                "account_id": str(account.id),
                "exchange": account.exchange,
                "env": account.env,
                **payload,
            },
            exchange_ts=exchange_ts,
            account_id=str(account.id),
            symbol=symbol,
            user_id=str(account.user_id),
            snapshot_section=snapshot_section,
            snapshot_data=snapshot_data,
        )
        if self._on_event is not None:
            await self._on_event(std)
        return std

    def _get_reconcile_lock(self, acc_id: str) -> asyncio.Lock:
        return self._reconcile_locks.setdefault(acc_id, asyncio.Lock())

    async def _refresh_bot_prefixes(self, user_id: str) -> dict[str, str]:
        """从数据库加载用户机器人 ID 前缀映射，用于精确识别 ALX_{bot10}_{rand8} 订单归属。"""
        mapping = dict(self._bot_prefixes.get(user_id, {}))
        if self._session_factory is not None:
            with contextlib.suppress(Exception):
                async with self._session_factory() as session:
                    rows = (
                        await session.scalars(select(Bot.id).where(Bot.user_id == user_id))
                    ).all()
                    for bid in rows:
                        s = str(bid)
                        prefix = "".join(ch for ch in s if ch.isalnum())[:10]
                        if prefix:
                            mapping[prefix] = s
                self._bot_prefixes[user_id] = mapping
        return mapping

    async def _publish_health_status(
        self,
        account: ExchangeAccount,
        *,
        ws_status: str,
        last_error: str | None = None,
        reconnect_attempts: int = 0,
    ) -> None:
        """真实上报并持久化账户私有 WS 与对账健康度（绝不伪装绿灯）。"""
        acc_id = str(account.id)
        now_ms = to_utc_ms(utc_now())
        health = {
            "account_id": acc_id,
            "exchange": account.exchange,
            "env": account.env,
            "label": account.label,
            "ws_status": ws_status,
            "last_msg_ts_ms": self._last_msg_ts_ms.get(acc_id, 0),
            "last_reconcile_ts_ms": self._last_reconcile_ts_ms.get(acc_id, 0),
            "last_error": last_error,
            "reconnect_attempts": reconnect_attempts,
            "updated_at_ms": now_ms,
        }
        await self._snapshots.set_section(acc_id, "health", health, exchange_ts=now_ms)
        if self._session_factory is not None:
            with contextlib.suppress(Exception):
                async with self._session_factory() as session, session.begin():
                    perm = dict(account.permissions or {})
                    perm["sync_health"] = health
                    await session.execute(
                        update(ExchangeAccount)
                        .where(ExchangeAccount.id == account.id)
                        .values(
                            last_checked_at=utc_now(),
                            permissions=perm,
                            status=("invalid" if ws_status == "invalid" else account.status),
                        )
                    )
        await self._emit_and_notify(
            account=account,
            event_type="private_stream_status",
            exchange_ts=now_ms,
            symbol=None,
            payload=health,
            snapshot_section="health",
            snapshot_data=health,
        )

    async def _persist_account_cached_equity(
        self,
        account: ExchangeAccount,
        balances: Any,
        all_wallets: list[dict[str, Any]] | None = None,
    ) -> None:
        """将交易所真实同步到的净值与多钱包汇总写回 ExchangeAccount.permissions。"""
        if self._session_factory is None:
            return
        total_eq = extract_usdt_equity_from_balances(balances)
        if all_wallets:
            wallet_sum = extract_usdt_equity_from_balances(all_wallets)
            if wallet_sum > total_eq:
                total_eq = wallet_sum
        with contextlib.suppress(Exception):
            async with self._session_factory() as session, session.begin():
                perm = dict(account.permissions or {})
                perm["cached_equity_usdt"] = format(total_eq, "f")
                perm["last_synced_at_ms"] = to_utc_ms(utc_now())
                if all_wallets is not None:
                    perm["all_wallets"] = all_wallets
                account.permissions = perm
                await session.execute(
                    update(ExchangeAccount)
                    .where(ExchangeAccount.id == account.id)
                    .values(permissions=perm, last_checked_at=utc_now())
                )

    async def _sync_all_wallets_once(
        self,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
    ) -> list[dict[str, Any]]:
        """全钱包余额扫描（交易 + 资金账户 + 合约 + 理财），发现充值/划转即时通知。"""
        acc_id = str(account.id)
        wallet_items = await fetch_all_wallets_compat(adapter)
        now_ms = to_utc_ms(utc_now())
        serialized = serialize_decimal_payload(wallet_items)
        prev_sec = await self._snapshots.get_section(acc_id, "all_wallets")
        prev_wallets = prev_sec.get("data") if prev_sec else None

        await self._snapshots.set_section(acc_id, "all_wallets", serialized, exchange_ts=now_ms)
        if prev_wallets is not None and prev_wallets != serialized:
            await self._emit_and_notify(
                account=account,
                event_type="wallet_balance_changed",
                exchange_ts=now_ms,
                symbol=None,
                payload={"wallets": serialized, "reason": "WALLET_SCAN_DIFF"},
                snapshot_section="all_wallets",
                snapshot_data=serialized,
            )
        bal_sec = await self._snapshots.get_section(acc_id, "balances")
        await self._persist_account_cached_equity(
            account, bal_sec.get("data") if bal_sec else {}, serialized
        )
        return serialized

    async def _sync_account_bills_once(
        self,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
        *,
        since_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """拉取资金费、强平清算、ADL、交割与返佣等非交易真实流水。"""
        acc_id = str(account.id)
        effective_since = since_ms if since_ms is not None else self._last_bill_ts_ms.get(acc_id)
        since_dt: datetime | None = from_utc_ms(effective_since) if effective_since else None
        bills = await fetch_account_bills_compat(adapter, since=since_dt, limit=100)
        if not bills:
            return []
        now_ms = to_utc_ms(utc_now())
        serialized = serialize_decimal_payload(bills)
        latest_ts = max(
            (to_utc_ms(b.timestamp) if b.timestamp is not None else now_ms for b in bills),
            default=now_ms,
        )
        self._last_bill_ts_ms[acc_id] = max(self._last_bill_ts_ms.get(acc_id, 0), latest_ts)
        await self._emit_and_notify(
            account=account,
            event_type="account_bills_synced",
            exchange_ts=now_ms,
            symbol=None,
            payload={"bills": serialized},
            snapshot_section="bills",
            snapshot_data=serialized,
        )
        return serialized

    async def _pull_rest_snapshot(
        self,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """用 REST 拉取最新余额、全钱包、持仓与全部活跃挂单并刷新 Redis 账户快照。"""
        acc_id = str(account.id)
        prefix_map = await self._refresh_bot_prefixes(str(account.user_id))
        balances_map, positions_list, open_orders_list = await asyncio.gather(
            adapter.fetch_balance(),
            adapter.fetch_positions(),
            fetch_all_open_orders_compat(adapter),
        )
        now_ms = to_utc_ms(utc_now())
        data_source = f"{account.exchange}_{account.env}_rest"
        bal_dict = serialize_decimal_payload(balances_map)
        pos_list = [
            {**row, "data_source": data_source, "synced_at_ms": now_ms}
            if isinstance(row, dict)
            else row
            for row in serialize_decimal_payload(positions_list)
        ]
        ord_list = [
            normalize_order_dict(
                row,
                bot_id_by_prefix=prefix_map,
                data_source=data_source,
                synced_at_ms=now_ms,
            )
            for row in serialize_decimal_payload(open_orders_list)
        ]

        await self._emit_and_notify(
            account=account,
            event_type="balance_snapshot",
            exchange_ts=now_ms,
            symbol=None,
            payload={"balances": bal_dict, "data_source": data_source},
            snapshot_section="balances",
            snapshot_data=bal_dict,
        )
        await self._emit_and_notify(
            account=account,
            event_type="position_snapshot",
            exchange_ts=now_ms,
            symbol=None,
            payload={"positions": pos_list, "data_source": data_source},
            snapshot_section="positions",
            snapshot_data=pos_list,
        )
        await self._emit_and_notify(
            account=account,
            event_type="order_snapshot",
            exchange_ts=now_ms,
            symbol=None,
            payload={"open_orders": ord_list, "data_source": data_source},
            snapshot_section="open_orders",
            snapshot_data=ord_list,
        )
        self._last_reconcile_ts_ms[acc_id] = now_ms
        with contextlib.suppress(Exception):
            await self._sync_all_wallets_once(account, adapter)
        return bal_dict, pos_list, ord_list

    async def reconcile_account_once(
        self,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
        *,
        since_ms: int | None = None,
        pull_bills: bool = False,
    ) -> int:
        """全量 REST 校对：对比 Redis 账户快照、补齐断线窗口缺失成交与流水，发现差异自动修正。"""
        acc_id = str(account.id)
        async with self._get_reconcile_lock(acc_id):
            cached = await self._snapshots.get_full_account_snapshot(acc_id)
            prefix_map = await self._refresh_bot_prefixes(str(account.user_id))
            since_dt = from_utc_ms(since_ms) if since_ms is not None else None
            balances_map, positions_list, open_orders_list, recent_trades = await asyncio.gather(
                adapter.fetch_balance(),
                adapter.fetch_positions(),
                fetch_all_open_orders_compat(adapter),
                adapter.fetch_my_trades(since=since_dt, limit=100),
            )
            now_ms = to_utc_ms(utc_now())
            data_source = f"{account.exchange}_{account.env}_rest"
            rest_bal = serialize_decimal_payload(balances_map)
            rest_pos = [
                {**row, "data_source": data_source, "synced_at_ms": now_ms}
                if isinstance(row, dict)
                else row
                for row in serialize_decimal_payload(positions_list)
            ]
            rest_ord = [
                normalize_order_dict(
                    row,
                    bot_id_by_prefix=prefix_map,
                    data_source=data_source,
                    synced_at_ms=now_ms,
                )
                for row in serialize_decimal_payload(open_orders_list)
            ]

            def _strip_meta(rows: Any) -> Any:
                if not isinstance(rows, list):
                    return rows
                return [
                    {k: v for k, v in r.items() if k not in {"synced_at_ms", "data_source"}}
                    if isinstance(r, dict)
                    else r
                    for r in rows
                ]

            diffs_found = 0
            if cached.get("balances") != rest_bal:
                diffs_found += 1
                PRIVATE_RECONCILE_DIFFS_TOTAL.labels(
                    exchange=account.exchange, diff_type="balance"
                ).inc()
                await self._emit_and_notify(
                    account=account,
                    event_type="balance_reconciled",
                    exchange_ts=now_ms,
                    symbol=None,
                    payload={"balances": rest_bal, "data_source": data_source},
                    snapshot_section="balances",
                    snapshot_data=rest_bal,
                )

            if _strip_meta(cached.get("positions")) != _strip_meta(rest_pos):
                diffs_found += 1
                PRIVATE_RECONCILE_DIFFS_TOTAL.labels(
                    exchange=account.exchange, diff_type="position"
                ).inc()
                await self._emit_and_notify(
                    account=account,
                    event_type="position_reconciled",
                    exchange_ts=now_ms,
                    symbol=None,
                    payload={"positions": rest_pos, "data_source": data_source},
                    snapshot_section="positions",
                    snapshot_data=rest_pos,
                )

            if _strip_meta(cached.get("open_orders")) != _strip_meta(rest_ord):
                diffs_found += 1
                PRIVATE_RECONCILE_DIFFS_TOTAL.labels(
                    exchange=account.exchange, diff_type="order"
                ).inc()
                await self._emit_and_notify(
                    account=account,
                    event_type="order_reconciled",
                    exchange_ts=now_ms,
                    symbol=None,
                    payload={"open_orders": rest_ord, "data_source": data_source},
                    snapshot_section="open_orders",
                    snapshot_data=rest_ord,
                )

            seen_trades = self._seen_trade_ids.setdefault(acc_id, set())
            for tr in recent_trades:
                if tr.trade_id and tr.trade_id not in seen_trades:
                    seen_trades.add(tr.trade_id)
                    if since_ms is not None:
                        diffs_found += 1
                        await self._emit_and_notify(
                            account=account,
                            event_type="trade_fill",
                            exchange_ts=to_utc_ms(tr.timestamp),
                            symbol=tr.symbol,
                            payload={
                                "trade_id": tr.trade_id,
                                "order_id": tr.order_id,
                                "client_order_id": (tr.raw or {}).get("clientOrderId")
                                or (tr.raw or {}).get("clOrdId"),
                                "symbol": tr.symbol,
                                "side": tr.side.value,
                                "price": str(tr.price),
                                "amount": str(tr.amount),
                                "fee": str(tr.fee),
                                "fee_currency": tr.fee_currency,
                                "realized_pnl": str((tr.raw or {}).get("realizedPnl") or "0"),
                                "reconciled": True,
                            },
                        )

            if pull_bills:
                with contextlib.suppress(Exception):
                    await self._sync_account_bills_once(account, adapter, since_ms=since_ms)

            self._last_reconcile_ts_ms[acc_id] = now_ms
            with contextlib.suppress(Exception):
                await self._sync_all_wallets_once(account, adapter)

            if diffs_found > 0:
                logger.warning(
                    "private_stream_reconcile_diff_corrected",
                    account_id=acc_id,
                    exchange=account.exchange,
                    diffs_found=diffs_found,
                )
            return diffs_found

    async def force_sync_account(self, account_id: str) -> int | None:
        """供 API 或运维命令立即触发指定账户的全量 REST 同步与对账。"""
        entry = self._account_adapters.get(account_id)
        if entry is None:
            return None
        account, adapter = entry
        return await self.reconcile_account_once(account, adapter, pull_bills=True)

    async def _handle_parsed_message(
        self,
        account: ExchangeAccount,
        msg: ParsedPrivateMessage,
        adapter: ExchangeAdapter | None = None,
    ) -> None:
        acc_id = str(account.id)
        now_ms = to_utc_ms(utc_now())
        self._last_msg_ts_ms[acc_id] = now_ms
        data_source = f"{account.exchange}_{account.env}_ws"

        if msg.event_type == "order_update":
            raw_order = msg.payload.get("order") or msg.payload
            prefix_map = await self._refresh_bot_prefixes(str(account.user_id))
            open_sec = await self._snapshots.get_section(acc_id, "open_orders")
            existing_open = open_sec.get("data") if open_sec else []
            merged_open = merge_open_orders_snapshot(
                existing_open if isinstance(existing_open, list) else [],
                [raw_order],
                bot_id_by_prefix=prefix_map,
                data_source=data_source,
                synced_at_ms=now_ms,
            )
            norm_ord = normalize_order_dict(
                raw_order,
                bot_id_by_prefix=prefix_map,
                data_source=data_source,
                synced_at_ms=now_ms,
            )
            ev_name = "manual_order_sync" if norm_ord["is_manual"] else "order_update"
            await self._emit_and_notify(
                account=account,
                event_type=ev_name,
                exchange_ts=msg.exchange_ts,
                symbol=msg.symbol,
                payload={
                    "order": norm_ord,
                    "open_orders": merged_open,
                    "is_manual": norm_ord["is_manual"],
                    "source_label": norm_ord["source_label"],
                    "data_source": data_source,
                },
                snapshot_section="open_orders",
                snapshot_data=merged_open,
            )
            return

        if msg.event_type == "balance_delta":
            bal_sec = await self._snapshots.get_section(acc_id, "balances")
            merged_bal = merge_balance_delta(
                bal_sec.get("data") if bal_sec else {},
                currency=str(msg.payload.get("currency") or "USDT"),
                delta=Decimal(str(msg.payload.get("delta") or "0")),
                synced_at_ms=now_ms,
            )
            await self._emit_and_notify(
                account=account,
                event_type="wallet_transfer_detected",
                exchange_ts=msg.exchange_ts,
                symbol=None,
                payload={
                    "currency": msg.payload.get("currency"),
                    "delta": str(msg.payload.get("delta")),
                    "reason": msg.payload.get("reason", "DEPOSIT_OR_TRANSFER"),
                    "balances": merged_bal,
                    "data_source": data_source,
                },
                snapshot_section="balances",
                snapshot_data=merged_bal,
            )
            if adapter is not None:
                with contextlib.suppress(Exception):
                    await self._sync_all_wallets_once(account, adapter)
            return

        if msg.event_type == "account_ledger_trigger":
            if adapter is not None:
                with contextlib.suppress(Exception):
                    await self._sync_account_bills_once(account, adapter)
                    await self._sync_all_wallets_once(account, adapter)
            return

        if msg.event_type == "trade_fill":
            tid = str(msg.payload.get("trade_id") or "")
            if tid:
                self._seen_trade_ids.setdefault(acc_id, set()).add(tid)
            prefix_map = await self._refresh_bot_prefixes(str(account.user_id))
            norm_ord = normalize_order_dict(
                {"client_order_id": msg.payload.get("client_order_id")},
                bot_id_by_prefix=prefix_map,
                data_source=data_source,
            )
            await self._emit_and_notify(
                account=account,
                event_type="trade_fill",
                exchange_ts=msg.exchange_ts,
                symbol=msg.symbol,
                payload={
                    **msg.payload,
                    "is_manual": norm_ord["is_manual"],
                    "source_kind": norm_ord["source_kind"],
                    "bot_id": norm_ord["bot_id"],
                    "data_source": data_source,
                },
            )
            return

        payload_out = {**msg.payload, "data_source": data_source}
        if msg.event_type == "position_update" and isinstance(msg.payload.get("positions"), list):
            mkts_cache = getattr(adapter, "_markets_cache", None)
            if isinstance(mkts_cache, dict) and mkts_cache:
                by_key = {symbol_match_key(k): v for k, v in mkts_cache.items()}
                enriched_pos: list[dict[str, Any]] = []
                for p in msg.payload["positions"]:
                    if not isinstance(p, dict):
                        continue
                    row = dict(p)
                    pk = symbol_match_key(str(row.get("symbol") or ""))
                    mkt = mkts_cache.get(str(row.get("symbol") or "")) or by_key.get(pk)
                    if mkt is not None and mkt.contract_size > ZERO and "contract_size" not in row:
                        row["contract_size"] = str(mkt.contract_size)
                    if pk and row.get("symbol") != pk and mkt is not None:
                        row["symbol"] = mkt.symbol
                    enriched_pos.append(row)
                payload_out["positions"] = enriched_pos
        section_map = {
            "balance_update": ("balances", payload_out.get("balances")),
            "position_update": ("positions", payload_out.get("positions")),
        }
        sec_info = section_map.get(msg.event_type)
        await self._emit_and_notify(
            account=account,
            event_type=msg.event_type,
            exchange_ts=msg.exchange_ts,
            symbol=msg.symbol,
            payload=payload_out,
            snapshot_section=sec_info[0] if sec_info else None,
            snapshot_data=sec_info[1] if sec_info else None,
        )
        if msg.event_type == "balance_update":
            await self._persist_account_cached_equity(account, msg.payload.get("balances"))

    async def _mark_account_invalid(
        self,
        account: ExchangeAccount,
        reason: str,
    ) -> None:
        account.status = "invalid"
        if self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                await session.execute(
                    update(ExchangeAccount)
                    .where(ExchangeAccount.id == account.id)
                    .values(status="invalid")
                )
        await self._emit_and_notify(
            account=account,
            event_type="api_key_invalid",
            exchange_ts=to_utc_ms(utc_now()),
            symbol=None,
            payload={
                "account_id": str(account.id),
                "exchange": account.exchange,
                "label": account.label,
                "reason": reason,
            },
        )
        logger.error(
            "private_stream_api_key_invalidated",
            account_id=str(account.id),
            user_id=str(account.user_id),
            exchange=account.exchange,
        )

    async def _account_supervisor(
        self,
        account: ExchangeAccount,
        stop_event: asyncio.Event,
    ) -> None:
        acc_id = str(account.id)
        lock = RedisDistributedLock(
            self._redis,
            f"lock:private_ws:{acc_id}",
            self.worker_id,
            ttl_seconds=self._lock_ttl,
        )
        acquired = await lock.acquire()
        if not acquired:
            logger.info("private_stream_lock_held_elsewhere", account_id=acc_id)
            return

        adapter: ExchangeAdapter | None = None
        ws_clients: list[Any] = []
        connected_inc = False

        try:
            with bind_log_context(user_id=str(account.user_id)):
                secret = await self._decryptor.decrypt_account(account)
                adapter = self._build_rest_adapter(
                    account, secret.api_key, secret.api_secret, secret.passphrase
                )
                self._account_adapters[acc_id] = (account, adapter)
                ws_clients = self._build_ws_clients(
                    account, secret.api_key, secret.api_secret, secret.passphrase
                )

                PRIVATE_ACTIVE_CONNECTIONS.labels(exchange=account.exchange, env=account.env).inc()
                connected_inc = True

                attempt = 0
                has_connected_once = False
                session_started_at = 0.0
                while not stop_event.is_set():
                    try:
                        # 确保持有分布式锁：若此前因长耗时 REST 对账导致本地 TTL 过期（键已空），主动重新抢锁而非死循环报 lost_redis
                        if not await lock.refresh():
                            reacquired = await lock.acquire()
                            if not reacquired:
                                logger.info("private_stream_lock_held_elsewhere", account_id=acc_id)
                                break
                        if not has_connected_once:
                            await self._pull_rest_snapshot(account, adapter)
                            with contextlib.suppress(Exception):
                                await self._sync_account_bills_once(account, adapter)
                            has_connected_once = True
                        else:
                            # 断线重连防漏单闭环：恢复增量前先加锁按断线时间窗口全量 REST 对账追平
                            last_seen = self._last_msg_ts_ms.get(acc_id)
                            since_window = max(0, last_seen - 5000) if last_seen else None
                            await self.reconcile_account_once(
                                account,
                                adapter,
                                since_ms=since_window,
                                pull_bills=True,
                            )
                        await lock.refresh()
                        await self._publish_health_status(
                            account,
                            ws_status="connected",
                            last_error=None,
                            reconnect_attempts=0,
                        )
                        session_started_at = time.monotonic()
                        await self._run_clients_and_reconcile(
                            account=account,
                            adapter=adapter,
                            ws_clients=ws_clients,
                            lock=lock,
                            stop_event=stop_event,
                        )
                        attempt = 0
                    except asyncio.CancelledError:
                        raise
                    except ExchangeAuthError as auth_exc:
                        await self._mark_account_invalid(account, str(auth_exc))
                        await self._publish_health_status(
                            account,
                            ws_status="invalid",
                            last_error=str(auth_exc),
                            reconnect_attempts=attempt,
                        )
                        break
                    except Exception as exc:  # noqa: BLE001
                        if session_started_at > 0 and (time.monotonic() - session_started_at) >= 20.0:
                            attempt = 0
                        session_started_at = 0.0
                        attempt += 1
                        PRIVATE_WS_RECONNECT_TOTAL.labels(
                            exchange=account.exchange,
                            env=account.env,
                            reason=type(exc).__name__,
                        ).inc()
                        await self._publish_health_status(
                            account,
                            ws_status="reconnecting",
                            last_error=f"{type(exc).__name__}: {exc}",
                            reconnect_attempts=attempt,
                        )
                        delay = min(
                            30.0,
                            self._reconnect_base * (2 ** min(attempt - 1, 6)),
                        )
                        if isinstance(exc, ExchangeMaintenanceError):
                            # 地区限制(451)或交易所维护退避放大至 120s~300s，避免高频重连拖垮事件循环
                            delay = min(300.0, max(delay, 120.0 * min(attempt, 3)))
                        logger.warning(
                            "private_stream_reconnecting",
                            account_id=acc_id,
                            exchange=account.exchange,
                            attempt=attempt,
                            delay_seconds=delay,
                            error_type=type(exc).__name__,
                        )
                        # 分段休眠并在休眠期间保持分布式锁心跳，防止长退避期间锁过期被误判丢锁
                        slept = 0.0
                        step_sleep = max(1.0, min(5.0, self._lock_ttl / 4.0))
                        while slept < delay and not stop_event.is_set():
                            chunk = min(step_sleep, delay - slept)
                            await asyncio.sleep(chunk)
                            slept += chunk
                            if not await lock.refresh():
                                await lock.acquire()
        finally:
            self._account_adapters.pop(acc_id, None)
            if not stop_event.is_set():
                with contextlib.suppress(Exception):
                    await self._publish_health_status(account, ws_status="disconnected")
            if connected_inc:
                PRIVATE_ACTIVE_CONNECTIONS.labels(exchange=account.exchange, env=account.env).dec()
            for client in ws_clients:
                if hasattr(client, "close"):
                    with contextlib.suppress(Exception):
                        await client.close()
            if adapter is not None:
                with contextlib.suppress(Exception):
                    await adapter.close()
            await lock.release()

    async def _run_clients_and_reconcile(
        self,
        *,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
        ws_clients: list[Any],
        lock: RedisDistributedLock,
        stop_event: asyncio.Event,
    ) -> None:
        local_stop = asyncio.Event()
        total_ws = len(ws_clients)
        unavailable_ws = 0

        async def _stream_reader(client: Any) -> None:
            nonlocal unavailable_ws
            try:
                async for msg in client.listen(local_stop):
                    if stop_event.is_set() or local_stop.is_set():
                        break
                    await self._handle_parsed_message(account, msg, adapter=adapter)
            except ExchangeMaintenanceError as m_exc:
                unavailable_ws += 1
                # 多条私有流并行时（如 Binance spot+usdm），单条流遇地区限制(451)或维护时保持其余可用流在线
                if total_ws > 1 and unavailable_ws < total_ws:
                    logger.warning(
                        "private_stream_scope_unavailable",
                        account_id=str(account.id),
                        exchange=account.exchange,
                        scope=getattr(client, "scope", "unknown"),
                        error=str(m_exc),
                    )
                    await local_stop.wait()
                    return
                raise

        async def _lock_heartbeat_loop() -> None:
            lock_refresh_interval = max(1.0, self._lock_ttl / 3.0)
            while not stop_event.is_set() and not local_stop.is_set():
                await asyncio.sleep(lock_refresh_interval)
                if not await lock.refresh():
                    raise ConnectionError("lost_redis_distributed_lock")

        async def _reconcile_and_lock_loop() -> None:
            step_interval = min(
                max(1.0, self._lock_ttl / 3.0),
                self._reconcile_interval,
                self._wallet_scan_interval,
            )
            elapsed_since_reconcile = 0.0
            elapsed_since_wallet_scan = 0.0
            elapsed_since_bills = 0.0
            while not stop_event.is_set() and not local_stop.is_set():
                await asyncio.sleep(step_interval)
                elapsed_since_reconcile += step_interval
                elapsed_since_wallet_scan += step_interval
                elapsed_since_bills += step_interval
                if elapsed_since_wallet_scan >= self._wallet_scan_interval:
                    elapsed_since_wallet_scan = 0.0
                    with contextlib.suppress(Exception):
                        await self._sync_all_wallets_once(account, adapter)
                if elapsed_since_bills >= self._bills_interval:
                    elapsed_since_bills = 0.0
                    with contextlib.suppress(Exception):
                        await self._sync_account_bills_once(account, adapter)
                if elapsed_since_reconcile >= self._reconcile_interval:
                    elapsed_since_reconcile = 0.0
                    await self.reconcile_account_once(account, adapter)

        tasks = [asyncio.create_task(_stream_reader(c)) for c in ws_clients]
        tasks.append(asyncio.create_task(_lock_heartbeat_loop()))
        tasks.append(asyncio.create_task(_reconcile_and_lock_loop()))
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc
        finally:
            local_stop.set()
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t

    async def shutdown(self) -> None:
        """关闭全部托管中的私有 WebSocket 连接并释放分布式锁。"""
        ids = list(self._workers.keys())
        for aid in ids:
            await self.remove_account(aid)
