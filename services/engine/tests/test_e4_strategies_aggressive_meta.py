"""单元测试：内置策略库 3.0 第二批（激进 5 个 + 专业与元策略 4 个，共 9 个策略）。"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from alphalynx_engine.core.events import BarEvent, TimerEvent
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.core.strategy import CoreStrategyContext
from alphalynx_engine.strategies import (
    CrossExchangeSpreadV2Strategy,
    DynamicKellyAllocatorParams,
    DynamicKellyAllocatorStrategy,
    LiquidationReversalStrategy,
    MacroEventDrivenStrategy,
    NewListingMomentumStrategy,
    ProfitSnowballStrategy,
    SmartLiquidationHunterStrategy,
    StrategyDecayMonitorStrategy,
    TriangularArbScannerStrategy,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    TradingMode,
)
from alphalynx_shared.types import ZERO, to_utc_ms
from pydantic import ValidationError as PydanticValidationError

E4_KEYS = (
    "profit_snowball",
    "liquidation_reversal",
    "smart_liquidation_hunter",
    "new_listing_momentum",
    "event_driven",
    "cross_exchange_spread_v2",
    "triangular_arb_scanner",
    "dynamic_kelly_allocator",
    "strategy_decay_monitor",
)


def _ctx(
    strategy_key: str,
    *,
    market_type: MarketType = MarketType.LINEAR_PERP,
    capital: Decimal = Decimal("200"),
) -> CoreStrategyContext:
    return CoreStrategyContext(
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=market_type,
        symbols=["BTC/USDT:USDT"],
        strategy_key=strategy_key,
        allocated_capital=capital,
    )


def _bar(
    symbol: str,
    close: Decimal,
    *,
    open_: Decimal | None = None,
    low: Decimal | None = None,
    high: Decimal | None = None,
) -> BarEvent:
    o = open_ if open_ is not None else close
    lo = low if low is not None else min(o, close)
    hi = high if high is not None else max(o, close)
    return BarEvent(
        exchange="okx",
        symbol=symbol,
        timeframe="15m",
        open_time_ms=to_utc_ms(datetime(2026, 12, 10, 15, 0, tzinfo=UTC)),
        open=o,
        high=hi,
        low=lo,
        close=close,
        volume=Decimal("500"),
    )


def test_e4_all_9_strategies_registered_mode_gated_and_compliant() -> None:
    registry = get_strategy_registry()
    all_items = {item["key"]: item for item in registry.list_strategies()}
    assert set(E4_KEYS).issubset(all_items.keys())
    assert len(all_items) >= 43

    # 激进类 5 个策略严禁在保守/稳健/均衡模式下运行
    aggressive_5 = (
        "profit_snowball",
        "liquidation_reversal",
        "smart_liquidation_hunter",
        "new_listing_momentum",
        "event_driven",
    )
    forbidden_terms = ("稳赚", "保本", "零风险", "必赚")
    for k in E4_KEYS:
        meta = all_items[k]
        assert meta["params_schema"]["properties"]
        assert meta["guide_zh"]["principle"] and meta["guide_zh"]["risk"]
        assert meta["default_backtest_config"]["lookback_days"] == 730
        assert meta["allowed_earn_tiers"]
        text = " ".join(str(v) for v in meta["guide_zh"].values())
        for bad in forbidden_terms:
            assert bad not in text
        if k in aggressive_5:
            allowed_modes = set(meta["allowed_trading_modes"])
            assert TradingMode.CONSERVATIVE.value not in allowed_modes
            assert TradingMode.STEADY.value not in allowed_modes
            assert TradingMode.BALANCED.value not in allowed_modes

    # new_listing_momentum 限定 L4，且默认关闭 manual_confirmed
    assert all_items["new_listing_momentum"]["allowed_earn_tiers"] == ["L4"]
    assert all_items["new_listing_momentum"]["default_params"]["manual_confirmed"] is False

    # triangular_arb_scanner 默认关闭且标注专业版
    assert all_items["triangular_arb_scanner"]["default_params"]["enabled"] is False
    assert all_items["triangular_arb_scanner"]["is_pro"] is True


async def test_e4_profit_snowball_forbids_loss_averaging_and_pyramids_above_1r() -> None:
    ctx = _ctx("profit_snowball", capital=Decimal("200"))
    strat = ProfitSnowballStrategy({"initial_risk_pct": "2", "initial_stop_loss_pct": "2.5"})
    strat.bind_context(ctx)
    await strat.on_start()

    ctx._latest_indicators["BTC/USDT:USDT"] = {
        "ema_12": Decimal("91000"),
        "ema_26": Decimal("89000"),
    }
    await strat.on_bar(_bar("BTC/USDT:USDT", Decimal("90000")))
    first = ctx.drain_submitted_intents()
    assert len(first) == 1
    assert first[0].side == OrderSide.BUY and first[0].stop_loss_price is not None

    # 模拟首仓进入微幅浮亏 -> 严禁亏损补仓
    qty = first[0].quantity
    ctx._positions["BTC/USDT:USDT"] = qty
    ctx._avg_entry_prices["BTC/USDT:USDT"] = Decimal("90000")
    await strat.on_bar(_bar("BTC/USDT:USDT", Decimal("89500")))
    assert ctx.drain_submitted_intents() == []

    # 价格大涨使浮盈 >= 1R（1R = 4U）-> 先推保本止损再滚仓
    await strat.on_bar(_bar("BTC/USDT:USDT", Decimal("95000")))
    pyramids = ctx.drain_submitted_intents()
    assert len(pyramids) == 1
    assert pyramids[0].side == OrderSide.BUY
    assert pyramids[0].metadata["snowball_layer"] == 2
    assert Decimal(pyramids[0].metadata["breakeven_stop"]) >= Decimal("90000")


async def test_e4_liquidation_hunter_listing_and_event_strategies() -> None:
    # liquidation_reversal
    c_liq = _ctx("liquidation_reversal")
    s_liq = LiquidationReversalStrategy(
        {"min_cluster_usdt": "1000000", "min_orderbook_imbalance": "1.5"}
    )
    s_liq.bind_context(c_liq)
    c_liq.set_auxiliary_data(
        "liquidation_cluster",
        {"long_liq_usdt": "2500000", "short_liq_usdt": "0", "bid_ask_imbalance": "2.1"},
    )
    await s_liq.on_bar(_bar("BTC/USDT:USDT", Decimal("88000")))
    i_liq = c_liq.drain_submitted_intents()
    assert (
        len(i_liq) == 1 and i_liq[0].side == OrderSide.BUY and i_liq[0].stop_loss_price is not None
    )

    # smart_liquidation_hunter（接针 + 严格时间止损强平）
    c_hunt = _ctx("smart_liquidation_hunter")
    s_hunt = SmartLiquidationHunterStrategy(
        {"min_drop_pct": "4", "min_lower_wick_ratio": "0.4", "max_hold_bars": 2}
    )
    s_hunt.bind_context(c_hunt)
    await s_hunt.on_start()
    await s_hunt.on_bar(
        _bar(
            "BTC/USDT:USDT",
            Decimal("88000"),
            open_=Decimal("90000"),
            low=Decimal("85000"),
            high=Decimal("90100"),
        )
    )
    buys = c_hunt.drain_submitted_intents()
    assert len(buys) == 1 and buys[0].side == OrderSide.BUY
    c_hunt._positions["BTC/USDT:USDT"] = buys[0].quantity
    c_hunt._avg_entry_prices["BTC/USDT:USDT"] = Decimal("88000")
    await s_hunt.on_bar(_bar("BTC/USDT:USDT", Decimal("88100")))
    assert c_hunt.drain_submitted_intents() == []
    await s_hunt.on_bar(_bar("BTC/USDT:USDT", Decimal("88200")))  # 满 2 根触发时间止损
    tsl = c_hunt.drain_submitted_intents()
    assert len(tsl) == 1 and tsl[0].reduce_only is True

    # new_listing_momentum（未手动确认时必拒，确认后才执行）
    c_new = _ctx("new_listing_momentum", market_type=MarketType.SPOT)
    s_default = NewListingMomentumStrategy()  # manual_confirmed=False
    s_default.bind_context(c_new)
    await s_default.on_start()
    c_new.set_auxiliary_data("new_listing_signal", {"listing_age_hours": "2", "radar_score": "92"})
    await s_default.on_bar(_bar("NEW/USDT", Decimal("1.5"), open_=Decimal("1.2")))
    assert c_new.drain_submitted_intents() == []

    s_ok = NewListingMomentumStrategy({"manual_confirmed": True, "order_notional_usdt": "50"})
    s_ok.bind_context(c_new)
    await s_ok.on_start()
    await s_ok.on_bar(_bar("NEW/USDT", Decimal("1.5"), open_=Decimal("1.2")))
    assert len(c_new.drain_submitted_intents()) == 1

    # event_driven（大额悬崖解锁触发做空对冲）
    c_ev = _ctx("event_driven")
    s_ev = MacroEventDrivenStrategy({"min_unlock_supply_pct": "2.0"})
    s_ev.bind_context(c_ev)
    c_ev.set_auxiliary_data(
        "macro_or_unlock_event",
        {"event_type": "token_unlock", "unlock_supply_pct": "4.5", "minutes_to_event": 30},
    )
    await s_ev.on_bar(_bar("ALT/USDT:USDT", Decimal("10")))
    i_ev = c_ev.drain_submitted_intents()
    assert len(i_ev) == 1 and i_ev[0].side == OrderSide.SELL


async def test_e4_spread_v2_triangular_kelly_and_decay_monitor() -> None:
    # cross_exchange_spread_v2（<3x 摩擦不交易，>3x 下单，单腿超时强制对冲）
    c_sp = _ctx("cross_exchange_spread_v2", market_type=MarketType.SPOT, capital=Decimal("5000"))
    s_sp = CrossExchangeSpreadV2Strategy(
        {
            "total_friction_bps": "10",
            "min_friction_multiple": "3.0",
            "single_leg_hedge_timeout_sec": 3,
        }
    )
    s_sp.bind_context(c_sp)
    await s_sp.on_start()
    c_sp.set_auxiliary_data(
        "cross_exchange_spread",
        {
            "buy_exchange": "okx",
            "sell_exchange": "binance",
            "buy_ask": "10000",
            "sell_bid": "10020",
        },
    )  # 20bps < 30bps，不得下单
    await s_sp.on_bar(_bar("BTC/USDT", Decimal("10010")))
    assert c_sp.drain_submitted_intents() == []

    c_sp.set_auxiliary_data(
        "cross_exchange_spread",
        {
            "buy_exchange": "okx",
            "sell_exchange": "binance",
            "buy_ask": "10000",
            "sell_bid": "10050",
        },
    )  # 50bps > 30bps -> 正常双腿挂单
    await s_sp.on_bar(_bar("BTC/USDT", Decimal("10025")))
    assert len(c_sp.drain_submitted_intents()) == 2

    c_sp.set_auxiliary_data(
        "unhedged_single_leg",
        {
            "filled_side": "buy",
            "filled_qty": "0.05",
            "mark_price": "10000",
            "exchange": "okx",
            "symbol": "BTC/USDT",
            "elapsed_sec": 5,
        },
    )
    await s_sp.on_bar(_bar("BTC/USDT", Decimal("10000")))
    hedge_ord = c_sp.drain_submitted_intents()
    assert len(hedge_ord) == 1 and hedge_ord[0].side == OrderSide.SELL and hedge_ord[0].reduce_only

    # triangular_arb_scanner（默认关闭，开启后仅 VIP/零费率满足门槛才下单）
    c_tri = _ctx("triangular_arb_scanner", market_type=MarketType.SPOT, capital=Decimal("5000"))
    s_tri_off = TriangularArbScannerStrategy()
    s_tri_off.bind_context(c_tri)
    await s_tri_off.on_start()
    c_tri.set_auxiliary_data(
        "triangular_quotes",
        {"btc_usdt_ask": "100000", "eth_btc_ask": "0.03", "eth_usdt_bid": "3020"},
    )
    await s_tri_off.on_bar(_bar("BTC/USDT", Decimal("100000")))
    assert c_tri.drain_submitted_intents() == []

    s_tri_on = TriangularArbScannerStrategy({"enabled": True, "fee_per_leg_bps": "0"})
    s_tri_on.bind_context(c_tri)
    await s_tri_on.on_start()
    await s_tri_on.on_bar(_bar("BTC/USDT", Decimal("100000")))
    assert len(c_tri.drain_submitted_intents()) == 1

    # dynamic_kelly_allocator（超过 0.25 硬拦截，且正常应用相关性惩罚）
    with pytest.raises(PydanticValidationError):
        DynamicKellyAllocatorParams(max_kelly_fraction=Decimal("0.50"))
    c_k = _ctx("dynamic_kelly_allocator", capital=Decimal("10000"))
    s_k = DynamicKellyAllocatorStrategy()
    s_k.bind_context(c_k)
    await s_k.on_start()
    c_k.set_auxiliary_data(
        "kelly_sub_strategies",
        [
            {
                "strategy_key": "trend_following",
                "win_rate": "0.60",
                "payoff_ratio": "2.0",
                "avg_correlation": "0.8",
            },
            {
                "strategy_key": "funding_rotation",
                "win_rate": "0.70",
                "payoff_ratio": "1.5",
                "avg_correlation": "0.1",
            },
        ],
    )
    await s_k.on_timer(TimerEvent(timer_id="k1", interval_seconds=3600, fired_at_ms=0))
    allocs = s_k.save_state()["allocations"]
    assert ZERO < Decimal(allocs["trend_following"]) <= Decimal("25.00")
    assert Decimal(allocs["funding_rotation"]) <= Decimal("25.00")

    # strategy_decay_monitor（健康 vs 降权 vs 严重衰退暂停并告警）
    c_dm = _ctx("strategy_decay_monitor", capital=Decimal("10000"))
    s_dm = StrategyDecayMonitorStrategy()
    s_dm.bind_context(c_dm)
    await s_dm.on_start()
    c_dm.set_auxiliary_data(
        "strategy_decay_metrics",
        [
            {
                "strategy_key": "s_ok",
                "backtest_sharpe": "2.0",
                "live_rolling_sharpe": "1.8",
                "backtest_max_drawdown_pct": "10",
                "live_drawdown_pct": "6",
            },
            {
                "strategy_key": "s_warn",
                "backtest_sharpe": "2.0",
                "live_rolling_sharpe": "0.9",
                "backtest_max_drawdown_pct": "10",
                "live_drawdown_pct": "12",
            },
            {
                "strategy_key": "s_bad",
                "backtest_sharpe": "2.0",
                "live_rolling_sharpe": "-0.4",
                "backtest_max_drawdown_pct": "10",
                "live_drawdown_pct": "25",
            },
        ],
    )
    await s_dm.on_timer(TimerEvent(timer_id="d1", interval_seconds=3600, fired_at_ms=0))
    reps = {r["strategy_key"]: r for r in s_dm.save_state()["decay_reports"]}
    assert reps["s_ok"]["status"] == "healthy" and reps["s_ok"]["notify_user"] is False
    assert reps["s_warn"]["status"] == "deweighted" and reps["s_warn"]["notify_user"] is True
    assert reps["s_bad"]["status"] == "paused" and reps["s_bad"]["recommended_weight_pct"] == "0"
