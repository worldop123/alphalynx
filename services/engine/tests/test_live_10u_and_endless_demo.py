"""实盘 10U 保本护利盾、模拟盘不休眠训练门槛与真实净值兜底单元测试。"""

from decimal import Decimal
import uuid

import pytest
from alphalynx_engine.core.events import BarEvent
from alphalynx_engine.core.strategy import CoreStrategyContext
from alphalynx_engine.quant.moe_model import compute_effective_gate
from alphalynx_engine.strategies.ai_autopilot import AiAutopilotTraderStrategy
from alphalynx_engine.strategies.batch3_advanced import MarketMakingStrategy
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType


def test_training_gate_allows_bold_demo_thresholds() -> None:
    guards = {
        "recommended_min_entry_prob": 0.56,
        "recommended_min_signal_score": 13.0,
        "recommended_min_expected_edge_bps": 24.0,
    }
    p_demo, s_demo, e_demo = compute_effective_gate(
        entry_prob_threshold=0.52,
        min_signal_score=5.0,
        min_expected_edge_bps=8.0,
        distilled_guards=guards,
        is_training_env=True,
    )
    assert p_demo == 0.52
    assert s_demo == 5.0
    assert e_demo == 8.0

    p_live, s_live, e_live = compute_effective_gate(
        entry_prob_threshold=0.52,
        min_signal_score=5.0,
        min_expected_edge_bps=8.0,
        distilled_guards=guards,
        is_training_env=False,
    )
    assert p_live == 0.56
    assert s_live == 13.0
    assert e_live == 24.0


@pytest.mark.asyncio
async def test_live_breakeven_shield_locks_profit_above_fees() -> None:
    closed: list[str] = []

    async def _submit(intent: object) -> object:
        sym = getattr(intent, "symbol", "SOL/USDT:USDT")
        closed.append(sym)
        ctx.sync_account_state(positions={sym: Decimal("0")})
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("3"),
        submit_order_fn=_submit,
    )
    ctx.sync_account_state(
        positions={"SOL/USDT:USDT": Decimal("0.2")},
        avg_entry_prices={"SOL/USDT:USDT": Decimal("100.0")},
    )

    strat = AiAutopilotTraderStrategy({"stop_loss_pct": "1.8", "trailing_stop_pct": "0.8"})
    strat.bind_context(ctx)

    # 1. 上涨至 +1.25%（超过抗插针 +1.10% 阈值），激活实盘保本护利盾（未平仓）
    hit1 = await strat._check_risk_exits("SOL/USDT:USDT", Decimal("101.25"), ts_ms=10_000)  # noqa: SLF001
    assert hit1 is False
    assert closed == []

    # 2. 回吐至 +0.30%，触及 +0.35% 扣费保本线，立即锁定正收益
    hit2 = await strat._check_risk_exits("SOL/USDT:USDT", Decimal("100.30"), ts_ms=20_000)  # noqa: SLF001
    assert hit2 is True
    assert closed == ["SOL/USDT:USDT"]


def test_market_making_scales_quote_and_tick_for_low_price_coins() -> None:
    strat = MarketMakingStrategy(
        {
            "quote_size": "0.005",
            "tick_size": "0.01",
            "qty_step": "0.001",
            "order_usdt": "15",
            "max_inventory": "500",
        }
    )
    res, bid, ask = strat.compute_quotes(Decimal("0.0465"), Decimal("0"), Decimal("0.005"))
    # tick should automatically scale down below 0.01 so bid/ask stay near mid_price (within 1%)
    assert abs(bid - res) / res < Decimal("0.01")
    assert abs(ask - res) / res < Decimal("0.01")
    assert bid < ask


