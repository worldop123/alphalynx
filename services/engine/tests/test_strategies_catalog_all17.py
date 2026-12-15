"""services/engine/tests/test_strategies_catalog_all17.py — 全套 17 个策略与模式联动单元测试。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from alphalynx_engine.backtest import BacktestConfig, BacktestEngine
from alphalynx_engine.core.events import (
    AISignalEvent,
    BarEvent,
    FundingEvent,
    OrderBookEvent,
)
from alphalynx_engine.core.registry import StrategyRegistry
from alphalynx_engine.core.strategy import CoreStrategyContext
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.strategies import (
    AiRegimeSwitcherStrategy,
    BasisArbitrageStrategy,
    CashSecuredPutStrategy,
    CoveredCallStrategy,
    CrossExchangeArbitrageStrategy,
    FundingArbitrageStrategy,
    FuturesGridParams,
    FuturesGridStrategy,
    MarketMakingStrategy,
    MartingaleCappedStrategy,
    MeanReversionStrategy,
    MomentumBreakoutStrategy,
    MultiAssetRebalanceStrategy,
    ShortStrangleHedgedStrategy,
    SmartDcaStrategy,
    SpotGridStrategy,
    TradingViewSignalStrategy,
    TrendFollowingStrategy,
    generate_tv_webhook_credentials,
    sign_tv_webhook_payload,
    verify_tv_webhook_signature,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    TradingMode,
)
from alphalynx_shared.types import ZERO
from pydantic import ValidationError as PydanticValidationError

EXPECTED_ALL_17_KEYS = (
    # 第一批 MVP
    "spot_grid",
    "futures_grid",
    "smart_dca",
    "trend_following",
    "funding_arbitrage",
    # 第二批标准与进阶
    "mean_reversion",
    "momentum_breakout",
    "martingale_capped",
    "rebalance",
    "tv_signal",
    # 第三批期权、套利、做市、AI
    "covered_call",
    "cash_secured_put",
    "short_strangle_hedged",
    "basis_arbitrage",
    "cross_exchange_arbitrage",
    "market_making",
    "ai_regime_switcher",
)


def _make_ctx(
    *,
    strategy_key: str,
    exchange: ExchangeId = ExchangeId.OKX,
    market_type: MarketType = MarketType.SPOT,
    symbols: list[str] | None = None,
    capital: Decimal = Decimal("10000"),
) -> tuple[CoreStrategyContext, list[dict[str, Any]]]:
    submitted: list[dict[str, Any]] = []

    async def _submit(intent: Any) -> str:
        submitted.append(
            {
                "symbol": intent.symbol,
                "side": intent.side,
                "order_type": intent.order_type,
                "quantity": intent.quantity,
                "price": intent.price,
                "reduce_only": intent.reduce_only,
                "exchange_override": intent.exchange,
                "market_type_override": intent.market_type,
                "metadata": getattr(intent, "metadata", {}),
                "stop_loss_price": intent.stop_loss_price,
            }
        )
        return f"oid-{len(submitted)}"

    async def _cancel_all(symbol: str | None = None) -> int:
        _ = symbol
        return 0

    ctx = CoreStrategyContext(
        tenant_id="tenant-1",
        user_id="user-1",
        bot_id="bot-1",
        credential_id="cred-1",
        exchange=exchange,
        environment=AccountEnvironment.SHADOW,
        market_type=market_type,
        symbols=symbols or ["BTC/USDT"],
        strategy_key=strategy_key,
        allocated_capital=capital,
        submit_order_fn=_submit,
        cancel_all_fn=_cancel_all,
    )
    return ctx, submitted


def _bar(
    symbol: str,
    close: str,
    *,
    open_: str | None = None,
    high: str | None = None,
    low: str | None = None,
    volume: str = "100",
    ts_ms: int = 1_700_000_000_000,
) -> BarEvent:
    c = Decimal(close)
    return BarEvent(
        exchange="okx",
        symbol=symbol,
        timeframe="1h",
        open_time_ms=ts_ms,
        open=Decimal(open_) if open_ is not None else c,
        high=Decimal(high) if high is not None else c,
        low=Decimal(low) if low is not None else c,
        close=c,
        volume=Decimal(volume),
    )


def test_registry_discovers_all_17_strategies_with_guides_modes_and_2y_backtest_configs() -> None:
    reg = StrategyRegistry()
    reg.auto_discover("alphalynx_engine.strategies")
    items = {item["key"]: item for item in reg.list_strategies()}

    for key in EXPECTED_ALL_17_KEYS:
        assert key in items, f"缺少策略注册: {key}"
        meta = items[key]
        assert meta["params_schema"]["properties"], f"{key} 缺少参数 Schema"
        guide = meta["guide_zh"]
        assert guide["principle"] and guide["applicable_market"]
        assert guide["risk"] and guide["capital_advice"]
        assert meta["allowed_trading_modes"], f"{key} 未声明允许的交易模式"
        bt = meta["default_backtest_config"]
        assert bt["lookback_days"] == 730
        assert any("BTC" in s or "ETH" in s for s in bt["symbols"])

    # 验证专业版标记与交易模式联动过滤
    assert items["market_making"]["is_pro"] is True
    assert items["spot_grid"]["is_pro"] is False
    conservative_keys = set(reg.list_for_trading_mode(TradingMode.CONSERVATIVE))
    assert "spot_grid" in conservative_keys
    assert "martingale_capped" not in conservative_keys
    assert "market_making" not in conservative_keys


async def test_1_spot_grid_arithmetic_geometric_shift_up_and_infinite() -> None:
    # 1a. 等差 + shift_up
    ctx, orders = _make_ctx(strategy_key="spot_grid")
    s_shift = SpotGridStrategy(
        {
            "grid_mode": "arithmetic",
            "lower_price": "90",
            "upper_price": "110",
            "grid_count": 4,
            "order_qty": "0.1",
            "out_of_range_policy": "shift_up",
        }
    )
    s_shift.bind_context(ctx)
    await s_shift.on_bar(_bar("BTC/USDT", "100"))
    await s_shift.on_bar(_bar("BTC/USDT", "95"))
    assert any(o["side"] == OrderSide.BUY for o in orders)
    old_upper = s_shift._active_upper
    await s_shift.on_bar(_bar("BTC/USDT", "125"))
    assert s_shift._active_upper > old_upper

    # 1b. 等比 + infinite 无限网格
    ctx2, orders2 = _make_ctx(strategy_key="spot_grid")
    s_inf = SpotGridStrategy(
        {
            "grid_mode": "geometric",
            "lower_price": "100",
            "upper_price": "121",
            "grid_count": 2,
            "order_qty": "0.1",
            "out_of_range_policy": "infinite",
            "infinite_step_pct": "2",
        }
    )
    s_inf.bind_context(ctx2)
    await s_inf.on_bar(_bar("BTC/USDT", "100"))
    await s_inf.on_bar(_bar("BTC/USDT", "97"))
    await s_inf.on_bar(_bar("BTC/USDT", "105"))
    assert any(o["side"] == OrderSide.BUY for o in orders2)


async def test_2_futures_grid_mandatory_sl_and_three_directions() -> None:
    # 区间外止损校验失败应拒绝实例化
    with pytest.raises(PydanticValidationError):
        FuturesGridParams(
            lower_price=Decimal("50000"),
            upper_price=Decimal("60000"),
            stop_loss_lower=Decimal("51000"),  # 非法：必须严格低于 lower_price
            stop_loss_upper=Decimal("65000"),
        )

    for direction in ("long", "short", "neutral"):
        ctx, orders = _make_ctx(strategy_key="futures_grid", market_type=MarketType.LINEAR_PERP)
        strat = FuturesGridStrategy(
            {
                "direction": direction,
                "lower_price": "100",
                "upper_price": "120",
                "grid_count": 4,
                "order_qty": "0.2",
                "stop_loss_lower": "95",
                "stop_loss_upper": "125",
            }
        )
        strat.bind_context(ctx)
        await strat.on_bar(_bar("BTC/USDT:USDT", "110"))
        await strat.on_bar(_bar("BTC/USDT:USDT", "116" if direction == "short" else "104"))
        if direction == "short":
            assert any(o["side"] == OrderSide.SELL for o in orders)
        else:
            assert any(o["side"] == OrderSide.BUY for o in orders)

        # 触发区间外强制止损
        ctx.sync_account_state(
            equity_usdt=Decimal("10000"),
            balances={"USDT": Decimal("10000")},
            positions={
                "BTC/USDT:USDT": Decimal("0.2") if direction != "short" else Decimal("-0.2")
            },
        )
        await strat.on_bar(_bar("BTC/USDT:USDT", "130" if direction == "short" else "90"))
        assert any(o["reduce_only"] for o in orders)


async def test_3_smart_dca_dip_rsi_scale_and_tp_cycle() -> None:
    ctx, orders = _make_ctx(strategy_key="smart_dca")
    strat = SmartDcaStrategy(
        {
            "base_amount_usdt": "100",
            "interval_bars": 2,
            "dip_threshold_pct": "5",
            "dip_multiplier": "2",
            "rsi_threshold": "35",
            "rsi_multiplier": "1.5",
            "take_profit_pct": "10",
            "cycle_after_tp": True,
        }
    )
    strat.bind_context(ctx)
    await strat.on_bar(_bar("BTC/USDT", "100"))
    await strat.on_bar(_bar("BTC/USDT", "100"))
    await strat.on_bar(_bar("BTC/USDT", "95"))
    await strat.on_bar(_bar("BTC/USDT", "90"))
    assert len(orders) >= 2
    assert orders[1]["quantity"] > orders[0]["quantity"]  # 下跌加倍加仓

    # 模拟持仓盈利触发止盈清仓并重置下一轮
    ctx.sync_account_state(
        equity_usdt=Decimal("10500"),
        balances={"USDT": Decimal("9000")},
        positions={"BTC/USDT": Decimal("2")},
        avg_entry_prices={"BTC/USDT": Decimal("95")},
    )
    await strat.on_bar(_bar("BTC/USDT", "110"))
    assert any(o["side"] == OrderSide.SELL and o["reduce_only"] for o in orders)


async def test_4_trend_following_three_entry_modes_atr_sl_trailing() -> None:
    for mode in ("ema_cross", "supertrend", "donchian"):
        ctx, orders = _make_ctx(strategy_key="trend_following", market_type=MarketType.LINEAR_PERP)
        strat = TrendFollowingStrategy(
            {"entry_mode": mode, "fast_ema": 3, "slow_ema": 5, "trailing_stop_pct": "3"}
        )
        strat.bind_context(ctx)
        # 先持续下行 20 根让 Supertrend/Donchian/EMA 处于空头稳定状态，再强势反转上涨触发突破/金叉
        prices = [180 - i * 4 for i in range(20)] + [100 + j * 8 for j in range(25)]
        for i, raw_p in enumerate(prices):
            px = Decimal(str(raw_p))
            b = BarEvent(
                exchange="okx",
                symbol="BTC/USDT:USDT",
                timeframe="1h",
                open_time_ms=1_700_000_000_000 + i * 3_600_000,
                open=px - Decimal("1"),
                high=px + Decimal("2"),
                low=px - Decimal("2"),
                close=px,
                volume=Decimal("500"),
            )
            ctx.ingest_bar(b)
            await strat.on_bar(b)
        assert any(o["side"] == OrderSide.BUY and o["stop_loss_price"] is not None for o in orders)


async def test_5_funding_arbitrage_scan_delta_neutral_and_negative_exit() -> None:
    ctx, orders = _make_ctx(
        strategy_key="funding_arbitrage",
        symbols=["BTC/USDT", "ETH/USDT"],
    )
    strat = FundingArbitrageStrategy(
        {
            "candidate_symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "min_funding_rate": "0.0002",
            "exit_funding_rate": "0.0",
            "leg_notional_usdt": "1000",
        }
    )
    strat.bind_context(ctx)

    # 先推送行情以提供参考价
    for sym, px in (
        ("BTC/USDT", "50000"),
        ("BTC/USDT:USDT", "50010"),
        ("ETH/USDT", "3000"),
        ("ETH/USDT:USDT", "3001"),
    ):
        ctx.ingest_bar(_bar(sym, px))

    # 扫描：ETH 费率更高，先入场 ETH 现货多 + 永续空
    await strat.on_funding(
        FundingEvent(
            exchange="okx",
            symbol="BTC/USDT:USDT",
            funding_rate=Decimal("0.0003"),
            mark_price=Decimal("50010"),
        )
    )
    await strat.on_funding(
        FundingEvent(
            exchange="okx",
            symbol="ETH/USDT:USDT",
            funding_rate=Decimal("0.0008"),
            mark_price=Decimal("3001"),
        )
    )
    await strat.on_bar(_bar("ETH/USDT", "3000"))

    spot_buys = [
        o
        for o in orders
        if o["market_type_override"] == MarketType.SPOT and o["side"] == OrderSide.BUY
    ]
    perp_sells = [
        o
        for o in orders
        if o["market_type_override"] == MarketType.LINEAR_PERP and o["side"] == OrderSide.SELL
    ]
    assert spot_buys and perp_sells
    assert spot_buys[0]["quantity"] == perp_sells[0]["quantity"]  # Delta 中性

    # 资金费率转负时自动双腿平仓
    ctx.sync_account_state(
        equity_usdt=Decimal("10000"),
        balances={"USDT": Decimal("8000")},
        positions={
            spot_buys[0]["symbol"]: spot_buys[0]["quantity"],
            perp_sells[0]["symbol"]: -perp_sells[0]["quantity"],
        },
    )
    await strat.on_funding(
        FundingEvent(
            exchange="okx",
            symbol=perp_sells[0]["symbol"],
            funding_rate=Decimal("-0.0002"),
            mark_price=Decimal("3000"),
        )
    )
    await strat.on_bar(_bar("ETH/USDT", "3000"))
    assert any(o["reduce_only"] for o in orders)


async def test_6_mean_reversion_bb_rsi_and_adx_filter() -> None:
    ctx, orders = _make_ctx(strategy_key="mean_reversion")
    strat = MeanReversionStrategy({"max_adx_trend": "25", "rsi_oversold": "35"})
    strat.bind_context(ctx)

    # 先构建布林带历史，然后制造一根大幅急跌触发下轨 + RSI 超卖（且通过指标注入控制 ADX）
    for i in range(25):
        px = "100" if i % 2 == 0 else "101"
        b = _bar("ETH/USDT", px, high="102", low="99", ts_ms=1_700_000_000_000 + i * 3_600_000)
        ctx.ingest_bar(b)
    dip = _bar("ETH/USDT", "91", high="95", low="90", ts_ms=1_700_000_000_000 + 26 * 3_600_000)
    ctx.ingest_bar(dip)
    # 若 ADX>25 时不应当开仓
    ctx._latest_indicators["ETH/USDT"]["adx"] = Decimal("38")
    await strat.on_bar(dip)
    assert len(orders) == 0

    # ADX<=25 且跌破布林下轨 + RSI 超卖 -> 买入
    ctx._latest_indicators["ETH/USDT"]["adx"] = Decimal("18")
    ctx._latest_indicators["ETH/USDT"]["rsi"] = Decimal("22")
    await strat.on_bar(dip)
    assert len(orders) == 1 and orders[0]["side"] == OrderSide.BUY


async def test_7_momentum_breakout_volume_confirmation() -> None:
    ctx, orders = _make_ctx(strategy_key="momentum_breakout")
    strat = MomentumBreakoutStrategy({"lookback_bars": 5, "volume_multiplier": "1.5"})
    strat.bind_context(ctx)
    for i in range(6):
        b = _bar(
            "BTC/USDT",
            "100",
            high="102",
            low="99",
            volume="100",
            ts_ms=1_700_000_000_000 + i * 3_600_000,
        )
        ctx.ingest_bar(b)
        await strat.on_bar(b)

    # 低成交量假突破：跳过
    await strat.on_bar(
        _bar(
            "BTC/USDT",
            "105",
            high="106",
            low="100",
            volume="110",
            ts_ms=1_700_000_000_000 + 7 * 3_600_000,
        )
    )
    assert len(orders) == 0

    # 放量突破：成交
    b_surge = _bar(
        "BTC/USDT",
        "107",
        high="108",
        low="103",
        volume="400",
        ts_ms=1_700_000_000_000 + 8 * 3_600_000,
    )
    ctx.ingest_bar(b_surge)
    await strat.on_bar(b_surge)
    assert len(orders) == 1 and orders[0]["side"] == OrderSide.BUY


async def test_8_martingale_capped_enforces_max_layers_and_stop_loss() -> None:
    ctx, orders = _make_ctx(strategy_key="martingale_capped")
    strat = MartingaleCappedStrategy(
        {
            "base_order_usdt": "100",
            "multiplier": "2",
            "step_drop_pct": "5",
            "max_layers": 2,
            "max_total_allocation_usdt": "300",
            "take_profit_pct": "3",
            "stop_loss_after_max_layer_pct": "6",
        }
    )
    strat.bind_context(ctx)

    # 第1层 @ 100
    await strat.on_bar(_bar("BTC/USDT", "100"))
    ctx.sync_account_state(
        equity_usdt=Decimal("10000"),
        balances={"USDT": Decimal("9900")},
        positions={"BTC/USDT": Decimal("1")},
        avg_entry_prices={"BTC/USDT": Decimal("100")},
    )
    # 第2层 @ 94 (下跌 >=5%)
    await strat.on_bar(_bar("BTC/USDT", "94"))
    # 即使继续下跌，因为 max_layers=2，不得再加第3层
    ctx.sync_account_state(
        equity_usdt=Decimal("9800"),
        balances={"USDT": Decimal("9500")},
        positions={"BTC/USDT": Decimal("3")},
        avg_entry_prices={"BTC/USDT": Decimal("96")},
    )
    await strat.on_bar(_bar("BTC/USDT", "92"))
    buy_orders = [o for o in orders if o["side"] == OrderSide.BUY]
    assert len(buy_orders) == 2

    # 跌破强制止损线 -> 全仓清仓止损
    await strat.on_bar(_bar("BTC/USDT", "85"))
    assert any(o["side"] == OrderSide.SELL and o["reduce_only"] for o in orders)


async def test_9_rebalance_periodic_and_drift_threshold() -> None:
    ctx, orders = _make_ctx(
        strategy_key="rebalance",
        symbols=["BTC/USDT", "ETH/USDT"],
        capital=Decimal("1000"),
    )
    ctx.sync_account_state(
        equity_usdt=Decimal("1000"),
        balances={"USDT": Decimal("1000")},
        positions={
            "BTC/USDT": Decimal("0.015"),
            "ETH/USDT": Decimal("0"),
        },  # 严重偏离目标权重 50/50
    )
    strat = MultiAssetRebalanceStrategy(
        {
            "target_weights": {"BTC/USDT": Decimal("50"), "ETH/USDT": Decimal("50")},
            "rebalance_mode": "threshold",
            "drift_threshold_pct": "5",
            "min_rebalance_usdt": "20",
        }
    )
    strat.bind_context(ctx)
    await strat.on_bar(_bar("BTC/USDT", "50000"))  # BTC 价值 750 vs 500
    await strat.on_bar(_bar("ETH/USDT", "2500"))  # ETH 价值 0 vs 500
    assert any(o["symbol"] == "BTC/USDT" and o["side"] == OrderSide.SELL for o in orders)
    assert any(o["symbol"] == "ETH/USDT" and o["side"] == OrderSide.BUY for o in orders)


async def test_10_tv_signal_webhook_signing_and_execution() -> None:
    creds = generate_tv_webhook_credentials("bot-tv-1")
    assert "/api/v1/webhooks/tv/bot-tv-1/" in creds["webhook_url"]
    payload = b'{"action":"buy","symbol":"BTC/USDT"}'
    sig = sign_tv_webhook_payload(payload, creds["webhook_secret"])
    assert verify_tv_webhook_signature(payload, sig, creds["webhook_secret"]) is True
    assert verify_tv_webhook_signature(payload, "forged-sig", creds["webhook_secret"]) is False

    ctx, orders = _make_ctx(strategy_key="tv_signal")
    strat = TradingViewSignalStrategy({"webhook_id": creds["webhook_id"]})
    strat.bind_context(ctx)
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    await strat.on_ai_signal(
        AISignalEvent(
            signal_id="sig-tv-1",
            symbol="BTC/USDT",
            stance="bullish",
            confidence=Decimal("0.9"),
            suggested_action="buy",
            reason="TV alert",
            metadata={"source": "tradingview"},
        )
    )
    assert len(orders) == 1 and orders[0]["side"] == OrderSide.BUY


async def test_11_covered_call_buys_spot_sells_call_and_rolls() -> None:
    ctx, orders = _make_ctx(strategy_key="covered_call")
    strat = CoveredCallStrategy(
        {
            "target_delta": "0.25",
            "min_dte_days": 5,
            "max_dte_days": 30,
            "roll_days_before_expiry": 2,
        }
    )
    strat.bind_context(ctx)

    # 第一步：无现货底仓 -> 自动买入现货
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert orders[-1]["market_type_override"] == MarketType.SPOT
    assert orders[-1]["side"] == OrderSide.BUY

    # 第二步：持有足额现货后，按目标 Delta 选期权卖出看涨
    ctx.sync_account_state(
        equity_usdt=Decimal("10000"),
        balances={"USDT": Decimal("4000")},
        positions={"BTC/USDT": Decimal("0.1")},
    )
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-30D-65000-C",
                "option_type": "call",
                "delta": "0.26",
                "dte_days": 14,
                "strike": "65000",
                "bid": "450",
                "ask": "470",
            },
            {
                "symbol": "BTC-30D-70000-C",
                "option_type": "call",
                "delta": "0.10",
                "dte_days": 14,
                "strike": "70000",
                "bid": "150",
                "ask": "170",
            },
        ],
    )
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert orders[-1]["symbol"] == "BTC-30D-65000-C"
    assert orders[-1]["side"] == OrderSide.SELL

    # 第三步：临近到期（dte_days=1 <= roll_days_before_expiry=2）自动展期平旧开新
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-30D-65000-C",
                "option_type": "call",
                "delta": "0.15",
                "dte_days": 1,
                "strike": "65000",
                "bid": "40",
                "ask": "50",
            },
            {
                "symbol": "BTC-NEXT-68000-C",
                "option_type": "call",
                "delta": "0.24",
                "dte_days": 21,
                "strike": "68000",
                "bid": "510",
                "ask": "530",
            },
        ],
    )
    await strat.on_bar(_bar("BTC/USDT", "61000"))
    assert orders[-2]["symbol"] == "BTC-30D-65000-C" and orders[-2]["reduce_only"] is True
    assert orders[-1]["symbol"] == "BTC-NEXT-68000-C" and orders[-1]["side"] == OrderSide.SELL


async def test_12_cash_secured_put_enforces_full_cash_reserve_and_tp() -> None:
    ctx, orders = _make_ctx(
        strategy_key="cash_secured_put", market_type=MarketType.OPTION, capital=Decimal("1000")
    )
    strat = CashSecuredPutStrategy(
        {"contract_qty": "0.1", "take_profit_pct": "50", "cash_reserve_buffer_pct": "5"}
    )
    strat.bind_context(ctx)

    # 行权名义担保需求 55000 * 0.1 * 1.05 = 5775 > 1000 USDT -> 拒绝开仓
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-14D-55000-P",
                "option_type": "put",
                "delta": "-0.24",
                "dte_days": 14,
                "strike": "55000",
                "bid": "400",
                "ask": "420",
            }
        ],
    )
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert len(orders) == 0

    # 补充担保现金至 6000 USDT -> 允许卖出看跌
    ctx.sync_account_state(
        equity_usdt=Decimal("6000"), balances={"USDT": Decimal("6000")}, positions={}
    )
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert len(orders) == 1 and orders[0]["side"] == OrderSide.SELL

    # 权利金衰减 >= 50% (400 -> 150) -> 止盈买回平仓
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-14D-55000-P",
                "option_type": "put",
                "delta": "-0.08",
                "dte_days": 9,
                "strike": "55000",
                "bid": "140",
                "ask": "150",
            }
        ],
    )
    await strat.on_bar(_bar("BTC/USDT", "62000"))
    assert orders[-1]["side"] == OrderSide.BUY and orders[-1]["reduce_only"] is True


async def test_13_short_strangle_hedged_delta_hedge_and_max_loss_exit() -> None:
    ctx, orders = _make_ctx(
        strategy_key="short_strangle_hedged", market_type=MarketType.OPTION, capital=Decimal("5000")
    )
    strat = ShortStrangleHedgedStrategy(
        {"contract_qty": "0.5", "delta_hedge_threshold": "0.05", "max_loss_pct": "8"}
    )
    strat.bind_context(ctx)
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-21D-68000-C",
                "option_type": "call",
                "delta": "0.20",
                "dte_days": 21,
                "strike": "68000",
                "bid": "400",
                "mark_price": "400",
            },
            {
                "symbol": "BTC-21D-52000-P",
                "option_type": "put",
                "delta": "-0.20",
                "dte_days": 21,
                "strike": "52000",
                "bid": "400",
                "mark_price": "400",
            },
        ],
    )
    await strat.on_bar(_bar("BTC/USDT:USDT", "60000"))
    assert len(orders) == 2

    # 标的大涨导致 Short Call Delta 升至 -0.30，净 Delta=-0.275 -> 触发永续买入对冲
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-21D-68000-C",
                "option_type": "call",
                "delta": "0.60",
                "dte_days": 19,
                "strike": "68000",
                "mark_price": "900",
            },
            {
                "symbol": "BTC-21D-52000-P",
                "option_type": "put",
                "delta": "-0.05",
                "dte_days": 19,
                "strike": "52000",
                "mark_price": "100",
            },
        ],
    )
    await strat.on_bar(_bar("BTC/USDT:USDT", "67000"))
    assert orders[-1]["market_type_override"] == MarketType.LINEAR_PERP
    assert orders[-1]["side"] == OrderSide.BUY

    # 若期权浮亏超过 max_loss_pct (5000 * 8% = 400)，强制平掉双腿
    ctx.set_auxiliary_data(
        "option_chain",
        [
            {
                "symbol": "BTC-21D-68000-C",
                "option_type": "call",
                "delta": "0.80",
                "dte_days": 18,
                "strike": "68000",
                "mark_price": "1900",
            },
            {
                "symbol": "BTC-21D-52000-P",
                "option_type": "put",
                "delta": "-0.02",
                "dte_days": 18,
                "strike": "52000",
                "mark_price": "20",
            },
        ],
    )
    await strat.on_bar(_bar("BTC/USDT:USDT", "70000"))
    assert any(
        o["action"] if "action" in o else o["metadata"].get("action") == "max_loss_exit"
        for o in orders
    )


async def test_14_basis_arbitrage_open_and_convergence_close() -> None:
    ctx, orders = _make_ctx(strategy_key="basis_arbitrage", capital=Decimal("10000"))
    strat = BasisArbitrageStrategy(
        {"open_annualized_basis_pct": "12", "close_annualized_basis_pct": "3"}
    )
    strat.bind_context(ctx)
    ctx.set_auxiliary_data(
        "delivery_quote",
        {
            "spot_symbol": "BTC/USDT",
            "delivery_symbol": "BTC/USDT:260626",
            "spot_price": "60000",
            "delivery_price": "63000",  # 5% 基差 / 90天 = ~20.28% 年化
            "dte_days": "90",
        },
    )
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert len(orders) == 2
    assert (
        orders[0]["market_type_override"] == MarketType.SPOT and orders[0]["side"] == OrderSide.BUY
    )
    assert (
        orders[1]["market_type_override"] == MarketType.DELIVERY
        and orders[1]["side"] == OrderSide.SELL
    )

    # 基差收敛至接近 0 -> 平双腿
    ctx.sync_account_state(
        equity_usdt=Decimal("10000"),
        balances={"USDT": Decimal("6000")},
        positions={"BTC/USDT": orders[0]["quantity"], "BTC/USDT:260626": -orders[1]["quantity"]},
    )
    ctx.set_auxiliary_data(
        "delivery_quote",
        {
            "spot_symbol": "BTC/USDT",
            "delivery_symbol": "BTC/USDT:260626",
            "spot_price": "60000",
            "delivery_price": "60100",
            "dte_days": "60",
        },
    )
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert any(o["reduce_only"] for o in orders[-2:])


async def test_15_cross_exchange_arbitrage_requires_two_exchanges_and_hedges() -> None:
    # 相同交易所应参数校验失败
    with pytest.raises(PydanticValidationError):
        CrossExchangeArbitrageStrategy(
            {"primary_exchange": ExchangeId.OKX, "hedge_exchange": ExchangeId.OKX}
        )

    ctx, orders = _make_ctx(strategy_key="cross_exchange_arbitrage")
    strat = CrossExchangeArbitrageStrategy(
        {
            "primary_exchange": ExchangeId.OKX,
            "hedge_exchange": ExchangeId.BINANCE,
            "min_net_spread_bps": "10",
        }
    )
    strat.bind_context(ctx)

    # 只绑定了 1 家交易所：不允许下单
    ctx.set_auxiliary_data("bound_exchanges", ["okx"])
    ctx.set_auxiliary_data(
        "exchange_quotes",
        {"okx": {"bid": "60000", "ask": "60010"}, "binance": {"bid": "60300", "ask": "60310"}},
    )
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert len(orders) == 0

    # 绑定两家后：OKX 买 + Binance 卖
    ctx.set_auxiliary_data("bound_exchanges", ["okx", "binance"])
    await strat.on_bar(_bar("BTC/USDT", "60000"))
    assert len(orders) == 2
    assert orders[0]["exchange_override"] == ExchangeId.OKX and orders[0]["side"] == OrderSide.BUY
    assert (
        orders[1]["exchange_override"] == ExchangeId.BINANCE and orders[1]["side"] == OrderSide.SELL
    )


async def test_16_market_making_avellaneda_stoikov_is_pro_and_inventory_skew() -> None:
    assert MarketMakingStrategy.metadata.is_pro is True
    ctx, orders = _make_ctx(strategy_key="market_making", market_type=MarketType.LINEAR_PERP)
    strat = MarketMakingStrategy(
        {"quote_size": "0.1", "max_inventory": "0.5", "horizon_hours": "24", "tick_size": "0.1"}
    )
    strat.bind_context(ctx)

    # 零库存中性报价
    r0, bid0, ask0 = strat.compute_quotes(Decimal("60000"), Decimal("0"), Decimal("0.05"))
    # 多头库存下保留价格必须下移
    r_long, bid_long, _ = strat.compute_quotes(Decimal("60000"), Decimal("0.4"), Decimal("0.05"))
    assert r_long < r0 and bid_long < bid0 and bid0 < ask0

    await strat.on_orderbook(
        OrderBookEvent(
            exchange="okx",
            symbol="ETH/USDT:USDT",
            bids=((Decimal("3000"), Decimal("2")),),
            asks=((Decimal("3002"), Decimal("2")),),
        )
    )
    assert len(orders) == 2
    assert all(o["order_type"] == OrderType.POST_ONLY for o in orders)


async def test_17_ai_regime_switcher_all_four_regimes_and_persistence() -> None:
    ctx, _orders = _make_ctx(strategy_key="ai_regime_switcher")
    strat = AiRegimeSwitcherStrategy(
        {"adx_trend_threshold": "28", "high_vol_atr_pct": "3.5", "low_vol_bb_width_pct": "2.0"}
    )
    strat.bind_context(ctx)

    for i in range(25):
        ctx.ingest_bar(
            _bar(
                "BTC/USDT:USDT",
                str(60000 + i * 10),
                high=str(60050 + i * 10),
                low=str(59950 + i * 10),
                ts_ms=1_700_000_000_000 + i * 3_600_000,
            )
        )

    # 1. 高波动模式
    ctx._latest_indicators["BTC/USDT:USDT"]["atr"] = Decimal("3000")  # 5% > 3.5%
    await strat.on_bar(_bar("BTC/USDT:USDT", "60000"))
    assert strat.current_regime == "high_volatility"

    # 2. 趋势模式
    ctx._latest_indicators["BTC/USDT:USDT"]["atr"] = Decimal("300")
    ctx._latest_indicators["BTC/USDT:USDT"]["adx"] = Decimal("35")
    await strat.on_bar(_bar("BTC/USDT:USDT", "61000"))
    assert strat.current_regime == "trending"
    assert strat.active_sub_strategy == "trend_following"

    # 3. AI 委员会高置信度直接切换至 low_volatility -> spot_grid
    await strat.on_ai_signal(
        AISignalEvent(
            signal_id="ai-reg-1",
            symbol="BTC/USDT:USDT",
            stance="neutral",
            confidence=Decimal("0.9"),
            suggested_action="switch_regime",
            reason="波动率压窄进入网格蓄势",
            metadata={"regime": "low_volatility"},
        )
    )
    assert strat.current_regime == "low_volatility"
    assert strat.active_sub_strategy == "spot_grid"

    # 状态持久化与恢复
    snap = strat.save_state()
    restored = AiRegimeSwitcherStrategy()
    restored.load_state(snap)
    assert restored.current_regime == "low_volatility"
    assert restored.active_sub_strategy == "spot_grid"
    assert len(restored.regime_history) >= 2


async def test_default_2y_backtest_configs_execute_cleanly_on_backtest_engine() -> None:
    """用合成 BTC 序列运行多批代表策略，验证 2 年默认回测配置可零修改执行。"""
    t0 = datetime(2025, 1, 1, tzinfo=UTC)
    bars: list[NormalizedKline] = []
    for i in range(90):
        # 波浪上涨再回踩构造多次交叉与网格触发
        wave = Decimal(str(((i % 12) - 6) * 600))
        close = Decimal("60000") + Decimal(i * 150) + wave
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                timeframe="4h",
                open_time_ms=int((t0 + timedelta(hours=i * 4)).timestamp() * 1000),
                open=close - Decimal("200"),
                high=close + Decimal("350"),
                low=close - Decimal("350"),
                close=close,
                volume=Decimal("250"),
                is_closed=True,
            )
        )

    engine = BacktestEngine()
    for strat_cls in (
        SpotGridStrategy,
        TrendFollowingStrategy,
        MeanReversionStrategy,
        AiRegimeSwitcherStrategy,
    ):
        bt_cfg = strat_cls.metadata.default_backtest_config
        assert bt_cfg["lookback_days"] == 730
        strat = strat_cls()
        result = await engine.run(
            BacktestConfig(
                strategy_code=strat_cls.metadata.key,
                strategy_params=bt_cfg["strategy_params"],
                trading_mode=TradingMode(bt_cfg["trading_mode"]),
                exchange=ExchangeId.OKX,
                symbol="BTC/USDT:USDT",
                timeframe="4h",
                market_type=MarketType.LINEAR_PERP,
                initial_capital_usdt=Decimal(bt_cfg["initial_capital_usdt"]),
            ),
            bars,
            strategy_instance=strat,
        )
        assert result.metrics.final_equity_usdt > ZERO
        assert len(result.equity_curve) == len(bars)
