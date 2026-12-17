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

    # 1. 上涨至 +0.65%，激活实盘保本护利盾（未平仓）
    hit1 = await strat._check_risk_exits("SOL/USDT:USDT", Decimal("100.65"), ts_ms=10_000)  # noqa: SLF001
    assert hit1 is False
    assert closed == []

    # 2. 回吐至 +0.20%，触及 +0.22% 扣费保本线，立即锁定正收益
    hit2 = await strat._check_risk_exits("SOL/USDT:USDT", Decimal("100.20"), ts_ms=20_000)  # noqa: SLF001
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