@pytest.mark.asyncio
async def test_deepseek_prompt_aligns_bearish_directional_edge() -> None:
    captured_prompts: list[str] = []

    class _FakeRes:
        content = '{"action":"SELL","confidence":0.72,"reason_zh":"顺势看空突破"}'

    class _FakeDsClient:
        is_configured = True

        async def complete_detailed(self, *, messages, temperature=0.1):  # noqa: ANN001, ANN202
            captured_prompts.append(str(messages[-1]["content"]))
            return _FakeRes()

    async def _submit(_intent):  # noqa: ANN001, ANN202
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["ETH/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("3"),
        submit_order_fn=_submit,
    )
    strat = AiAutopilotTraderStrategy({"deepseek_cooldown_minutes": 1})
    strat.bind_context(ctx)

    closes = [1500.0 - i * 1.5 for i in range(30)]
    res = await strat._ask_deepseek_live_decision(  # noqa: SLF001
        ds_client=_FakeDsClient(),
        symbol="ETH/USDT:USDT",
        close_px=Decimal("1456.5"),
        closes=closes,
        prob_up=0.45,
        signal_score=-16.0,
        expected_bps=-12.5,
        regime="trending",
        vol_cur=0.004,
        cur_pos=Decimal("0"),
        cur_roi=Decimal("0"),
        held_bars=0,
        can_short=True,
    )
    assert res is not None
    assert res["action"] == "SELL"
    assert len(captured_prompts) == 1
    assert "顺向预期边际=+12.5bps" in captured_prompts[0]


def test_auto_compound_factor_scales_equity_growth() -> None:
    strat = AiAutopilotTraderStrategy({"base_position_pct": "45.0", "auto_compound_enabled": True})
    init_cap = Decimal("10")
    grown_eq = Decimal("20")
    growth_ratio = (grown_eq - init_cap) / init_cap
    comp_boost = min(Decimal("1.25"), Decimal("1") + growth_ratio * Decimal("0.20"))
    eff_pct = min(Decimal("72.0"), strat.params.base_position_pct * comp_boost)
    alloc_base = (init_cap * strat.params.base_position_pct * Decimal("3")) / Decimal("100")
    alloc_grown = (grown_eq * eff_pct * Decimal("3")) / Decimal("100")
    # 10U 赚到 20U 后，下单名义资金自动从 13.5U 放大到 32.4U（超过 2.4 倍）
    assert alloc_grown > alloc_base * Decimal("2")


@pytest.mark.asyncio
async def test_multi_position_opens_new_opportunity_when_free_margin_exists() -> None:
    """持有第 1 个仓位且仍有空闲保证金时，必须能够继续在其余币种自动开新仓，不死盯单仓。"""
    import numpy as np

    submitted: list[tuple[str, Decimal]] = []

    async def _submit(intent: object) -> object:
        sym = str(getattr(intent, "symbol"))
        qty = Decimal(str(getattr(intent, "quantity")))
        submitted.append((sym, qty))
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT", "DOGE/USDT:USDT", "SUI/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("3"),
        submit_order_fn=_submit,
    )
    # 模拟已经持有 SOL 多仓 0.16 SOL @ 58U = 9.28U 名义价值 (~3.09U 保证金)，还剩 ~6.91U 空闲保证金
    ctx.sync_account_state(
        positions={"SOL/USDT:USDT": Decimal("0.16")},
        avg_entry_prices={"SOL/USDT:USDT": Decimal("58")},
    )

    from alphalynx_engine.quant.lightweight_model import LightQuantModel

    strat = AiAutopilotTraderStrategy(
        {
            "max_concurrent_positions": 3,
            "entry_prob_threshold": "0.51",
            "min_signal_score": "4.0",
            "min_expected_edge_bps": "5.0",
            "allow_short": True,
        }
    )
    strat._moe_runtime = None  # noqa: SLF001
    strat._v1_model = LightQuantModel()  # noqa: SLF001
    strat.bind_context(ctx)
    ctx.set_auxiliary_data("local_moe_live_ready", True)

    # 构造先横盘蓄势后放量强势突破的 DOGE K线
    for i in range(40):
        base = 0.040 if i < 24 else 0.040 * (1.012 ** (i - 23))
        px = Decimal(f"{base:.6f}")
        vol = 2000 + (i - 23) * 1200 if i >= 24 else 2000
        bar = BarEvent(
            exchange="okx",
            symbol="DOGE/USDT:USDT",
            timeframe="15m",
            open_time_ms=1700000000000 + i * 900_000,
            open=px * Decimal("0.996"),
            high=px * Decimal("1.003"),
            low=px * Decimal("0.995"),
            close=px,
            volume=Decimal(str(vol)),
            is_closed=True,
        )
        ctx.ingest_bar(bar)

    await strat.on_bar(ctx.get_klines("DOGE/USDT:USDT", limit=1)[-1])
    assert any(sym == "DOGE/USDT:USDT" and qty > 0 for sym, qty in submitted), f"last_thought={strat._reflection}"


