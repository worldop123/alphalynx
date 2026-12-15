"""单元测试：内置策略库 3.0 第一批（保守 8 个 + 均衡 9 个，共 17 个新策略）。"""

from datetime import UTC, datetime
from decimal import Decimal

from alphalynx_engine.core.events import BarEvent, FundingEvent, TimerEvent
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.core.strategy import CoreStrategyContext
from alphalynx_engine.strategies import (
    BasisRolloverStrategy,
    CrossExchangeFundingStrategy,
    CrossSectionalMomentumStrategy,
    DualInvestmentPickerStrategy,
    EarnBackedGridStrategy,
    EarnSweeperStrategy,
    FundingMeanReversionStrategy,
    FundingRotationStrategy,
    MultiAssetTrendStrategy,
    OptionIronCondorStrategy,
    OptionVolatilityArbStrategy,
    OptionWheelStrategy,
    PairsTradingStrategy,
    SessionSeasonalityStrategy,
    ValueAveragingStrategy,
    VolTargetOverlayStrategy,
    WeekendLowVolGridStrategy,
)
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, OrderSide
from alphalynx_shared.types import ZERO, to_utc_ms

E3_CONSERVATIVE_KEYS = (
    "earn_backed_grid",
    "funding_rotation",
    "cross_exchange_funding",
    "basis_rollover",
    "option_wheel",
    "earn_sweeper",
    "dual_investment_picker",
    "value_averaging",
)

E3_BALANCED_KEYS = (
    "multi_asset_trend",
    "cross_sectional_momentum",
    "vol_target_overlay",
    "pairs_trading",
    "funding_mean_reversion",
    "session_seasonality",
    "option_iron_condor",
    "option_volatility_arb",
    "weekend_low_vol_grid",
)


def _ctx(
    strategy_key: str,
    *,
    market_type: MarketType = MarketType.SPOT,
    equity: Decimal = Decimal("10000"),
    available: Decimal = Decimal("10000"),
) -> CoreStrategyContext:
    _ = equity
    return CoreStrategyContext(
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=market_type,
        symbols=["BTC/USDT"],
        strategy_key=strategy_key,
        allocated_capital=available,
    )


def _bar(symbol: str, price: Decimal, dt: datetime | None = None) -> BarEvent:
    ts = dt or datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    return BarEvent(
        exchange="okx",
        symbol=symbol,
        timeframe="1h",
        open_time_ms=to_utc_ms(ts),
        open=price,
        high=price * Decimal("1.005"),
        low=price * Decimal("0.995"),
        close=price,
        volume=Decimal("100"),
    )


def test_e3_all_17_new_strategies_registered_with_schema_docs_backtest_and_compliance() -> None:
    registry = get_strategy_registry()
    all_keys = {item["key"] for item in registry.list_strategies()}
    expected = set(E3_CONSERVATIVE_KEYS) | set(E3_BALANCED_KEYS)
    assert expected.issubset(all_keys)
    assert len(all_keys) >= 34

    forbidden_terms = ("稳赚", "保本", "零风险", "必赚")
    for key in sorted(expected):
        schema = registry.get_strategy_schema(key)
        assert schema["params_schema"]["properties"] is not None
        assert schema["guide_zh"]["principle"]
        assert schema["guide_zh"]["applicable_market"]
        assert schema["guide_zh"]["risk"]
        assert schema["guide_zh"]["capital_advice"]
        assert len(schema["allowed_trading_modes"]) >= 1
        assert len(schema["allowed_earn_tiers"]) >= 1
        bt = schema["default_backtest_config"]
        assert bt["lookback_days"] == 730
        assert any("BTC" in s or "ETH" in s for s in bt["symbols"])

        full_text = " ".join(
            [
                str(schema["name"]),
                str(schema["guide_zh"]["principle"]),
                str(schema["guide_zh"]["applicable_market"]),
                str(schema["guide_zh"]["risk"]),
                str(schema["guide_zh"]["capital_advice"]),
            ]
        )
        for bad in forbidden_terms:
            assert bad not in full_text, f"策略 {key} 文案出现禁用承诺词: {bad}"


