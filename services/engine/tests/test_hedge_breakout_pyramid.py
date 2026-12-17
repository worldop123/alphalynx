from decimal import Decimal
import pytest

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
)
from alphalynx_engine.core.events import BarEvent, FillEvent, TickEvent
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.core.strategy import CoreStrategyContext
from alphalynx_engine.strategies.hedge_pyramid import HedgeBreakoutPyramidStrategy


def _make_ctx(equity: Decimal = Decimal("100")) -> CoreStrategyContext:
    return CoreStrategyContext(
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT", "AVAX/USDT:USDT"],
        strategy_key="hedge_breakout_pyramid",
        allocated_capital=equity,
        leverage=Decimal("4"),
    )


def _bar(symbol: str, idx: int, close: str, spread_pct: Decimal = Decimal("0.004")) -> BarEvent:
    c = Decimal(close)
    return BarEvent(
        exchange=ExchangeId.OKX,
        symbol=symbol,
        timeframe="5m",
        open_time_ms=1_700_000_000_000 + idx * 300_000,
        open=c,
        high=c * (Decimal("1") + spread_pct),
        low=c * (Decimal("1") - spread_pct),
        close=c,
        volume=Decimal("1000"),
        is_closed=True,
    )


@pytest.mark.asyncio
async def test_hedge_pyramid_registry_and_maker_dual_entry() -> None:
    reg = get_strategy_registry()
    schema = reg.get_strategy_schema("hedge_breakout_pyramid")
    assert schema["key"] == "hedge_breakout_pyramid"

    ctx = _make_ctx(Decimal("100"))
    strat = HedgeBreakoutPyramidStrategy(
        {
            "long_symbol": "SOL/USDT:USDT",
            "short_symbol": "AVAX/USDT:USDT",
            "smart_pair_direction": False,
            "use_maker_entry": True,
            "probe_leverage": 4,
            "min_vol_bps": "5.0",
        }
    )
    strat.bind_context(ctx)
    await strat.on_start()

    # 第一根K线只有 SOL 价格，等待 AVAX 同步
    b_sol = _bar("SOL/USDT:USDT", 1, "60")
    ctx.ingest_bar(b_sol)
    await strat.on_bar(b_sol)
    assert ctx.drain_submitted_intents() == []

    # 收到 AVAX 价格后立即发出双腿 Post-Only 低倍对锁探路单
    b_avax = _bar("AVAX/USDT:USDT", 1, "10")
    ctx.ingest_bar(b_avax)
    await strat.on_bar(b_avax)
    intents = ctx.drain_submitted_intents()
    assert len(intents) == 2

    # 同一根K线若挂单尚未成交（get_position仍为0），紧接着收到另一腿 bar 不得重复对冲开反向单
    b_sol_dup = _bar("SOL/USDT:USDT", 1, "60.05")
    ctx.ingest_bar(b_sol_dup)
    await strat.on_bar(b_sol_dup)
    assert ctx.drain_submitted_intents() == []
    by_sym = {i.symbol: i for i in intents}
    assert by_sym["SOL/USDT:USDT"].side == OrderSide.BUY
    assert by_sym["SOL/USDT:USDT"].order_type == OrderType.POST_ONLY
    assert by_sym["SOL/USDT:USDT"].leverage == Decimal("4")
    assert by_sym["AVAX/USDT:USDT"].side == OrderSide.SELL
    assert by_sym["AVAX/USDT:USDT"].order_type == OrderType.POST_ONLY
    assert by_sym["AVAX/USDT:USDT"].leverage == Decimal("4")