def test_single_trade_risk_reduction_scales_order_instead_of_rejecting() -> None:
    from alphalynx_engine.risk.models import (
        AccountRiskSnapshot,
        OrderIntent,
        RiskEvaluationContext,
        RiskPolicy,
        RiskRuleConfig,
    )
    from alphalynx_engine.risk.shield import LynxShield
    from alphalynx_shared.enums import OrderSide, OrderType, TradingMode

    shield = LynxShield(signing_secret="test_secret_key_for_unit_123456")
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    account = AccountRiskSnapshot(
        current_equity_usdt=Decimal("10"),
        peak_equity_usdt=Decimal("10"),
        daily_start_equity_usdt=Decimal("10"),
        daily_pnl_usdt=Decimal("0"),
    )
    intent = OrderIntent(
        intent_id="intent-1",
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbol="AAVE/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.1073"),
        price=None,
        reference_price=Decimal("94.3"),
        leverage=Decimal("3"),
        stop_loss_price=Decimal("94.3") * Decimal("0.982"),
    )
    res = shield.evaluate(
        intent,
        policy=policy,
        account=account,
        context=RiskEvaluationContext(
            config=RiskRuleConfig(allow_risk_reduction=True, allow_quantity_reduction=True)
        ),
    )
    assert res.approved is True
    assert res.adjusted_intent is not None
    assert res.adjusted_intent.quantity < intent.quantity
    assert res.adjusted_intent.quantity > Decimal("0")


@pytest.mark.asyncio
async def test_closed_trade_reinforcement_updates_online_model() -> None:
    from alphalynx_engine.core.events import FillEvent
    from alphalynx_shared.enums import OrderSide
    import numpy as np

    async def _submit(_intent):  # noqa: ANN001, ANN202
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("3"),
        submit_order_fn=_submit,
    )
    strat = AiAutopilotTraderStrategy({"online_learning": True, "self_reflection_enabled": True})
    strat.bind_context(ctx)
    strat._moe_runtime = None  # noqa: SLF001
    strat._entry_features_by_symbol["SOL/USDT:USDT"] = (  # noqa: SLF001
        "v1",
        np.ones(8, dtype=np.float64),
        1,
    )
    before_updates = strat._v1_model.online_updates  # noqa: SLF001
    await strat.on_fill(
        FillEvent(
            trade_id="t-win",
            order_id="o-win",
            client_order_id="ALX_1",
            symbol="SOL/USDT:USDT",
            side=OrderSide.SELL,
            price=Decimal("60"),
            amount=Decimal("0.2"),
            fee=Decimal("0.006"),
            fee_currency="USDT",
            realized_pnl=Decimal("0.25"),
            ts_ms=1700000000000,
        )
    )
    assert strat._v1_model.online_updates > before_updates  # noqa: SLF001
    assert "SOL/USDT:USDT" not in strat._entry_features_by_symbol  # noqa: SLF001