async def test_e3_conservative_strategies_behavior() -> None:
    # 1. earn_backed_grid
    c1 = _ctx("earn_backed_grid")
    s1 = EarnBackedGridStrategy({"lower_price": "50000", "upper_price": "70000", "grid_count": 10})
    s1.bind_context(c1)
    await s1.on_start()
    await s1.on_bar(_bar("BTC/USDT", Decimal("60000")))
    await s1.on_bar(_bar("BTC/USDT", Decimal("58000")))
    intents1 = c1.drain_submitted_intents()
    assert len(intents1) == 1
    assert intents1[0].side == OrderSide.BUY
    assert Decimal(intents1[0].metadata["earn_pool_usdt"]) > ZERO

    # 2. funding_rotation
    c2 = _ctx("funding_rotation", market_type=MarketType.LINEAR_PERP)
    s2 = FundingRotationStrategy({"min_annual_funding_pct": "12", "top_n_holdings": 2})
    s2.bind_context(c2)
    await s2.on_start()
    c2.set_auxiliary_data(
        "funding_universe",
        [
            {
                "symbol": "ETH/USDT:USDT",
                "funding_rate_8h": "0.0005",
                "volume_24h_usdt": "50000000",
                "price": "3000",
            }
        ],
    )
    await s2.on_funding(
        FundingEvent(
            exchange="okx",
            symbol="ETH/USDT:USDT",
            funding_rate=Decimal("0.0005"),
            mark_price=Decimal("3000"),
            next_funding_ts_ms=to_utc_ms(datetime(2026, 12, 10, 16, 0, tzinfo=UTC)),
        )
    )
    intents2 = c2.drain_submitted_intents()
    assert len(intents2) == 2
    assert {i.side for i in intents2} == {OrderSide.BUY, OrderSide.SELL}

    # 3. cross_exchange_funding（双边建仓 + 保证金超限联动减仓）
    c3 = _ctx("cross_exchange_funding", market_type=MarketType.LINEAR_PERP)
    s3 = CrossExchangeFundingStrategy({"max_margin_ratio_pct": "65"})
    s3.bind_context(c3)
    c3.set_auxiliary_data(
        "cross_exchange_funding",
        {
            "is_open": False,
            "long_exchange": "okx",
            "short_exchange": "binance",
            "long_rate_8h": "-0.0002",
            "short_rate_8h": "0.0004",
            "mark_price": "90000",
        },
    )
    await s3.on_funding(
        FundingEvent("okx", "BTC/USDT:USDT", Decimal("0.0004"), Decimal("90000"), 0)
    )
    open_legs = c3.drain_submitted_intents()
    assert len(open_legs) == 2
    assert open_legs[0].exchange == ExchangeId.OKX
    assert open_legs[1].exchange == ExchangeId.BINANCE

    c3.set_auxiliary_data(
        "cross_exchange_funding",
        {
            "is_open": True,
            "long_exchange": "okx",
            "short_exchange": "binance",
            "long_margin_ratio_pct": "70",
            "short_margin_ratio_pct": "20",
            "mark_price": "90000",
        },
    )
    await s3.on_funding(
        FundingEvent("okx", "BTC/USDT:USDT", Decimal("0.0004"), Decimal("90000"), 0)
    )
    del_legs = c3.drain_submitted_intents()
    assert len(del_legs) == 2
    assert all(i.reduce_only is True for i in del_legs)

    # 4. basis_rollover（接近到期自动平旧开新展期）
    c4 = _ctx("basis_rollover", market_type=MarketType.DELIVERY)
    c4._positions["BTC-261225"] = Decimal("-0.02")
    s4 = BasisRolloverStrategy({"rollover_days_before_expiry": 3, "min_annualized_basis_pct": "8"})
    s4.bind_context(c4)
    c4.set_auxiliary_data(
        "delivery_contracts",
        {
            "spot_price": "90000",
            "near_symbol": "BTC-261225",
            "near_price": "90200",
            "near_dte_days": 2,
            "next_symbol": "BTC-270326",
            "next_price": "93500",
            "next_dte_days": 90,
        },
    )
    await s4.on_bar(_bar("BTC/USDT", Decimal("90000")))
    roll_intents = c4.drain_submitted_intents()
    assert len(roll_intents) == 2
    assert roll_intents[0].symbol == "BTC-261225" and roll_intents[0].reduce_only is True
    assert roll_intents[1].symbol == "BTC-270326" and roll_intents[1].side == OrderSide.SELL

    # 5. option_wheel（无现货卖 CSP -> 接币后卖 Covered Call）
    c5 = _ctx("option_wheel", market_type=MarketType.OPTION)
    s5 = OptionWheelStrategy()
    s5.bind_context(c5)
    await s5.on_start()
    c5.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-PUT-85000",
                "right": "put",
                "dte_days": 14,
                "delta": "-0.25",
                "mark_price": "0.02",
                "strike": "85000",
            },
            {
                "symbol": "BTC-CALL-98000",
                "right": "call",
                "dte_days": 14,
                "delta": "0.25",
                "mark_price": "0.025",
                "strike": "98000",
            },
        ],
    )
    await s5.on_bar(_bar("BTC/USDT", Decimal("90000")))
    csp_intents = c5.drain_submitted_intents()
    assert len(csp_intents) == 1
    assert csp_intents[0].symbol == "BTC-PUT-85000"
    c5._positions["BTC/USDT"] = Decimal("0.2")
    await s5.on_bar(_bar("BTC/USDT", Decimal("90000")))
    cc_intents = c5.drain_submitted_intents()
    assert len(cc_intents) == 1
    assert cc_intents[0].symbol == "BTC-CALL-98000"

    # 6. earn_sweeper（超额清扫 & 无权限降级提示）
    c6 = _ctx("earn_sweeper", available=Decimal("2500"))
    c6._balances["USDT"] = Decimal("2500")
    s6 = EarnSweeperStrategy({"safety_buffer_usdt": "500", "has_earn_api_permission": False})
    s6.bind_context(c6)
    await s6.on_start()
    await s6.on_timer(TimerEvent(timer_id="t1", interval_seconds=60, fired_at_ms=0))
    st6 = s6.save_state()
    assert st6["last_sweep_action"]["action"] == "subscribe"
    assert st6["last_sweep_action"]["amount"] == "2000.00"
    assert st6["last_sweep_action"]["mode"] == "reminder_only"

    # 7. dual_investment_picker
    c7 = _ctx("dual_investment_picker")
    s7 = DualInvestmentPickerStrategy({"min_discount_pct": "3", "min_apy_pct": "15"})
    s7.bind_context(c7)
    await s7.on_start()
    c7.set_auxiliary_data(
        "dual_investment_products",
        [
            {"id": "p1", "apy_pct": "22", "term_days": 5, "target_price": "86000"},
            {"id": "p2", "apy_pct": "10", "term_days": 5, "target_price": "86000"},
        ],
    )
    await s7.on_bar(_bar("BTC/USDT", Decimal("90000")))
    assert len(s7.save_state()["last_picks"]) == 1
    assert s7.save_state()["last_picks"][0]["id"] == "p1"

    # 8. value_averaging（低于目标买入，高于目标小幅减仓）
    c8 = _ctx("value_averaging")
    s8 = ValueAveragingStrategy({"target_growth_per_period_usdt": "500", "interval_bars": 1})
    s8.bind_context(c8)
    await s8.on_start()
    await s8.on_bar(_bar("BTC/USDT", Decimal("50000")))
    va_buy = c8.drain_submitted_intents()
    assert len(va_buy) == 1 and va_buy[0].side == OrderSide.BUY
    c8._positions["BTC/USDT"] = Decimal("0.1")  # 市值 5000 > target 1000
    await s8.on_bar(_bar("BTC/USDT", Decimal("50000")))
    va_sell = c8.drain_submitted_intents()
    assert len(va_sell) == 1 and va_sell[0].side == OrderSide.SELL