@pytest.mark.asyncio
async def test_hedge_pyramid_blocks_loss_harvest_then_pyramids_dynamic_leverage_and_harvests() -> None:
    ctx = _make_ctx(Decimal("100"))
    strat = HedgeBreakoutPyramidStrategy(
        {
            "long_symbol": "SOL/USDT:USDT",
            "short_symbol": "AVAX/USDT:USDT",
            "smart_pair_direction": False,
            "use_maker_entry": True,
            "probe_margin_pct": "14.0",
            "probe_leverage": 4,
            "max_dynamic_leverage": 15,
            "pyramid_trigger_roi_pct": "0.80",
            "cut_loser_when_covered": True,
            "min_cover_profit_pct": "0.30",
            "high_profit_harvest_pct": "2.20",
            "cooldown_bars": 0,
        }
    )
    strat.bind_context(ctx)
    await strat.on_start()

    # 初始化价格与仓位（14% * 4x = 56U 名义 -> ~0.93 SOL 多 + ~5.6 AVAX 空）
    ctx.sync_account_state(
        equity_usdt=Decimal("100"),
        balances={"USDT": Decimal("100")},
        positions={"SOL/USDT:USDT": Decimal("0.93"), "AVAX/USDT:USDT": Decimal("-5.6")},
        avg_entry_prices={"SOL/USDT:USDT": Decimal("60"), "AVAX/USDT:USDT": Decimal("10")},
    )
    await strat.on_fill(
        FillEvent(
            trade_id="f1",
            order_id="o1",
            client_order_id="c1",
            symbol="SOL/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("60"),
            amount=Decimal("0.93"),
            fee=Decimal("0.011"),
            fee_currency="USDT",
            realized_pnl=Decimal("0"),
            ts_ms=1000,
        )
    )
    await strat.on_fill(
        FillEvent(
            trade_id="f2",
            order_id="o2",
            client_order_id="c2",
            symbol="AVAX/USDT:USDT",
            side=OrderSide.SELL,
            price=Decimal("10"),
            amount=Decimal("5.6"),
            fee=Decimal("0.011"),
            fee_currency="USDT",
            realized_pnl=Decimal("0"),
            ts_ms=1001,
        )
    )

    # 场景1：两腿几乎同比例抵消（SOL +0.2% = +0.11U，AVAX +0.2% = -0.11U），扣除手续费后净亏 -> 绝不错误收割！
    await strat.on_tick(TickEvent(exchange=ExchangeId.OKX, symbol="SOL/USDT:USDT", last=Decimal("60.12"), ts_ms=2000))
    await strat.on_tick(TickEvent(exchange=ExchangeId.OKX, symbol="AVAX/USDT:USDT", last=Decimal("10.02"), ts_ms=2001))
    assert ctx.drain_submitted_intents() == []

    # 场景1b：即使 SOL 涨了 +0.9%（达到 trigger_roi），但若 AVAX 也逆向涨了 +0.9% 导致合并扣费净收益为负 -> 严禁提前加大杠杆！
    b_avax_tie = _bar("AVAX/USDT:USDT", 15, "10.09")
    ctx.ingest_bar(b_avax_tie)
    await strat.on_bar(b_avax_tie)
    b_sol_tie = _bar("SOL/USDT:USDT", 15, "60.54")
    ctx.ingest_bar(b_sol_tie)
    await strat.on_bar(b_sol_tie)
    assert ctx.drain_submitted_intents() == []
    assert strat._pyramid_count == 0

    # 场景2：SOL 向上强势突破 +1.5%（60.90），AVAX 微涨 +0.2%（10.02）
    # 胜腿浮盈 +0.837U，亏腿 -0.112U，扣除手续费后净赚 > 0.30U -> 确认稳定净盈后平掉亏腿 + 动态高杠杆加仓！
    b_avax2 = _bar("AVAX/USDT:USDT", 2, "10.02")
    ctx.ingest_bar(b_avax2)
    await strat.on_bar(b_avax2)
    b_sol2 = _bar("SOL/USDT:USDT", 2, "60.90")
    ctx.ingest_bar(b_sol2)
    await strat.on_bar(b_sol2)

    actions = ctx.drain_submitted_intents()
    assert len(actions) == 2
    add_intent = next(i for i in actions if not i.reduce_only)
    cut_intent = next(i for i in actions if i.reduce_only)
    assert actions[0].reduce_only is True  # 先平亏腿锁风险，再拉高杠杆加仓胜腿！
    assert add_intent.symbol == "SOL/USDT:USDT"
    assert add_intent.side == OrderSide.BUY
    assert add_intent.leverage >= Decimal("8")
    assert add_intent.leverage <= Decimal("15")
    assert cut_intent.symbol == "AVAX/USDT:USDT"
    assert cut_intent.side == OrderSide.BUY  # 平掉 AVAX 空头

    # 同步加仓后且 AVAX 亏腿已平仓的状态（记入 AVAX 真实平仓亏损 -0.112U）
    new_sol_qty = Decimal("0.93") + add_intent.quantity
    ctx.sync_account_state(
        equity_usdt=Decimal("100.6"),
        balances={"USDT": Decimal("100.6")},
        positions={"SOL/USDT:USDT": new_sol_qty},
        avg_entry_prices={"SOL/USDT:USDT": Decimal("60.45")},
    )
    await strat.on_fill(
        FillEvent(
            trade_id="f3",
            order_id="o3",
            client_order_id="c3",
            symbol="AVAX/USDT:USDT",
            side=OrderSide.BUY,
            price=Decimal("10.02"),
            amount=Decimal("5.6"),
            fee=Decimal("0.028"),
            fee_currency="USDT",
            realized_pnl=Decimal("-0.112"),
            ts_ms=3000,
        )
    )

    # 场景3：SOL 继续爆拉到 62.10（加杠杆后的顺势仓位大赚），扣除全部手续费和亏腿平仓亏损后远远突破 2.2% 目标 -> 全自动收割！
    await strat.on_tick(TickEvent(exchange=ExchangeId.OKX, symbol="SOL/USDT:USDT", last=Decimal("62.10"), ts_ms=4000))
    harvest_intents = ctx.drain_submitted_intents()
    assert len(harvest_intents) == 1
    assert harvest_intents[0].symbol == "SOL/USDT:USDT"
    assert harvest_intents[0].side == OrderSide.SELL
    assert harvest_intents[0].reduce_only is True
    assert strat._stats["cycles_completed"] == 1
    assert strat._stats["cycles_profitable"] == 1
    assert strat._stats["total_net_harvest_usdt"] > 2.2