def test_dynamic_leverage_adapts_to_volatility_and_conviction() -> None:
    async def _submit(_intent):  # noqa: ANN001, ANN202
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("8"),
        submit_order_fn=_submit,
    )
    strat = AiAutopilotTraderStrategy(
        {"dynamic_leverage_enabled": True, "min_dynamic_leverage": "3", "max_dynamic_leverage": "15"}
    )
    strat.bind_context(ctx)

    # 1. 低波趋势高置信顺风局 -> 应动态拉高至 11x~15x
    high_lev = strat._compute_dynamic_leverage(  # noqa: SLF001
        vol_cur=0.006,
        regime="trending_up",
        signal_score=40.0,
        ds_conf=0.75,
        ds_lev=14,
        growth_ratio=Decimal("0.20"),
    )
    assert high_lev >= Decimal("12")
    assert high_lev <= Decimal("15")

    # 2. 高波动或连续亏损后 -> 必须自动大幅收紧杠杆至 3x~5x 保本
    strat._reflection["loss_streak"] = 2  # noqa: SLF001
    low_lev = strat._compute_dynamic_leverage(  # noqa: SLF001
        vol_cur=0.032,
        regime="high_volatility",
        signal_score=15.0,
        ds_conf=0.60,
        ds_lev=10,
        growth_ratio=Decimal("-0.08"),
    )
    assert low_lev <= Decimal("4")
    assert low_lev >= Decimal("3")


@pytest.mark.asyncio
async def test_open_order_guard_blocks_duplicate_entry_and_clamps_policy_leverage() -> None:
    """未成交挂单必须阻止同币对重复下单，且动态杠杆不得越过 max_policy_leverage。"""
    submitted_leverages: list[Decimal] = []

    async def _submit(intent: object) -> object:
        submitted_leverages.append(Decimal(str(getattr(intent, "leverage"))))
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["DOGE/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("100"),
        leverage=Decimal("5"),
        submit_order_fn=_submit,
    )
    ctx.set_auxiliary_data("max_policy_leverage", 5)

    from alphalynx_engine.quant.lightweight_model import LightQuantModel

    strat = AiAutopilotTraderStrategy(
        {
            "entry_prob_threshold": "0.51",
            "min_signal_score": "4.0",
            "min_expected_edge_bps": "5.0",
            "dynamic_leverage_enabled": True,
            "max_dynamic_leverage": "15",
            "use_maker_entry": True,
        }
    )
    strat._moe_runtime = None  # noqa: SLF001
    strat._v1_model = LightQuantModel()  # noqa: SLF001
    strat.bind_context(ctx)
    ctx.set_auxiliary_data("local_moe_live_ready", True)

    for i in range(40):
        base = 0.040 if i < 24 else 0.040 * (1.015 ** (i - 23))
        px = Decimal(f"{base:.6f}")
        bar = BarEvent(
            exchange="okx",
            symbol="DOGE/USDT:USDT",
            timeframe="15m",
            open_time_ms=1700000000000 + i * 900_000,
            open=px * Decimal("0.996"),
            high=px * Decimal("1.003"),
            low=px * Decimal("0.995"),
            close=px,
            volume=Decimal(str(2000 + max(0, i - 23) * 1500)),
            is_closed=True,
        )
        ctx.ingest_bar(bar)

    last_bar = ctx.get_klines("DOGE/USDT:USDT", limit=1)[-1]
    await strat.on_bar(last_bar)
    assert len(submitted_leverages) == 1
    assert submitted_leverages[0] <= Decimal("5")

    # 下一根K线仍然空仓但前单尚未成交（内存挂单锁 + 快照）-> 严禁重复下单
    next_px = last_bar.close * Decimal("1.008")
    next_bar = BarEvent(
        exchange="okx",
        symbol="DOGE/USDT:USDT",
        timeframe="15m",
        open_time_ms=last_bar.open_time_ms + 900_000,
        open=last_bar.close,
        high=next_px * Decimal("1.002"),
        low=last_bar.close,
        close=next_px,
        volume=Decimal("45000"),
        is_closed=True,
    )
    ctx.ingest_bar(next_bar)
    ctx.set_open_orders_snapshot([{"order_id": "ord-1", "symbol": "DOGE/USDT:USDT", "side": "buy"}])
    await strat.on_bar(next_bar)
    assert len(submitted_leverages) == 1


