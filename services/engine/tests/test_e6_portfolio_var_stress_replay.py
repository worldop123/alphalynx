"""单元测试：跨账户 VaR/CVaR 相关性联动降仓、5 大黑天鹅与自定义压力测试、1–100x 回放模拟器。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from alphalynx_engine.backtest.replay_lab import (
    MarketReplaySession,
    ReplayChallengeLeaderboard,
)
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.risk.portfolio_var import (
    PortfolioPositionInput,
    PortfolioRiskThresholds,
    PortfolioVarEngine,
)
from alphalynx_engine.risk.stress_test import (
    BlackSwanStressTester,
    StressScenarioSpec,
    list_builtin_stress_scenarios,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    TradingMode,
)
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import ZERO


def _sample_bars(symbol: str = "BTC/USDT", count: int = 30) -> list[NormalizedKline]:
    t0 = datetime(2024, 8, 1, 0, 0, tzinfo=UTC)
    bars: list[NormalizedKline] = []
    px = Decimal("60000")
    for i in range(count):
        px = px + (Decimal("-500") if i < 10 else Decimal("700"))
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.SPOT,
                symbol=symbol,
                timeframe="1h",
                open_time_ms=int((t0 + timedelta(hours=i)).timestamp() * 1000),
                open=px,
                high=px * Decimal("1.006"),
                low=px * Decimal("0.994"),
                close=px,
                volume=Decimal("200"),
                is_closed=True,
            )
        )
    return bars


def test_e6_portfolio_var_correlation_concentration_and_deleverage() -> None:
    eng = PortfolioVarEngine()
    positions = [
        PortfolioPositionInput(
            account_id="acc-okx",
            vault_id="v1",
            strategy_key="trend_following",
            exchange="okx",
            symbol="BTC/USDT:USDT",
            signed_quantity=Decimal("1.2"),
            mark_price=Decimal("80000"),
            leverage=Decimal("5"),
        ),
        PortfolioPositionInput(
            account_id="acc-bn",
            vault_id="v2",
            strategy_key="momentum_breakout",
            exchange="binance",
            symbol="ETH/USDT:USDT",
            signed_quantity=Decimal("10"),
            mark_price=Decimal("3000"),
            leverage=Decimal("5"),
        ),
    ]
    # 两币强正相关且单日尾部出现显著亏损 -> 触发集中度 + 相关性 + 杠杆 + VaR 联动降仓
    btc_rets = [
        Decimal("0.01"),
        Decimal("-0.08"),
        Decimal("0.02"),
        Decimal("-0.04"),
        Decimal("-0.12"),
    ]
    eth_rets = [
        Decimal("0.012"),
        Decimal("-0.09"),
        Decimal("0.025"),
        Decimal("-0.05"),
        Decimal("-0.14"),
    ]
    rep = eng.evaluate(
        total_equity_usdt=Decimal("20000"),
        positions=positions,
        historical_returns_by_symbol={"BTC/USDT:USDT": btc_rets, "ETH/USDT:USDT": eth_rets},
        thresholds=PortfolioRiskThresholds(
            max_var_99_pct_of_equity=Decimal("15"),
            max_symbol_concentration_pct=Decimal("45"),
            max_avg_correlation=Decimal("0.80"),
            max_portfolio_leverage=Decimal("5"),
        ),
    )
    assert rep.gross_exposure_usdt == Decimal("126000.00")
    assert rep.portfolio_leverage == Decimal("6.3000")
    assert rep.max_symbol_concentration_pct > Decimal("70")
    assert rep.correlation_matrix["BTC/USDT:USDT"]["ETH/USDT:USDT"] > Decimal("0.90")
    assert rep.var_99_usdt >= rep.var_95_usdt > ZERO
    assert rep.cvar_99_usdt >= rep.var_99_usdt
    assert rep.deleverage_triggered is True
    assert rep.recommended_scale_factor < Decimal("1")
    assert len(rep.alerts) >= 3


def test_e6_black_swan_and_custom_stress_testing() -> None:
    scenarios = list_builtin_stress_scenarios()
    assert len(scenarios) == 5
    codes = {s.code for s in scenarios}
    assert {
        "black_swan_2020_0312",
        "black_swan_2021_0519",
        "black_swan_2022_05_luna",
        "black_swan_2022_11_ftx",
        "black_swan_2024_08_yen",
    } == codes

    tester = BlackSwanStressTester()
    positions = [
        PortfolioPositionInput(
            account_id="acc1",
            strategy_key="futures_grid",
            exchange="okx",
            symbol="BTC/USDT:USDT",
            signed_quantity=Decimal("1"),
            mark_price=Decimal("80000"),
            leverage=Decimal("5"),
            liquidation_price=Decimal("64000"),
        ),
        PortfolioPositionInput(
            account_id="acc2",
            strategy_key="spot_grid",
            exchange="binance",
            symbol="LUNA/USDT",
            signed_quantity=Decimal("100"),
            mark_price=Decimal("50"),
            leverage=Decimal("1"),
        ),
    ]
    all_reports = tester.run_all_builtin(total_equity_usdt=Decimal("30000"), positions=positions)
    assert len(all_reports) == 5
    luna_rep = [r for r in all_reports if r.scenario_code == "black_swan_2022_05_luna"][0]
    assert luna_rep.liquidated_positions_count == 1
    assert any(b.delisted_wipeout for b in luna_rep.breakdowns)

    # 自定义冲击："BTC 瞬跌 35%、资金费率 -0.3%"
    custom = tester.run_scenario(
        total_equity_usdt=Decimal("30000"),
        positions=positions,
        scenario=StressScenarioSpec(
            code="custom_btc_35",
            title="BTC 瞬跌 35% + 极负费率",
            btc_shock_pct=Decimal("-35"),
            eth_shock_pct=Decimal("-42"),
            funding_rate_shock=Decimal("-0.0030"),
        ),
    )
    assert custom.estimated_total_pnl_usdt < ZERO
    assert custom.survived is False
    assert custom.liquidated_positions_count == 1


async def test_e6_market_replay_lab_speed_manual_strategy_and_hub_challenge() -> None:
    bars = _sample_bars("BTC/USDT", count=25)
    # 校验 1–100 倍速拦截越界
    with pytest.raises(ValidationError):
        MarketReplaySession(bars=bars, speed_multiplier=101)
    with pytest.raises(ValidationError):
        MarketReplaySession(bars=bars, speed_multiplier=0)

    # 1. 手动练盘 10x 倍速回放 + Lynx Shield 风控拦截与正常撮合 + 排行榜评分
    manual_sess = MarketReplaySession(
        bars=bars,
        initial_capital_usdt=Decimal("10000"),
        speed_multiplier=10,
        trading_mode=TradingMode.BALANCED,
    )
    await manual_sess.step(bars_count=5)
    fill_buy = manual_sess.submit_manual_order(side=OrderSide.BUY, quantity=Decimal("0.002"))
    assert fill_buy.source == "manual"
    # 超过稳健/均衡单笔名义限制的巨额手动单必须被 Lynx Shield 拦截
    with pytest.raises(ValidationError, match="Lynx Shield"):
        manual_sess.submit_manual_order(side=OrderSide.BUY, quantity=Decimal("5"))

    await manual_sess.step(bars_count=20)
    manual_sess.submit_manual_order(side=OrderSide.SELL, quantity=Decimal("0.002"))
    card_manual = manual_sess.get_scorecard()
    assert card_manual.bars_replayed == 25
    assert card_manual.trade_count == 2
    assert card_manual.mode == "manual"

    # 2. 挂策略机器人 50x 倍速回放
    bot_sess = MarketReplaySession(
        bars=bars,
        initial_capital_usdt=Decimal("10000"),
        speed_multiplier=50,
        trading_mode=TradingMode.STEADY,
        strategy_key="value_averaging",
        strategy_params={
            "interval_bars": 2,
            "target_growth_per_period_usdt": "120",
            "stop_loss_pct": "20",
        },
    )
    res_bot = await bot_sess.step()
    assert res_bot["finished"] is True
    card_bot = bot_sess.get_scorecard()
    assert card_bot.mode == "strategy"
    assert card_bot.trade_count >= 1

    # 3. 接入 Lynx Hub 回放挑战赛排行榜
    board = ReplayChallengeLeaderboard("challenge_2024_yen_crash")
    board.submit(user_id="u1", display_name="选手甲", scorecard=card_manual)
    board.submit(user_id="u2", display_name="策略乙", scorecard=card_bot)
    rankings = board.get_rankings()
    assert len(rankings) == 2
    assert rankings[0]["rank"] == 1