@pytest.mark.asyncio
async def test_hedge_pyramid_stops_bleeding_on_whipsaw_loss() -> None:
    ctx = _make_ctx(Decimal("100"))
    strat = HedgeBreakoutPyramidStrategy(
        {
            "long_symbol": "SOL/USDT:USDT",
            "short_symbol": "AVAX/USDT:USDT",
            "max_cycle_loss_pct": "2.0",
        }
    )
    strat.bind_context(ctx)
    await strat.on_start()
    ctx.sync_account_state(
        equity_usdt=Decimal("100"),
        balances={"USDT": Decimal("100")},
        positions={"SOL/USDT:USDT": Decimal("1.0"), "AVAX/USDT:USDT": Decimal("-6.0")},
        avg_entry_prices={"SOL/USDT:USDT": Decimal("60"), "AVAX/USDT:USDT": Decimal("10")},
    )
    # 两腿反向双杀：SOL 跌 -2.0U，AVAX 涨 -0.5U -> 合并亏损超 -2.0% 本金，触发防震荡双杀硬止损
    await strat.on_tick(TickEvent(exchange=ExchangeId.OKX, symbol="SOL/USDT:USDT", last=Decimal("58.0"), ts_ms=2000))
    await strat.on_tick(TickEvent(exchange=ExchangeId.OKX, symbol="AVAX/USDT:USDT", last=Decimal("10.1"), ts_ms=2001))
    exits = ctx.drain_submitted_intents()
    assert len(exits) == 2
    assert all(i.reduce_only for i in exits)