async def test_e3_balanced_strategies_behavior() -> None:
    # 9. multi_asset_trend
    c9 = _ctx("multi_asset_trend", market_type=MarketType.LINEAR_PERP)
    s9 = MultiAssetTrendStrategy()
    s9.bind_context(c9)
    c9._latest_indicators["BTC/USDT:USDT"] = {
        "ema_12": Decimal("91000"),
        "ema_26": Decimal("89000"),
        "atr_14": Decimal("1800"),
    }
    await s9.on_bar(_bar("BTC/USDT:USDT", Decimal("91500")))
    i9 = c9.drain_submitted_intents()
    assert len(i9) == 1 and i9[0].side == OrderSide.BUY and i9[0].stop_loss_price is not None

    # 10. cross_sectional_momentum
    c10 = _ctx("cross_sectional_momentum", market_type=MarketType.LINEAR_PERP)
    s10 = CrossSectionalMomentumStrategy({"top_n": 1, "bottom_n": 1, "rebalance_bars": 1})
    s10.bind_context(c10)
    await s10.on_start()
    c10.set_auxiliary_data(
        "cross_sectional_returns",
        [
            {"symbol": "SOL/USDT:USDT", "return_pct": "18.5", "price": "200"},
            {"symbol": "ADA/USDT:USDT", "return_pct": "-9.2", "price": "0.8"},
        ],
    )
    await s10.on_bar(_bar("BTC/USDT:USDT", Decimal("90000")))
    i10 = c10.drain_submitted_intents()
    assert len(i10) == 2
    assert {x.symbol: x.side for x in i10} == {
        "SOL/USDT:USDT": OrderSide.BUY,
        "ADA/USDT:USDT": OrderSide.SELL,
    }

    # 11. vol_target_overlay（高波动时主动减仓）
    c11 = _ctx("vol_target_overlay")
    c11._positions["BTC/USDT"] = Decimal("0.2")
    s11 = VolTargetOverlayStrategy({"target_annual_vol_pct": "20", "deadband_pct": "5"})
    s11.bind_context(c11)
    await s11.on_start()
    c11.set_auxiliary_data("realized_vol_pct", "80")
    await s11.on_bar(_bar("BTC/USDT", Decimal("50000")))
    i11 = c11.drain_submitted_intents()
    assert len(i11) == 1 and i11[0].side == OrderSide.SELL and i11[0].reduce_only is True

    # 12. pairs_trading（协整显著 + 价差 Z-Score 触发多空开仓）
    c12 = _ctx("pairs_trading", market_type=MarketType.LINEAR_PERP)
    s12 = PairsTradingStrategy({"lookback_bars": 10, "entry_z": "1.5", "max_coint_pvalue": "0.05"})
    s12.bind_context(c12)
    await s12.on_start()
    for step in range(9):
        c12.set_auxiliary_data(
            "pair_quote",
            {"hedge_price": "3000", "coint_pvalue": "0.01"},
        )
        px = Decimal("90000") + Decimal(step % 2) * Decimal("100")
        await s12.on_bar(_bar("BTC/USDT:USDT", px))
    c12.set_auxiliary_data("pair_quote", {"hedge_price": "3000", "coint_pvalue": "0.01"})
    await s12.on_bar(_bar("BTC/USDT:USDT", Decimal("96000")))
    i12 = c12.drain_submitted_intents()
    assert len(i12) == 2
    assert i12[0].side == OrderSide.SELL and i12[1].side == OrderSide.BUY

    # 13. funding_mean_reversion
    c13 = _ctx("funding_mean_reversion", market_type=MarketType.LINEAR_PERP)
    s13 = FundingMeanReversionStrategy({"extreme_annual_rate_pct": "50"})
    s13.bind_context(c13)
    await s13.on_funding(
        FundingEvent("okx", "BTC/USDT:USDT", Decimal("0.001"), Decimal("90000"), 0)
    )
    i13 = c13.drain_submitted_intents()
    assert len(i13) == 1 and i13[0].side == OrderSide.SELL and i13[0].stop_loss_price is not None

    # 14. session_seasonality（UTC 时段开平仓，周末跳过）
    c14 = _ctx("session_seasonality")
    s14 = SessionSeasonalityStrategy({"entry_hour_utc": 13, "exit_hour_utc": 20})
    s14.bind_context(c14)
    await s14.on_bar(
        _bar("BTC/USDT", Decimal("90000"), datetime(2026, 12, 12, 13, 0, tzinfo=UTC))
    )  # Sat
    assert c14.drain_submitted_intents() == []
    await s14.on_bar(
        _bar("BTC/USDT", Decimal("90000"), datetime(2026, 12, 10, 13, 0, tzinfo=UTC))
    )  # Thu
    assert len(c14.drain_submitted_intents()) == 1
    c14._positions["BTC/USDT"] = Decimal("0.005")
    await s14.on_bar(_bar("BTC/USDT", Decimal("91000"), datetime(2026, 12, 10, 20, 0, tzinfo=UTC)))
    i14_exit = c14.drain_submitted_intents()
    assert len(i14_exit) == 1 and i14_exit[0].reduce_only is True

    # 15. option_iron_condor（四腿同时下单）
    c15 = _ctx("option_iron_condor", market_type=MarketType.OPTION)
    s15 = OptionIronCondorStrategy()
    s15.bind_context(c15)
    c15.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-C-100000",
                "right": "call",
                "dte_days": 14,
                "delta": "0.20",
                "strike": "100000",
                "mark_price": "0.01",
            },
            {
                "symbol": "BTC-C-110000",
                "right": "call",
                "dte_days": 14,
                "delta": "0.07",
                "strike": "110000",
                "mark_price": "0.003",
            },
            {
                "symbol": "BTC-P-80000",
                "right": "put",
                "dte_days": 14,
                "delta": "-0.20",
                "strike": "80000",
                "mark_price": "0.01",
            },
            {
                "symbol": "BTC-P-70000",
                "right": "put",
                "dte_days": 14,
                "delta": "-0.07",
                "strike": "70000",
                "mark_price": "0.003",
            },
        ],
    )
    await s15.on_bar(_bar("BTC/USDT", Decimal("90000")))
    i15 = c15.drain_submitted_intents()
    assert len(i15) == 4
    assert {x.metadata["condor_leg"] for x in i15} == {
        "short_call",
        "long_call_wing",
        "short_put",
        "long_put_wing",
    }

    # 16. option_volatility_arb（正 VRP 卖出跨式）
    c16 = _ctx("option_volatility_arb", market_type=MarketType.OPTION)
    s16 = OptionVolatilityArbStrategy({"sell_vol_vrp_threshold_pct": "8"})
    s16.bind_context(c16)
    c16.set_auxiliary_data("option_vol_metrics", {"iv_pct": "65", "rv_pct": "48"})
    c16.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-C-90000",
                "right": "call",
                "dte_days": 10,
                "delta": "0.50",
                "mark_price": "0.03",
            },
            {
                "symbol": "BTC-P-90000",
                "right": "put",
                "dte_days": 10,
                "delta": "-0.50",
                "mark_price": "0.03",
            },
        ],
    )
    await s16.on_bar(_bar("BTC/USDT", Decimal("90000")))
    i16 = c16.drain_submitted_intents()
    assert len(i16) == 2
    assert all(x.side == OrderSide.SELL and x.metadata["regime"] == "short_vrp" for x in i16)

    # 17. weekend_low_vol_grid（周六交易，周日晚间自动清仓收网）
    c17 = _ctx("weekend_low_vol_grid")
    s17 = WeekendLowVolGridStrategy()
    s17.bind_context(c17)
    await s17.on_start()
    await s17.on_bar(
        _bar("BTC/USDT", Decimal("90000"), datetime(2026, 12, 12, 10, 0, tzinfo=UTC))
    )  # Sat
    await s17.on_bar(_bar("BTC/USDT", Decimal("88000"), datetime(2026, 12, 12, 12, 0, tzinfo=UTC)))
    w_buys = c17.drain_submitted_intents()
    assert len(w_buys) == 1 and w_buys[0].side == OrderSide.BUY
    c17._positions["BTC/USDT"] = Decimal("0.002")
    await s17.on_bar(
        _bar("BTC/USDT", Decimal("89000"), datetime(2026, 12, 13, 22, 0, tzinfo=UTC))
    )  # Sun 22:00
    w_close = c17.drain_submitted_intents()
    assert len(w_close) == 1 and w_close[0].reduce_only is True