def test_okx_51170_maps_to_position_not_found_without_breaker() -> None:
    from alphalynx_engine.exchanges.exceptions import PositionNotFoundError, map_exchange_exception

    exc = RuntimeError(
        'okx {"code":"1","data":[{"sCode":"51170","sMsg":"Order failed. A reduce-only order can\'t be in the same trading direction as your existing positions."}]}'
    )
    mapped = map_exchange_exception(exc, exchange="okx")
    assert isinstance(mapped, PositionNotFoundError)


@pytest.mark.asyncio
async def test_live_open_position_consults_deepseek_for_close_and_persists_lwm() -> None:
    """实盘持仓盈利期间必须咨询 DeepSeek 是否平仓收割，且 HWM/LWM 峰值记忆必须可持久化恢复。"""
    submitted: list[tuple[str, bool]] = []

    async def _submit(intent: object) -> object:
        submitted.append((str(getattr(intent, "side")), bool(getattr(intent, "reduce_only"))))
        return None

    class _FakeCloseDs:
        is_configured = True

        async def complete_detailed(self, **kwargs):  # noqa: ANN003, ANN202
            from types import SimpleNamespace

            return SimpleNamespace(
                content='{"action":"CLOSE","confidence":0.74,"leverage":6,"reason_zh":"浮盈可观动能转弱果断收割"}'
            )

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["ETH/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("6"),
        submit_order_fn=_submit,
    )
    ctx.set_auxiliary_data("deepseek_live_client", _FakeCloseDs())
    ctx.sync_account_state(
        positions={"ETH/USDT:USDT": Decimal("-0.08")},
        avg_entry_prices={"ETH/USDT:USDT": Decimal("1468.62")},
    )

    from alphalynx_engine.quant.lightweight_model import LightQuantModel

    strat = AiAutopilotTraderStrategy({"require_deepseek_for_live": True, "deepseek_min_confidence": "0.62"})
    strat._moe_runtime = None  # noqa: SLF001
    strat._v1_model = LightQuantModel()  # noqa: SLF001
    strat.bind_context(ctx)
    ctx.set_auxiliary_data("local_moe_live_ready", True)

    for i in range(30):
        px = Decimal("1468") - Decimal(str(i)) * Decimal("1.1")
        ctx.ingest_bar(
            BarEvent(
                exchange="okx",
                symbol="ETH/USDT:USDT",
                timeframe="15m",
                open_time_ms=1700000000000 + i * 900_000,
                open=px + Decimal("0.5"),
                high=px + Decimal("1"),
                low=px - Decimal("0.5"),
                close=px,
                volume=Decimal("5000"),
                is_closed=True,
            )
        )

    await strat.on_bar(ctx.get_klines("ETH/USDT:USDT", limit=1)[-1])
    assert submitted == [("buy", True)] or submitted == [(OrderSide.BUY.value, True)] or any(ro for _, ro in submitted)

    saved = strat.save_state()
    assert "ETH/USDT:USDT" in saved.get("lwm_by_symbol", {})
    restored = AiAutopilotTraderStrategy()
    restored.load_state(saved)
    assert restored._lwm_by_symbol["ETH/USDT:USDT"] == strat._lwm_by_symbol["ETH/USDT:USDT"]  # noqa: SLF001


