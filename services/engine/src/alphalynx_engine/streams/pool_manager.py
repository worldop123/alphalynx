"""私有数据流连接池管理器：一致性哈希分片、Redis 分布式锁、60s REST 校对与动态增减连接。"""

import asyncio
import bisect
import contextlib
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from alphalynx_shared.db.models import ExchangeAccount
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.logging import bind_log_context, get_logger
from alphalynx_shared.types import to_utc_ms, utc_now
from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.exceptions import ExchangeAuthError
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
        lock_ttl_seconds: int = 30,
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
        self._lock_ttl = lock_ttl_seconds
        self._reconnect_base = reconnect_base_delay
        self._ws_client_factory = ws_client_factory
        self._rest_adapter_factory = rest_adapter_factory
        self._on_event = on_event
        self._workers: dict[str, _RunningWorker] = {}
        self._lock = asyncio.Lock()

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

    async def _pull_rest_snapshot(
        self,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """用 REST 拉取最新余额、持仓与活跃挂单并刷新 Redis 账户快照。"""
        balances_map, positions_list, open_orders_list = await asyncio.gather(
            adapter.fetch_balance(),
            adapter.fetch_positions(),
            adapter.fetch_open_orders(),
        )
        now_ms = to_utc_ms(utc_now())
        bal_dict = serialize_decimal_payload(balances_map)
        pos_list = serialize_decimal_payload(positions_list)
        ord_list = serialize_decimal_payload(open_orders_list)

        await self._emit_and_notify(
            account=account,
            event_type="balance_snapshot",
            exchange_ts=now_ms,
            symbol=None,
            payload={"balances": bal_dict},
            snapshot_section="balances",
            snapshot_data=bal_dict,
        )
        await self._emit_and_notify(
            account=account,
            event_type="position_snapshot",
            exchange_ts=now_ms,
            symbol=None,
            payload={"positions": pos_list},
            snapshot_section="positions",
            snapshot_data=pos_list,
        )
        await self._emit_and_notify(
            account=account,
            event_type="order_snapshot",
            exchange_ts=now_ms,
            symbol=None,
            payload={"open_orders": ord_list},
            snapshot_section="open_orders",
            snapshot_data=ord_list,
        )
        return bal_dict, pos_list, ord_list

    async def reconcile_account_once(
        self,
        account: ExchangeAccount,
        adapter: ExchangeAdapter,
    ) -> int:
        """全量 REST 校对：对比 Redis 账户快照与交易所 REST 状态，发现差异自动修正并记录。"""
        acc_id = str(account.id)
        cached = await self._snapshots.get_full_account_snapshot(acc_id)
        balances_map, positions_list, open_orders_list = await asyncio.gather(
            adapter.fetch_balance(),
            adapter.fetch_positions(),
            adapter.fetch_open_orders(),
        )
        rest_bal = serialize_decimal_payload(balances_map)
        rest_pos = serialize_decimal_payload(positions_list)
        rest_ord = serialize_decimal_payload(open_orders_list)
        now_ms = to_utc_ms(utc_now())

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
                payload={"balances": rest_bal},
                snapshot_section="balances",
                snapshot_data=rest_bal,
            )

        if cached.get("positions") != rest_pos:
            diffs_found += 1
            PRIVATE_RECONCILE_DIFFS_TOTAL.labels(
                exchange=account.exchange, diff_type="position"
            ).inc()
            await self._emit_and_notify(
                account=account,
                event_type="position_reconciled",
                exchange_ts=now_ms,
                symbol=None,
                payload={"positions": rest_pos},
                snapshot_section="positions",
                snapshot_data=rest_pos,
            )

        if cached.get("open_orders") != rest_ord:
            diffs_found += 1
            PRIVATE_RECONCILE_DIFFS_TOTAL.labels(exchange=account.exchange, diff_type="order").inc()
            await self._emit_and_notify(
                account=account,
                event_type="order_reconciled",
                exchange_ts=now_ms,
                symbol=None,
                payload={"open_orders": rest_ord},
                snapshot_section="open_orders",
                snapshot_data=rest_ord,
            )

        if diffs_found > 0:
            logger.warning(
                "private_stream_reconcile_diff_corrected",
                account_id=acc_id,
                exchange=account.exchange,
                diffs_found=diffs_found,
            )
        return diffs_found

    async def _handle_parsed_message(
        self,
        account: ExchangeAccount,
        msg: ParsedPrivateMessage,
    ) -> None:
        section_map = {
            "balance_update": ("balances", msg.payload.get("balances")),
            "position_update": ("positions", msg.payload.get("positions")),
        }
        sec_info = section_map.get(msg.event_type)
        await self._emit_and_notify(
            account=account,
            event_type=msg.event_type,
            exchange_ts=msg.exchange_ts,
            symbol=msg.symbol,
            payload=msg.payload,
            snapshot_section=sec_info[0] if sec_info else None,
            snapshot_data=sec_info[1] if sec_info else None,
        )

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
                ws_clients = self._build_ws_clients(
                    account, secret.api_key, secret.api_secret, secret.passphrase
                )

                PRIVATE_ACTIVE_CONNECTIONS.labels(exchange=account.exchange, env=account.env).inc()
                connected_inc = True

                attempt = 0
                while not stop_event.is_set():
                    try:
                        await self._pull_rest_snapshot(account, adapter)
                        attempt = 0
                        await self._run_clients_and_reconcile(
                            account=account,
                            adapter=adapter,
                            ws_clients=ws_clients,
                            lock=lock,
                            stop_event=stop_event,
                        )
                    except asyncio.CancelledError:
                        raise
                    except ExchangeAuthError as auth_exc:
                        await self._mark_account_invalid(account, str(auth_exc))
                        break
                    except Exception as exc:  # noqa: BLE001
                        attempt += 1
                        PRIVATE_WS_RECONNECT_TOTAL.labels(
                            exchange=account.exchange,
                            env=account.env,
                            reason=type(exc).__name__,
                        ).inc()
                        delay = min(
                            30.0,
                            self._reconnect_base * (2 ** min(attempt - 1, 6)),
                        )
                        logger.warning(
                            "private_stream_reconnecting",
                            account_id=acc_id,
                            exchange=account.exchange,
                            attempt=attempt,
                            delay_seconds=delay,
                            error_type=type(exc).__name__,
                        )
                        await asyncio.sleep(delay)
        finally:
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

        async def _stream_reader(client: Any) -> None:
            async for msg in client.listen(local_stop):
                if stop_event.is_set() or local_stop.is_set():
                    break
                await self._handle_parsed_message(account, msg)

        async def _reconcile_and_lock_loop() -> None:
            lock_refresh_interval = max(1.0, self._lock_ttl / 3.0)
            elapsed_since_reconcile = 0.0
            while not stop_event.is_set() and not local_stop.is_set():
                await asyncio.sleep(min(lock_refresh_interval, self._reconcile_interval))
                if not await lock.refresh():
                    raise ConnectionError("lost_redis_distributed_lock")
                elapsed_since_reconcile += min(lock_refresh_interval, self._reconcile_interval)
                if elapsed_since_reconcile >= self._reconcile_interval:
                    elapsed_since_reconcile = 0.0
                    await self.reconcile_account_once(account, adapter)

        tasks = [asyncio.create_task(_stream_reader(c)) for c in ws_clients]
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
