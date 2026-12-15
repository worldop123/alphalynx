"""tests/test_strategies_backtest_guard_bot.py — 策略、回测、Optuna、Guard 与 BotRunner 测试。"""

from decimal import Decimal

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.backtest.optimizer import OptunaBacktestOptimizer
from alphalynx_engine.backtest.worker import run_backtest_job
from alphalynx_engine.bot_runner.runner import BotRunner
from alphalynx_engine.exchange_adapters.models import NormalizedKline, NormalizedPosition
from alphalynx_engine.execution.router import ExecutionRouter
from alphalynx_engine.execution.shadow import ShadowMatchingEngine
from alphalynx_engine.pnl.guard import LynxGuardService
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk.models import AccountRiskSnapshot, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.strategies.base import StrategyContext
from alphalynx_engine.strategies.builtin import create_strategy
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    TradingMode,
)
from tests.test_realtime_and_streams import _InMemoryRedisStream


def _build_synthetic_bars(prices: list[str]) -> list[NormalizedKline]:
    base_ts = 1765600000000
    bars: list[NormalizedKline] = []
    for i, p_str in enumerate(prices):
        p = Decimal(p_str)
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                timeframe="1h",
                open_time_ms=base_ts + i * 3_600_000,
                open=p,
                high=p + Decimal("50"),
                low=p - Decimal("50"),
                close=p,
                volume=Decimal("100"),
                is_closed=True,
            )
        )
    return bars


async def test_backtest_engine_and_optuna_across_strategies() -> None:
    # 先下跌筑底再持续上涨后回落，触发 EMA 交叉与 RSI 均值回归
    prices = [
        "10000",
        "9900",
        "9800",
        "9700",
        "9600",
        "9500",
        "9400",
        "9300",
        "9200",
        "9100",
        "9000",
        "8950",
        "8900",
        "9050",
        "9300",
        "9600",
        "9900",
        "10300",
        "10700",
        "11100",
        "11500",
        "11900",
        "12200",
        "12400",
        "12100",
        "11700",
        "11300",
        "10900",
        "10500",
    ]
    bars = _build_synthetic_bars(prices)
    engine = BacktestEngine()
    progress_updates: list[int] = []

    async def _on_prog(pct: int) -> None:
        progress_updates.append(pct)

    ema_res = await engine.run(
        BacktestConfig(
            strategy_code="trend_ema",
            strategy_params={"fast_period": 3, "slow_period": 7, "position_pct": "1.2"},
            trading_mode=TradingMode.BALANCED,
            initial_capital_usdt=Decimal("10000"),
        ),
        bars,
        on_progress=_on_prog,
    )
    assert progress_updates[-1] == 100
    assert ema_res.total_trades >= 2
    assert isinstance(ema_res.final_equity_usdt, Decimal)
    assert len(ema_res.equity_curve) == len(bars)

    rsi_res = await engine.run(
        BacktestConfig(
            strategy_code="mean_reversion_rsi",
            strategy_params={
                "period": 5,
                "oversold": "35",
                "overbought": "75",
                "position_pct": "1.2",
            },
            trading_mode=TradingMode.BALANCED,
        ),
        bars,
    )
    assert rsi_res.total_trades >= 1

    grid_res = await engine.run(
        BacktestConfig(
            strategy_code="grid_neutral",
            strategy_params={
                "lower_price": "8800",
                "upper_price": "12600",
                "grid_count": 8,
                "order_usdt": "100",
            },
            trading_mode=TradingMode.BALANCED,
        ),
        bars,
    )
    assert grid_res.total_trades >= 2

    # Optuna 自动寻优
    optimizer = OptunaBacktestOptimizer(engine=engine)
    opt = await optimizer.optimize(
        base_config=BacktestConfig(
            strategy_code="trend_ema",
            strategy_params={"position_pct": "1.2"},
            trading_mode=TradingMode.BALANCED,
        ),
        bars=bars,
        n_trials=4,
    )
    assert opt.trials_count == 4
    assert "fast_period" in opt.best_params

    # arq 后台任务序列化输出测试
    job_out = await run_backtest_job(
        {},
        {"strategy_code": "trend_ema", "strategy_params": {"fast_period": 3, "slow_period": 7}},
        [
            {
                "open_time_ms": b.open_time_ms,
                "open": str(b.open),
                "high": str(b.high),
                "low": str(b.low),
                "close": str(b.close),
                "volume": str(b.volume),
            }
            for b in bars
        ],
    )
    assert "total_return_pct" in job_out


async def test_lynx_guard_and_bot_runner_pipeline() -> None:
    redis_mock = _InMemoryRedisStream()
    bus = RedisEventBus(redis_mock)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    guard = LynxGuardService()

    pos = NormalizedPosition(
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        entry_price=Decimal("90000"),
        mark_price=Decimal("85000"),
        liquidation_price=Decimal("82000"),  # (85000-82000)/85000 = 3.52% <= 5% critical
        leverage=Decimal("10"),
        unrealized_pnl=Decimal("-5000"),
        margin_used=Decimal("9000"),
        event_ts_ms=1765640000000,
    )
    policy = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("trend_ema",))
    account = AccountRiskSnapshot(
        current_equity_usdt=Decimal("9600"),
        peak_equity_usdt=Decimal("10000"),
        daily_start_equity_usdt=Decimal("10000"),
        daily_pnl_usdt=Decimal("-400"),  # 日亏损 4% >= 3%
    )
    metrics = await guard.publish_guard_snapshot(
        user_id="user-1",
        environment=AccountEnvironment.LIVE,
        positions=[pos],
        account=account,
        policy=policy,
        bus=bus,
        seq_tracker=seq,
    )
    assert metrics[0].alert_level == "critical"
    assert metrics[0].unrealized_pnl_usdt == Decimal("-5000")
    assert len(redis_mock.entries) == 2  # pnl_guard_update + guard_alert

    # BotRunner 串联策略 -> Lynx Shield -> Shadow 撮合
    shield = LynxShield(signing_secret="shield-signing-secret-at-least-32-bytes")
    shadow = ShadowMatchingEngine(initial_capital_usdt=Decimal("10000"))
    router = ExecutionRouter(shield=shield, shadow_engine=shadow)
    strategy = create_strategy(
        "trend_ema", {"fast_period": 2, "slow_period": 4, "position_pct": "1"}
    )
    ctx = StrategyContext(
        tenant_id="t-1",
        user_id="user-1",
        bot_id="bot-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.SHADOW,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        strategy_code="trend_ema",
        equity_usdt=Decimal("10000"),
        available_usdt=Decimal("10000"),
    )
    runner = BotRunner(
        strategy=strategy,
        context=ctx,
        policy=policy,
        shield=shield,
        router=router,
        bus=bus,
        seq_tracker=seq,
    )
    bars = _build_synthetic_bars(["10000", "9800", "9600", "9500", "9900", "10500"])
    healthy = AccountRiskSnapshot(
        Decimal("10000"), Decimal("10000"), Decimal("10000"), Decimal("0")
    )
    executed_total = 0
    for b in bars:
        report = await runner.process_bar(b, account=healthy)
        executed_total += len(report.executions)
    assert executed_total >= 1