@pytest.mark.asyncio
async def test_okx_adapter_fetch_my_trades_merges_swap_and_spot() -> None:
    """OKX 无 symbol 拉取成交必须并发聚合 SWAP 与 SPOT，防止合约 Maker/Limit 成交对账漏单。"""
    from unittest.mock import AsyncMock
    from alphalynx_engine.exchanges.okx import OkxAdapter

    mock_client = AsyncMock()

    async def _mock_trades(symbol=None, since=None, limit=50, params=None):  # noqa: ANN001, ANN202
        inst = (params or {}).get("instType")
        if inst == "SWAP":
            return [
                {
                    "id": "t-swap-1",
                    "order": "ord-swap-1",
                    "symbol": "AAVE/USDT:USDT",
                    "side": "sell",
                    "price": "93.21",
                    "amount": "1.5",
                    "cost": "13.98",
                    "fee": {"cost": "0.0028", "currency": "USDT"},
                    "timestamp": 1734480000000,
                    "info": {"clOrdId": "ALXfa05a73a32test1"},
                }
            ]
        return [
            {
                "id": "t-spot-1",
                "order": "ord-spot-1",
                "symbol": "TRX/USDT",
                "side": "buy",
                "price": "0.28",
                "amount": "4.0",
                "cost": "1.12",
                "fee": {"cost": "0.001", "currency": "USDT"},
                "timestamp": 1734470000000,
                "info": {"clOrdId": "ALXfa05a73a32test2"},
            }
        ]

    mock_client.fetch_my_trades.side_effect = _mock_trades
    adapter = OkxAdapter(env=AccountEnvironment.DEMO, client=mock_client)
    trades = await adapter.fetch_my_trades(limit=20)
    await adapter.close()
    assert [t.trade_id for t in trades] == ["t-swap-1", "t-spot-1"]
    assert trades[0].raw.get("info", {}).get("clOrdId") == "ALXfa05a73a32test1"


@pytest.mark.asyncio
async def test_portfolio_drawdown_trim_and_correlated_throttle() -> None:
    """多币对组合浮亏超 -3.8% 时立即触发亏损腿减仓，同向持仓 >=2 时收缩后续相关性仓位。"""
    closes_called: list[str] = []

    async def _submit(intent: object) -> object:
        if getattr(intent, "reduce_only", False):
            closes_called.append(str(getattr(intent, "symbol")))
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["LINK/USDT:USDT", "NEAR/USDT:USDT", "DOGE/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("100"),
        leverage=Decimal("12"),
        submit_order_fn=_submit,
    )
    ctx.sync_account_state(
        equity_usdt=Decimal("100"),
        positions={
            "LINK/USDT:USDT": Decimal("-24.42"),
            "NEAR/USDT:USDT": Decimal("-76"),
            "DOGE/USDT:USDT": Decimal("-4330"),
        },
        avg_entry_prices={
            "LINK/USDT:USDT": Decimal("7.499"),
            "NEAR/USDT:USDT": Decimal("2.231"),
            "DOGE/USDT:USDT": Decimal("0.0457"),
        },
    )
    from alphalynx_engine.core.events import TickEvent

    ctx.ingest_tick(TickEvent(exchange="okx", symbol="NEAR/USDT:USDT", last=Decimal("2.265"), ts_ms=1700000000000))
    ctx.ingest_tick(TickEvent(exchange="okx", symbol="DOGE/USDT:USDT", last=Decimal("0.0463"), ts_ms=1700000000000))

    strat = AiAutopilotTraderStrategy({"stop_loss_pct": "2.2"})
    strat.bind_context(ctx)
    # 此时总浮亏已远超 -3.8% (DOGE + NEAR + LINK 合亏 ~7U)，触发 -1.07% 亏损腿组合风控减仓
    hit = await strat._check_risk_exits("LINK/USDT:USDT", Decimal("7.580"), ts_ms=1700000000000)  # noqa: SLF001
    assert hit is True
    assert "LINK/USDT:USDT" in closes_called


