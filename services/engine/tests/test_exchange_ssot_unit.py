"""services/engine/tests/test_exchange_ssot_unit.py — 交易所唯一数据源 (SSOT) 全场景单元测试。

覆盖：
1. Binance Spot balanceUpdate 充值事件 + 全钱包 (Funding/Trading) 扫描差额发现。
2. 交易所 App 手动挂单（待买入，无 ALX_ 前缀）-> 部分成交 -> 外部撤单实时同步（含 OKX orders-algo 条件单）。
3. 机器人持仓被外部 App 手动平仓触发 reconciliation_mismatch 冲突告警、重算清零与保护性暂停。
4. 真实手续费跨币种折算 (BNB/OKB->USDT) 与资金费账单 (funding_fee / rebate) 重算及防双计。
5. Binance listenKey 过期重建触发断线窗口全量 REST 对账补单与账单追平。
6. RealtimePnlService 消费 EventBus 事件实时更新账户盈亏、已实现与资金费。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from alphalynx_engine.core.events import FillEvent
from alphalynx_engine.core.pnl_tracker import BotPnlTracker
from alphalynx_engine.core.runner import BotWorkerManager
from alphalynx_engine.core.strategy import BaseStrategy, CoreStrategyContext, StrategyMetadata
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.types import (
    AccountLedgerItem,
    BalanceItem,
    MarginMode,
    OrderInfo,
    PositionItem,
    TradeFill,
    WalletBalanceItem,
)
from alphalynx_engine.pnl.realtime_pnl import RealtimePnlService
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.risk.models import OrderIntent, RiskPolicy
from alphalynx_engine.ssot import (
    build_bot_client_order_id,
    classify_order_source,
    merge_open_orders_snapshot,
    normalize_fee_to_usdt,
    symbol_match_key,
)
from alphalynx_engine.streams.binance_ws import (
    BinancePrivateStreamClient,
    ParsedPrivateMessage,
    parse_binance_user_event,
)
from alphalynx_engine.streams.okx_ws import parse_okx_private_event
from alphalynx_engine.streams.pool_manager import (
    ConsistentHashRing,
    PrivateStreamPoolManager,
)
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import EnvMasterKeyProvider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    BotEvent,
    ExchangeAccount,
    ExchangeCredential,
    NotificationRecord,
    RiskEvent,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    MarketType,
    OrderSide,
    OrderStatus,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now
from pydantic import BaseModel
from sqlalchemy import select


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.entries: list[tuple[bytes, dict[bytes, bytes]]] = []
        self._cursor = 0

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def eval(self, _script: str, _numkeys: int, key: str, owner: str) -> int:
        if self.kv.get(key) == owner:
            del self.kv[key]
            return 1
        return 0

    async def xadd(
        self,
        _name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> bytes:
        _ = (maxlen, approximate)
        eid = f"{len(self.entries) + 1}-0".encode()
        self.entries.append((eid, {k.encode(): v.encode() for k, v in fields.items()}))
        return eid


class _DummyParams(BaseModel):
    qty: Decimal = Decimal("0.1")


class _DummyStrategy(BaseStrategy[_DummyParams]):
    metadata = StrategyMetadata(
        key="ssot_dummy",
        name="SSOT Dummy",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="low",
        min_capital_usdt=Decimal("10"),
        suitable_regimes=("all",),
    )
    params_model = _DummyParams


async def test_deposit_balance_update_and_all_wallet_scan(tmp_path: Path) -> None:
    """充值到账事件 (balanceUpdate) 与全钱包扫描变更实时落库、更新 Redis 并推送事件。"""
    # 1. Spot balanceUpdate 解析
    delta_msgs = parse_binance_user_event(
        {
            "e": "balanceUpdate",
            "E": 1734200001000,
            "a": "USDT",
            "d": "2500.00",
            "T": 1734200000900,
        }
    )
    assert len(delta_msgs) == 1
    assert delta_msgs[0].event_type == "balance_delta"
    assert delta_msgs[0].payload["currency"] == "USDT"
    assert delta_msgs[0].payload["delta"] == Decimal("2500.00")

    # 2. PoolManager 消费 balance_delta + 全钱包扫描识别资金账户充值
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'ssot_dep.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    cipher = EnvelopeCipher(EnvMasterKeyProvider(master_b64))
    decryptor = EngineAccountDecryptor(cipher, service_name="engine")
    t_id, u_id, acc_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    secret = ExchangeSecretPayload(api_key="bn_ssot_key_1234", api_secret="bn_ssot_sec_5678")
    enc = await cipher.encrypt_account_fields(
        secret,
        aad=build_credential_aad(tenant_id=str(t_id), user_id=str(u_id), credential_id=str(acc_id)),
    )
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="SSOT", slug="ssot-dep"))
        s.add(User(id=u_id, tenant_id=t_id, email="dep@example.com", display_name="Dep", password_hash="x"))  # noqa: S106
        acc = ExchangeAccount(
            id=acc_id,
            tenant_id=t_id,
            user_id=u_id,
            exchange="binance",
            env="testnet",
            label="BN Testnet",
            masked_api_key=mask_api_key(secret.api_key),
            key_id=enc.key_id,
            dek_nonce_b64=enc.dek_nonce_b64,
            encrypted_dek_b64=enc.encrypted_dek_b64,
            encrypted_key=enc.encrypted_key.model_dump(),
            encrypted_secret=enc.encrypted_secret.model_dump(),
            key_fingerprint=compute_key_fingerprint(
                exchange="binance",
                environment="testnet",
                api_key=secret.api_key,
                pepper="test_pepper_at_least_32_bytes_ok!",
            ),
            permissions={"read": True, "trade": True, "withdraw": False},
            has_withdraw_permission=False,
            status="active",
        )
        s.add(acc)

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(bus=bus, seq_tracker=ChannelSequenceTracker(), snapshot_store=snapshots)
    events_seen: list[str] = []

    async def _on_ev(ev: Any) -> None:
        events_seen.append(ev.type)

    adapter = AsyncMock()
    adapter.fetch_balance.return_value = {
        "USDT": BalanceItem("USDT", Decimal("1000"), ZERO, Decimal("1000"))
    }
    adapter.fetch_positions.return_value = []
    adapter.fetch_open_orders.return_value = []
    adapter.fetch_my_trades.return_value = []
    adapter.fetch_all_wallet_balances.return_value = [
        WalletBalanceItem("spot", "USDT", Decimal("1000"), ZERO, Decimal("1000"), Decimal("1000")),
        WalletBalanceItem("funding", "USDT", Decimal("500"), ZERO, Decimal("500"), Decimal("500")),
    ]

    pool = PrivateStreamPoolManager(
        worker_id="w0",
        cluster_nodes=["w0"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=decryptor,
        normalizer=norm,
        snapshots=snapshots,
        session_factory=sf,
        on_event=_on_ev,
        rest_adapter_factory=lambda *_args: adapter,
    )
    await pool._pull_rest_snapshot(acc, adapter)
    await pool._handle_parsed_message(acc, delta_msgs[0], adapter=adapter)

    snap = await snapshots.get_full_account_snapshot(str(acc_id))
    assert Decimal(snap["balances"]["USDT"]["total"]) == Decimal("3500")
    assert "wallet_transfer_detected" in events_seen

    # 模拟资金账户另转入 200 USDT 触发全钱包巡检差额告警
    adapter.fetch_all_wallet_balances.return_value = [
        WalletBalanceItem("spot", "USDT", Decimal("1000"), ZERO, Decimal("1000"), Decimal("1000")),
        WalletBalanceItem("funding", "USDT", Decimal("700"), ZERO, Decimal("700"), Decimal("700")),
    ]
    await pool._sync_all_wallets_once(acc, adapter)
    assert "wallet_balance_changed" in events_seen
    await engine.dispose()


async def test_manual_app_order_partial_fill_cancel_and_okx_algo_sync() -> None:
    """区分 ALX_ 机器人单与外部手动单，实时合入 pending open_orders 并秒级撤销清理。"""
    bot_id = "bot-11223344-5566"
    bot_cid = build_bot_client_order_id(bot_id)
    assert bot_cid.startswith("ALX") and bot_cid.isalnum() and len(bot_cid) <= 32
    # 兼容 Binance 自动拼接 Broker Tag (x-alphalynx-...)
    attr_bot = classify_order_source(f"x-alphalynx-{bot_cid}", bot_id_by_prefix={"bot1122334": bot_id})
    assert attr_bot.source_kind == "bot"
    assert attr_bot.is_manual is False
    assert attr_bot.bot_id == bot_id

    attr_manual = classify_order_source("okx-ios-manual-99")
    assert attr_manual.source_kind == "external_manual"
    assert attr_manual.is_manual is True

    # 1. App 手动限价买单进入 open_orders
    open_list = merge_open_orders_snapshot(
        [],
        [
            {
                "order_id": "app-ord-1",
                "client_order_id": None,
                "symbol": "BTC/USDT:USDT",
                "side": "buy",
                "order_type": "limit",
                "status": "open",
                "amount": "0.5",
                "filled": "0",
                "price": "50000",
            }
        ],
        data_source="okx_demo_ws",
    )
    assert len(open_list) == 1
    assert open_list[0]["is_manual"] is True
    assert open_list[0]["source_label"] == "👤 外部手动"

    # 2. OKX orders-algo 条件止盈止损挂单合入 open_orders
    algo_msgs = parse_okx_private_event(
        {
            "arg": {"channel": "orders-algo", "instType": "SWAP"},
            "data": [
                {
                    "instId": "ETH-USDT-SWAP",
                    "algoId": "algo-888",
                    "algoClOrdId": bot_cid,
                    "side": "sell",
                    "ordType": "conditional",
                    "state": "live",
                    "sz": "2",
                    "tpTriggerPx": "4200",
                    "tpOrdPx": "-1",
                    "uTime": "1734200010000",
                }
            ],
        }
    )
    assert len(algo_msgs) == 1
    assert algo_msgs[0].payload["order"]["is_algo"] is True

    open_list = merge_open_orders_snapshot(
        open_list,
        [algo_msgs[0].payload["order"]],
        bot_id_by_prefix={"bot1122334": bot_id},
        data_source="okx_demo_ws",
    )
    assert len(open_list) == 2
    algo_row = next(o for o in open_list if o["order_id"] == "algo-888")
    assert algo_row["is_manual"] is False
    assert algo_row["bot_id"] == bot_id

    # 3. 外部 App 手动撤掉 app-ord-1 后立即从活跃挂单中清除
    open_list = merge_open_orders_snapshot(
        open_list,
        [{"order_id": "app-ord-1", "symbol": "BTC/USDT:USDT", "status": "canceled"}],
    )
    assert [o["order_id"] for o in open_list] == ["algo-888"]


async def test_external_manual_close_triggers_reconciliation_mismatch_and_pause(tmp_path: Path) -> None:
    """机器人持仓被用户在 App 手动平仓后，SSOT 对账立即报警、重算归零并保护性暂停。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'mismatch.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    t_id, u_id, cred_id, prof_id, bot_id = (
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
    )
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="Mismatch", slug="ssot-mismatch"))
        s.add(User(id=u_id, tenant_id=t_id, email="mm@example.com", display_name="MM", password_hash="x"))  # noqa: S106
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=t_id,
                user_id=u_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx****1111",
                key_fingerprint="fp-mismatch",
                encrypted_envelope={},
            )
        )
        s.add(
            TradingModeProfile(
                id=prof_id,
                tenant_id=t_id,
                user_id=u_id,
                name="Steady",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["ssot_dummy"],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
        bot = Bot(
            id=bot_id,
            tenant_id=t_id,
            user_id=u_id,
            credential_id=cred_id,
            profile_id=prof_id,
            name="Mismatch Bot",
            exchange="okx",
            environment="live",
            market_type="linear_perp",
            symbol="BTC/USDT:USDT",
            strategy_code="ssot_dummy",
            trading_mode="steady",
            status=BotStatus.RUNNING.value,
            allocated_equity_usdt=Decimal("1000"),
            current_equity_usdt=Decimal("1000"),
            peak_equity_usdt=Decimal("1000"),
        )
        s.add(bot)

    reg = StrategyRegistry_from_dummy()
    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )

    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_my_trades.return_value = []
    mock_adapter.fetch_positions.return_value = []
    mock_adapter.fetch_account_bills.return_value = []

    mgr = BotWorkerManager(
        worker_id="w0",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=reg,
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    rt = await mgr.start_bot(bot, policy=RiskPolicy.from_mode(TradingMode.STEADY))
    assert rt is not None

    # 假设机器人原本真实开仓了 +0.5 BTC
    rt.pnl_tracker.apply_fill(
        FillEvent(
            trade_id="real-t-1",
            order_id="real-o-1",
            client_order_id=build_bot_client_order_id(str(bot_id)),
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("70000"),
            amount=Decimal("0.5"),
            fee=Decimal("1"),
            fee_currency="USDT",
            realized_pnl=Decimal("0"),
            ts_ms=1000,
        )
    )
    assert rt.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == Decimal("0.5")

    # 交易所实测持仓已变成 0（被外部在交易所 App 手动平掉了）
    rep = await mgr.reconcile_all_active_bots()
    assert len(rep) == 1
    assert rep[0].conflicts_detected == ("BTC/USDT:USDT",)
    assert rep[0].paused_for_conflict is True
    assert rt.pnl_tracker.positions["BTC/USDT:USDT"].signed_qty == ZERO
    assert rt.bot.status == BotStatus.PAUSED.value

    async with sf() as s:
        risks = (await s.scalars(select(RiskEvent).where(RiskEvent.bot_id == bot_id))).all()
        notifs = (
            await s.scalars(
                select(NotificationRecord).where(
                    NotificationRecord.event_type == "reconciliation_mismatch"
                )
            )
        ).all()
        bevs = (
            await s.scalars(
                select(BotEvent).where(
                    BotEvent.bot_id == bot_id, BotEvent.event_type == "reconciliation_mismatch"
                )
            )
        ).all()
        assert len(risks) == 1 and risks[0].rule_code == "reconciliation_mismatch"
        assert len(notifs) == 1
        assert len(bevs) == 1

    await engine.dispose()


def StrategyRegistry_from_dummy() -> Any:
    from alphalynx_engine.core.registry import StrategyRegistry

    reg = StrategyRegistry()
    reg.register(_DummyStrategy)
    return reg


def test_fee_normalization_funding_bills_and_dedup() -> None:
    """BNB/OKB 手续费折 U、资金费流水扣减与 provisional ordfill 防双计。"""
    fee_u = normalize_fee_to_usdt(
        Decimal("0.01"), "BNB", {"BNB": Decimal("600")}
    )
    assert fee_u == Decimal("6.00")

    tracker = BotPnlTracker(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        exchange="binance",
        env="demo",
        allocated_capital=Decimal("1000"),
    )
    tracker.asset_prices_usdt = {"BNB": Decimal("600")}

    # 1. 临时占位 ordfill + 后续真实 tradeId 到达不能双计数量和手续费
    tracker.apply_fill(
        FillEvent(
            trade_id="ordfill:ex-ord-1",
            order_id="ex-ord-1",
            client_order_id="ALX_abc_1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("70000"),
            amount=Decimal("0.1"),
            fee=Decimal("0.01"),
            fee_currency="BNB",
            realized_pnl=Decimal("0"),
            ts_ms=1000,
        )
    )
    tracker.apply_fill(
        FillEvent(
            trade_id="bn-real-trade-999",
            order_id="ex-ord-1",
            client_order_id="ALX_abc_1",
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("70000"),
            amount=Decimal("0.1"),
            fee=Decimal("0.01"),
            fee_currency="BNB",
            realized_pnl=Decimal("0"),
            ts_ms=1000,
        )
    )
    assert tracker.positions["BTC/USDT:USDT"].signed_qty == Decimal("0.1")
    assert tracker.total_fees == Decimal("6.00")

    # 2. 资金费扣款 (-1.25 USDT 流水) -> total_funding 增加 1.25, equity 扣减 1.25
    assert tracker.apply_ledger_bill(
        bill_id="bill-fund-1", bill_type="funding_fee", amount=Decimal("-1.25"), currency="USDT"
    )
    assert tracker.apply_ledger_bill(
        bill_id="bill-fund-1", bill_type="funding_fee", amount=Decimal("-1.25"), currency="USDT"
    ) is False
    assert tracker.total_funding == Decimal("1.25")
    assert tracker.equity_usdt == Decimal("1000") - Decimal("6.00") - Decimal("1.25")


async def test_listen_key_expiry_reconnect_and_realtime_pnl_consumption(tmp_path: Path) -> None:
    """Binance listenKey 续期失效立即断开重建 + 断线窗口补单与 RealtimePnlService 联动。"""
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if request.method == "POST":
            return httpx.Response(200, json={"listenKey": f"lk-{call_count}"})
        if request.method == "PUT":
            return httpx.Response(400, json={"code": -1125, "msg": "This listenKey does not exist."})
        return httpx.Response(200, json={})

    class _IdleWs:
        async def send(self, _d: str) -> None:
            return None

        async def recv(self) -> str:
            await asyncio.sleep(0.05)
            return "{}"

    @asynccontextmanager
    async def _idle_connect(_url: str) -> AsyncIterator[_IdleWs]:
        yield _IdleWs()

    cli = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    bn = BinancePrivateStreamClient(
        env=AccountEnvironment.TESTNET,
        api_key="bn_k",
        scope="spot",
        keepalive_interval_seconds=0.05,
        http_client=cli,
        ws_connect=_idle_connect,
    )
    with pytest.raises(ConnectionError):
        async for _msg in bn.listen(asyncio.Event()):
            pass
    await cli.aclose()

    # RealtimePnlService 消费 trade_fill 与 account_bills_synced
    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(bus=bus, seq_tracker=ChannelSequenceTracker(), snapshot_store=AccountStateSnapshotStore(redis))  # type: ignore[arg-type]
    pnl_svc = RealtimePnlService(normalizer=norm)
    acc_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    pnl_svc.register_account_balance(
        account_id=acc_id,
        tenant_id=user_id,
        user_id=user_id,
        exchange="okx",
        env=AccountEnvironment.DEMO,
        wallet_balance_usdt=Decimal("5000"),
    )
    std_fill = await norm.emit(
        event_type="trade_fill",
        exchange="okx",
        env=AccountEnvironment.DEMO,
        channel=f"user:{user_id}",
        payload={"fee": "1.5", "realized_pnl": "12.0", "trade_id": "t-pnl-1"},
        account_id=acc_id,
        user_id=user_id,
    )
    await pnl_svc.handle_event(std_fill)
    std_bill = await norm.emit(
        event_type="account_bills_synced",
        exchange="okx",
        env=AccountEnvironment.DEMO,
        channel=f"user:{user_id}",
        payload={"bills": [{"bill_id": "b1", "bill_type": "funding_fee", "amount": "-0.5"}]},
        account_id=acc_id,
        user_id=user_id,
    )
    await pnl_svc.handle_event(std_bill)
    st = pnl_svc._accounts[acc_id]
    assert st.realized_pnl_today_usdt == Decimal("12.0")
    assert st.total_fees_today_usdt == Decimal("1.5")
    assert st.total_funding_today_usdt == Decimal("0.5")


async def test_spot_vs_swap_isolation_and_okx_net_side(tmp_path: Path) -> None:
    """Spot 与 Swap 对账键严格隔离，Spot 机器人不误对合约持仓，OKX net 模式按正负解析多空。"""
    # 1. symbol_match_key 隔离现货与永续，防止 SOL/USDT 误匹配 SOL-USDT-SWAP
    assert symbol_match_key("SOL/USDT") == "SOL/USDT"
    assert symbol_match_key("SOL-USDT-SWAP") == "SOL/USDT:USDT"
    assert symbol_match_key("SOL/USDT:USDT") == "SOL/USDT:USDT"
    assert symbol_match_key("SOL/USDT") != symbol_match_key("SOL/USDT:USDT")

    # 2. okx_ws posSide="net" 按持仓正负解析 long/short，避免多头收益反向
    msgs = parse_okx_private_event(
        {
            "arg": {"channel": "positions"},
            "data": [
                {"instId": "SOL-USDT-SWAP", "posSide": "net", "pos": "1.34", "avgPx": "55.29", "markPx": "55.45"},
                {"instId": "BTC-USDT-SWAP", "posSide": "net", "pos": "-0.07", "avgPx": "45445", "markPx": "45366"},
            ],
        }
    )
    assert len(msgs) == 1
    parsed_pos = msgs[0].payload["positions"]
    assert parsed_pos[0]["side"] == "long" and parsed_pos[0]["contracts"] == Decimal("1.34")
    assert parsed_pos[1]["side"] == "short" and parsed_pos[1]["contracts"] == Decimal("0.07")

    # 3. Spot 机器人持仓在同账户存在同币种永续空单时不会被误判为 externally_closed/flipped
    db_file = tmp_path / "spot_reconcile.db"
    engine = create_async_db_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)
    tid, uid, bot_id, cred_id, prof_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with sf() as s, s.begin():
        s.add(Tenant(id=tid, name="t", slug=f"t-{tid.hex[:6]}"))
        s.add(User(id=uid, tenant_id=tid, email=f"u-{uid.hex[:6]}@ex.com", display_name="Spot", password_hash="x", is_active=True))  # noqa: S106
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tid,
                user_id=uid,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx****1111",
                key_fingerprint=f"fp-{cred_id.hex[:8]}",
                encrypted_envelope={},
            )
        )
        s.add(
            TradingModeProfile(
                id=prof_id,
                tenant_id=tid,
                user_id=uid,
                name="steady",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["ssot_dummy"],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
        spot_bot = Bot(
            id=bot_id,
            tenant_id=tid,
            user_id=uid,
            credential_id=cred_id,
            profile_id=prof_id,
            name="spot-eth",
            exchange="okx",
            environment="demo",
            market_type="spot",
            symbol="ETH/USDT",
            strategy_code="ssot_dummy",
            trading_mode="steady",
            status=BotStatus.PAPER.value,
            allocated_equity_usdt=Decimal("300"),
            current_equity_usdt=Decimal("300"),
            peak_equity_usdt=Decimal("300"),
        )
        s.add(spot_bot)

    redis = _FakeRedis()
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    mock_adapter = AsyncMock()
    mock_adapter.fetch_open_orders.return_value = []
    mock_adapter.fetch_my_trades.return_value = []
    mock_adapter.fetch_account_bills.return_value = []
    mock_adapter.fetch_positions.return_value = [
        PositionItem(
            symbol="ETH/USDT:USDT",
            side="short",
            contracts=Decimal("0.48"),
            notional=Decimal("660"),
            entry_price=Decimal("1380"),
            mark_price=Decimal("1382"),
            liquidation_price=None,
            leverage=Decimal("20"),
            margin_mode=MarginMode.CROSS,
            unrealized_pnl=Decimal("-0.96"),
            timestamp=utc_now(),
        )
    ]

    mgr = BotWorkerManager(
        worker_id="w-spot",
        redis_client=redis,  # type: ignore[arg-type]
        session_factory=sf,
        registry=StrategyRegistry_from_dummy(),
        normalizer=norm,
        adapter_override=mock_adapter,
    )
    rt = await mgr.start_bot(spot_bot, policy=RiskPolicy.from_mode(TradingMode.STEADY))
    assert rt is not None
    rt.pnl_tracker.apply_fill(
        FillEvent(
            trade_id="spot-t-1",
            order_id="spot-o-1",
            client_order_id=build_bot_client_order_id(str(bot_id)),
            symbol="ETH/USDT",
            side=OrderSide.BUY,
            price=Decimal("1380"),
            amount=Decimal("0.054"),
            fee=Decimal("0.05"),
            fee_currency="USDT",
            realized_pnl=Decimal("0"),
            ts_ms=1000,
        )
    )
    rep = await mgr.reconcile_all_active_bots()
    assert len(rep) == 1
    assert rep[0].conflicts_detected == ()
    assert rep[0].paused_for_conflict is False
    assert rt.bot.status == BotStatus.PAPER.value
    assert rt.pnl_tracker.positions["ETH/USDT"].signed_qty == Decimal("0.054")
    await engine.dispose()


@pytest.mark.asyncio
async def test_private_stream_reacquires_expired_lock_without_infinite_disconnect_loop() -> None:
    """当分布式锁因 REST 偶发慢响应短暂过期（Redis 键空）时，连接监督协程必须自动重新抢锁并恢复绿灯，而非陷入死循环丢锁。"""
    acc_id = uuid.uuid4()
    user_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    from types import SimpleNamespace

    acc = SimpleNamespace(
        id=acc_id,
        tenant_id=tenant_id,
        user_id=user_id,
        exchange="okx",
        env="demo",
        label="OKX Demo",
        status="active",
        permissions={},
    )
    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(
        bus=bus,
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=AccountStateSnapshotStore(redis),  # type: ignore[arg-type]
    )
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]

    class _FakeDecryptor:
        async def decrypt_account(self, _acc):  # noqa: ANN001, ANN202
            return type("Secret", (), {"api_key": "k", "api_secret": "s", "passphrase": "p"})()

    adapter = AsyncMock()
    adapter.fetch_balance.return_value = {"USDT": BalanceItem("USDT", Decimal("100"), ZERO, Decimal("100"))}
    adapter.fetch_positions.return_value = []
    adapter.fetch_open_orders.return_value = []
    adapter.fetch_my_trades.return_value = []
    adapter.fetch_all_wallet_balances.return_value = []
    adapter.fetch_account_bills.return_value = []

    class _HealthyWs:
        def __init__(self) -> None:
            self.starts = 0

        async def listen(self, stop_ev: asyncio.Event):  # noqa: ANN202
            self.starts += 1
            if self.starts == 1:
                # 首次连接模拟此前锁在慢 REST 期间短暂过期，触发重连后应自动重抢锁并保持稳态在线
                redis.kv.pop(f"lock:private_ws:{acc_id}", None)
            while not stop_ev.is_set():
                await asyncio.sleep(0.02)
            if False:
                yield None

    fake_ws = _HealthyWs()
    statuses: list[str] = []

    async def _on_ev(ev):  # noqa: ANN001, ANN202
        if ev.type == "private_stream_status":
            statuses.append(str(ev.payload.get("ws_status")))

    pool = PrivateStreamPoolManager(
        worker_id="w-lock-heal",
        cluster_nodes=["w-lock-heal"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=_FakeDecryptor(),  # type: ignore[arg-type]
        normalizer=norm,
        snapshots=snapshots,
        lock_ttl_seconds=1,
        reconnect_base_delay=0.05,
        reconcile_interval_seconds=60.0,
        wallet_scan_interval_seconds=60.0,
        ws_client_factory=lambda *_args: [fake_ws],
        rest_adapter_factory=lambda *_args: adapter,
        on_event=_on_ev,
    )
    await pool.sync_accounts([acc])  # type: ignore[list-item]
    await asyncio.sleep(0.95)
    await pool.shutdown()
    assert statuses[-1] == "connected"
    assert f"lock:private_ws:{acc_id}" not in redis.kv