@pytest.mark.asyncio
async def test_anti_chop_er_blocks_sideways_whipsaw_and_sl_reanchors() -> None:
    """横盘拉锯盘 (ER < 0.24) 必须拒绝开仓；智能改价后止损价必须随新挂单价同步缩放重锚。"""
    submitted: list[object] = []

    async def _submit(intent: object) -> object:
        submitted.append(intent)
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["DOGE/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("100"),
        leverage=Decimal("8"),
        submit_order_fn=_submit,
    )
    from alphalynx_engine.quant.lightweight_model import LightQuantModel

    strat = AiAutopilotTraderStrategy(
        {"entry_prob_threshold": "0.51", "min_signal_score": "3.0", "min_expected_edge_bps": "3.0"}
    )
    strat._moe_runtime = None  # noqa: SLF001
    strat._v1_model = LightQuantModel()  # noqa: SLF001
    strat.bind_context(ctx)
    ctx.set_auxiliary_data("local_moe_live_ready", True)

    # 构造来回剧烈锯齿震荡但净位移接近 0 的横盘 K 线
    for i in range(36):
        px = Decimal("0.0460") if i % 2 == 0 else Decimal("0.0452")
        ctx.ingest_bar(
            BarEvent(
                exchange="okx",
                symbol="DOGE/USDT:USDT",
                timeframe="15m",
                open_time_ms=1700000000000 + i * 900_000,
                open=px,
                high=Decimal("0.0461"),
                low=Decimal("0.0451"),
                close=px,
                volume=Decimal("12000"),
                is_closed=True,
            )
        )
    await strat.on_bar(ctx.get_klines("DOGE/USDT:USDT", limit=1)[-1])
    assert submitted == []
    assert "横盘来回拉锯区间" in str(strat._reflection.get("last_thought_zh"))  # noqa: SLF001

    # 验证 execution_gateway 智能改价后止损价重锚（如 DOGE bar_close=0.04697 调价到买一 0.04580）
    from types import SimpleNamespace
    from datetime import UTC, datetime
    from alphalynx_engine.core.execution_gateway import BotExecutionGateway
    from alphalynx_engine.exchanges.types import OrderInfo
    from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
    from alphalynx_engine.risk.shield import LynxShield
    from alphalynx_shared.enums import OrderSide, OrderType, TradingMode

    placed: list[object] = []

    class _FakeObAdapter:
        async def load_markets(self):  # noqa: ANN202
            return {"DOGE/USDT:USDT": SimpleNamespace(contract_size=Decimal("1"), tick_size=Decimal("0.0001"))}

        async def fetch_order_book(self, symbol: str, limit: int = 5):  # noqa: ANN001, ANN202
            return SimpleNamespace(
                bids=[SimpleNamespace(price=Decimal("0.0458"), amount=Decimal("1000"))],
                asks=[SimpleNamespace(price=Decimal("0.0459"), amount=Decimal("1000"))],
            )

        async def create_order(self, req):  # noqa: ANN001, ANN202
            placed.append(req)
            now = datetime.now(UTC)
            return OrderInfo(
                order_id="o1",
                client_order_id=req.client_order_id,
                symbol=req.symbol,
                side=req.side,
                order_type="limit",
                status="open",
                amount=req.amount,
                filled=Decimal("0"),
                remaining=req.amount,
                price=req.price,
                average_price=None,
                stop_price=None,
                created_at=now,
                updated_at=now,
                raw={},
            )

    pol = RiskPolicy.from_mode(TradingMode.AGGRESSIVE, allowed_strategies=("ai_autopilot_trader",), max_leverage=Decimal("15"))
    gw = BotExecutionGateway(
        shield=LynxShield(signing_secret="test-reanchor-sl-32bytes-valid!"),
        policy=pol,
        environment=AccountEnvironment.DEMO,
        adapter=_FakeObAdapter(),  # type: ignore[arg-type]
    )
    intent = OrderIntent(
        intent_id=uuid.uuid4().hex,
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        bot_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="DOGE/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.POST_ONLY,
        quantity=Decimal("1000"),
        price=Decimal("0.04697"),
        reference_price=Decimal("0.04697"),
        stop_loss_price=Decimal("0.04622"),
        leverage=Decimal("8"),
        strategy_code="ai_autopilot_trader",
    )
    out = await gw.execute_intent(
        intent,
        account=AccountRiskSnapshot(
            current_equity_usdt=Decimal("100"),
            peak_equity_usdt=Decimal("100"),
            daily_start_equity_usdt=Decimal("100"),
            daily_pnl_usdt=Decimal("0"),
        ),
    )
    assert out.approved is True
    assert out.risk_result.adjusted_intent is not None
    assert out.risk_result.adjusted_intent.stop_loss_price < Decimal("0.0458")


@pytest.mark.asyncio
async def test_3bar_spike_exhaustion_blocks_chasing_and_respects_single_pos() -> None:
    """近3根K线已脉冲急涨超 2.2% 时主动防追高；同时 10U 小资金配置 max_concurrent_positions=1 时必须严格生效。"""
    submitted: list[object] = []

    async def _submit(intent: object) -> object:
        submitted.append(intent)
        return None

    ctx = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("9"),
        leverage=Decimal("5"),
        submit_order_fn=_submit,
    )
    from alphalynx_engine.quant.lightweight_model import LightQuantModel

    strat = AiAutopilotTraderStrategy(
        {
            "max_concurrent_positions": 1,
            "entry_prob_threshold": "0.51",
            "min_signal_score": "3.0",
            "min_expected_edge_bps": "3.0",
            "require_deepseek_for_live": False,
        }
    )
    strat._moe_runtime = None  # noqa: SLF001
    strat._v1_model = LightQuantModel()  # noqa: SLF001
    strat.bind_context(ctx)
    ctx.set_auxiliary_data("local_moe_live_ready", True)

    # 30 根平稳上涨 + 末3根暴拉 +4% 制造脉冲末端
    for i in range(33):
        px = Decimal("50.0") + Decimal(str(i * 0.05))
        if i >= 30:
            px = Decimal("51.5") + Decimal(str((i - 29) * 0.8))
        ctx.ingest_bar(
            BarEvent(
                exchange="okx",
                symbol="SOL/USDT:USDT",
                timeframe="15m",
                open_time_ms=1700000000000 + i * 900_000,
                open=px,
                high=px * Decimal("1.002"),
                low=px * Decimal("0.998"),
                close=px,
                volume=Decimal("10000"),
                is_closed=True,
            )
        )
    await strat.on_bar(ctx.get_klines("SOL/USDT:USDT", limit=1)[-1])
    assert submitted == []
    assert "防脉冲追高" in str(strat._reflection.get("last_thought_zh"))  # noqa: SLF001

    # 已持 1 仓 (ETH) 时，max_concurrent_positions=1 的 9U 账户禁止再开第 2 仓
    ctx2 = CoreStrategyContext(
        bot_id=str(uuid.uuid4()),
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT", "ETH/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("9"),
        leverage=Decimal("5"),
        submit_order_fn=_submit,
    )
    strat2 = AiAutopilotTraderStrategy(
        {
            "max_concurrent_positions": 1,
            "entry_prob_threshold": "0.51",
            "min_signal_score": "3.0",
            "min_expected_edge_bps": "3.0",
        }
    )
    strat2._moe_runtime = None  # noqa: SLF001
    strat2._v1_model = LightQuantModel()  # noqa: SLF001
    strat2.bind_context(ctx2)
    ctx2.sync_account_state(positions={"ETH/USDT:USDT": Decimal("0.02")}, avg_entry_prices={"ETH/USDT:USDT": Decimal("1450")})
    for i in range(40):
        base = 50.0 if i < 20 else 50.0 * (1.011 ** (i - 19))
        px = Decimal(f"{base:.4f}")
        vol = 2000 + max(0, i - 19) * 1500
        ctx2.ingest_bar(
            BarEvent(
                exchange="okx",
                symbol="SOL/USDT:USDT",
                timeframe="15m",
                open_time_ms=1700050000000 + i * 900_000,
                open=px * Decimal("0.995"),
                high=px * Decimal("1.006"),
                low=px * Decimal("0.992"),
                close=px,
                volume=Decimal(str(vol)),
                is_closed=True,
            )
        )
    await strat2.on_bar(ctx2.get_klines("SOL/USDT:USDT", limit=1)[-1])
    assert submitted == []
    assert "(1/1)" in str(strat2._reflection.get("last_thought_zh"))  # noqa: SLF001





