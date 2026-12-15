"""services/engine/tests/test_backtest_engine_full.py — Lynx Lab 事件驱动回测全量测试。"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from alphalynx_engine.backtest import (
    BacktestConfig,
    BacktestEngine,
    OptunaBacktestOptimizer,
    ParamBound,
    PromotionGateEvaluator,
    PromotionThresholds,
    check_backtest_quota,
    evaluate_robustness,
    monte_carlo_trade_shuffle,
    run_backtest_job,
    train_test_split_validate,
    walk_forward_analyze,
)
from alphalynx_engine.core.builtin_strategies import EmaTrendStrategy
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import FundingHistoryItem
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk.models import RiskPolicy
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import BacktestJob, BacktestResultRecord, Tenant, User
from alphalynx_shared.enums import (
    AccountEnvironment,
    BacktestStatus,
    ExchangeId,
    MarketType,
    TradingMode,
)
from alphalynx_shared.types import ZERO
from sqlalchemy import select


class _FakeRedis:
    def __init__(self) -> None:
        self.streams: list[tuple[str, dict[str, Any]]] = []

    async def xadd(
        self,
        stream: str,
        fields: dict[str, Any],
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = maxlen, approximate
        self.streams.append((stream, fields))
        return f"{len(self.streams)}-0"


def _build_multi_month_1h_bars() -> list[NormalizedKline]:
    # 跨 2026-10 至 2026-11 的震荡+先跌后涨再回调 60 根 1h K 线（间隔 24h 以覆盖多月并产生多笔交易）
    start = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)
    prices = [
        "10000",
        "9800",
        "9600",
        "9400",
        "9200",
        "9000",
        "8800",
        "8700",
        "8900",
        "9200",
        "9600",
        "10100",
        "10600",
        "11100",
        "11600",
        "12000",
        "12300",
        "12100",
        "11600",
        "11000",
        "10400",
        "9900",
        "9500",
        "9200",
        "9000",
        "9300",
        "9700",
        "10200",
        "10800",
        "11400",
        "11900",
        "12400",
        "12800",
        "12500",
        "12000",
        "11500",
        "11100",
        "10800",
        "11200",
        "11700",
        "12200",
        "12700",
        "13100",
        "12900",
        "12500",
        "12100",
        "12400",
        "12800",
        "13300",
        "13700",
        "13400",
        "12900",
        "12500",
        "12200",
        "12600",
        "13000",
        "13500",
        "13900",
        "13600",
        "13200",
    ]
    bars: list[NormalizedKline] = []
    for i, p_str in enumerate(prices):
        px = Decimal(p_str)
        ts = int((start + timedelta(days=i)).timestamp() * 1000)
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                timeframe="1d",
                open_time_ms=ts,
                open=px,
                high=px + Decimal("150"),
                low=px - Decimal("150"),
                close=px,
                volume=Decimal("500"),
                is_closed=True,
            )
        )
    return bars


async def test_p4_strategy_replay_fine_1m_funding_liquidation_and_full_metrics() -> None:
    bars = _build_multi_month_1h_bars()
    engine = BacktestEngine(registry=get_strategy_registry())

    # 1. 直接复用 P4 BaseStrategy (ema_trend) 零修改回测 + 历史资金费率 + 1m 精细撮合
    funding_history = [
        FundingHistoryItem(
            symbol="BTC/USDT:USDT",
            funding_rate=Decimal("0.0005"),
            timestamp=datetime.fromtimestamp((bars[i].open_time_ms + 3600_000) / 1000, tz=UTC),
        )
        for i in range(5, len(bars), 3)
    ]
    fine_bars = [
        NormalizedKline(
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.SHADOW,
            market_type=MarketType.LINEAR_PERP,
            symbol="BTC/USDT:USDT",
            timeframe="1m",
            open_time_ms=b.open_time_ms + (m * 60_000),
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=Decimal("20"),
            is_closed=True,
        )
        for b in bars
        for m in (0, 30)
    ]

    p4_res = await engine.run(
        BacktestConfig(
            strategy_code="ema_trend",
            strategy_params={
                "fast_period": 2,
                "slow_period": 5,
                "position_pct": "15",
                "stop_loss_pct": "5",
            },
            trading_mode=TradingMode.BALANCED,
            leverage=Decimal("3"),
            initial_capital_usdt=Decimal("10000"),
        ),
        bars,
        fine_bars=fine_bars,
        funding_history=funding_history,
        strategy_instance=EmaTrendStrategy(
            {"fast_period": 2, "slow_period": 5, "position_pct": "15", "stop_loss_pct": "5"}
        ),
    )

    m = p4_res.metrics
    assert m.closed_trades_count >= 2
    assert len(p4_res.trades) == m.closed_trades_count
    assert len(p4_res.equity_curve) == len(bars)
    assert len(p4_res.drawdown_curve) == len(bars)
    assert len(p4_res.monthly_returns) >= 2
    assert m.total_fees_usdt > ZERO
    assert m.fee_ratio_pct > ZERO
    assert m.funding_income_usdt != ZERO
    assert m.avg_holding_hours >= Decimal("24")
    assert isinstance(m.annualized_return_pct, Decimal)
    assert isinstance(m.sharpe_ratio, Decimal)
    assert isinstance(m.sortino_ratio, Decimal)
    assert isinstance(m.calmar_ratio, Decimal)
    assert m.max_drawdown_duration_bars >= 0

    # 2. 验证强平模拟（高杠杆极端下跌路径触发强平 is_liquidation=True）
    crash_start = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)
    crash_prices = ["10000", "9800", "9600", "9400", "9200", "9800", "10400", "8000"]
    crash_bars = [
        NormalizedKline(
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.SHADOW,
            market_type=MarketType.LINEAR_PERP,
            symbol="BTC/USDT:USDT",
            timeframe="1h",
            open_time_ms=int((crash_start + timedelta(hours=i)).timestamp() * 1000),
            open=Decimal(p),
            high=Decimal(p) + Decimal("20"),
            low=Decimal(p) - Decimal("20"),
            close=Decimal(p),
            volume=Decimal("100"),
            is_closed=True,
        )
        for i, p in enumerate(crash_prices)
    ]
    extreme_policy = RiskPolicy.from_mode(
        TradingMode.EXTREME,
        allowed_strategies=("ema_trend",),
        extreme_mode_enabled=True,
        extreme_risk_acknowledged=True,
    )
    liq_res = await engine.run(
        BacktestConfig(
            strategy_code="ema_trend",
            strategy_params={
                "fast_period": 2,
                "slow_period": 5,
                "position_pct": "10",
                "stop_loss_pct": "2",
            },
            trading_mode=TradingMode.EXTREME,
            leverage=Decimal("10"),
            initial_capital_usdt=Decimal("180"),
            risk_policy=extreme_policy,
        ),
        crash_bars,
    )
    assert liq_res.metrics.liquidations_count >= 1
    assert any(tr.is_liquidation for tr in liq_res.trades)


async def test_optuna_multi_objective_and_anti_overfit_robustness() -> None:
    bars = _build_multi_month_1h_bars()
    engine = BacktestEngine(registry=get_strategy_registry())
    optimizer = OptunaBacktestOptimizer(engine=engine)
    base_cfg = BacktestConfig(
        strategy_code="ema_trend",
        strategy_params={"position_pct": "10", "stop_loss_pct": "5"},
        trading_mode=TradingMode.BALANCED,
        leverage=Decimal("2"),
    )

    bounds = [
        ParamBound(name="fast_period", kind="int", low=2, high=6),
        ParamBound(name="slow_period", kind="int", low=7, high=16),
    ]
    mo_res = await optimizer.optimize_multi_objective(
        base_config=base_cfg,
        bars=bars,
        n_trials=6,
        param_bounds=bounds,
        constraint_fn=lambda p: int(p["fast_period"]) < int(p["slow_period"]),
    )
    assert mo_res.trials_count == 6
    assert len(mo_res.pareto_front) >= 1
    assert int(mo_res.recommended.params["fast_period"]) < int(
        mo_res.recommended.params["slow_period"]
    )

    # 防过拟合套件：Train/Test Split、Walk-Forward 与蒙特卡洛稳健性评分
    best_cfg = BacktestConfig(
        strategy_code="ema_trend",
        strategy_params=mo_res.recommended.params,
        trading_mode=TradingMode.BALANCED,
        leverage=Decimal("2"),
    )
    tt = await train_test_split_validate(
        engine=engine, base_config=best_cfg, bars=bars, train_ratio=Decimal("0.65")
    )
    assert tt.train_bars_count + tt.test_bars_count == len(bars)

    wf = await walk_forward_analyze(engine=engine, base_config=best_cfg, bars=bars, n_splits=3)
    assert len(wf.folds) == 3

    mc = monte_carlo_trade_shuffle(
        trade_pnls_usdt=[Decimal("120"), Decimal("-50"), Decimal("200"), Decimal("80")],
        initial_capital_usdt=Decimal("10000"),
        simulations=100,
        seed=7,
    )
    assert mc.simulations == 100
    assert mc.p5_return_pct <= mc.median_return_pct <= mc.p95_return_pct

    rob = await evaluate_robustness(
        engine=engine,
        base_config=best_cfg,
        bars=bars,
        monte_carlo_simulations=100,
    )
    assert ZERO <= rob.robustness_score <= Decimal("100")
    assert rob.verdict in {"robust", "moderate", "overfit_warning"}


async def test_arq_worker_persists_backtests_table_and_promotion_gates(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bt_worker.db'}"
    db_engine = create_async_db_engine(db_url)
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(db_engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    job_id = uuid.uuid4()
    bars = _build_multi_month_1h_bars()
    start_dt = datetime.fromtimestamp(bars[0].open_time_ms / 1000, tz=UTC)
    end_dt = datetime.fromtimestamp(bars[-1].open_time_ms / 1000, tz=UTC)

    async with sf() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="BtT", slug="bt-t", plan_tier="pro"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="bt@alphalynx.io",
                display_name="BT User",
                password_hash="hash",  # noqa: S106
            )
        )
        session.add(
            BacktestJob(
                id=job_id,
                tenant_id=tenant_id,
                user_id=user_id,
                strategy_code="ema_trend",
                exchange="okx",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                timeframe="1d",
                start_at=start_dt,
                end_at=end_dt,
                initial_capital_usdt=Decimal("10000"),
                status=BacktestStatus.QUEUED.value,
                progress_pct=0,
                params_json={"fast_period": 2, "slow_period": 5},
                metrics_json={},
            )
        )

    redis = _FakeRedis()
    bus = RedisEventBus(redis)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    worker_out = await run_backtest_job(
        {"session_factory": sf, "bus": bus, "seq_tracker": seq},
        {
            "job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "strategy_code": "ema_trend",
            "strategy_params": {
                "fast_period": 2,
                "slow_period": 5,
                "position_pct": "12",
                "stop_loss_pct": "5",
            },
            "trading_mode": "balanced",
            "run_robustness": True,
            "monte_carlo_simulations": 50,
        },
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
    assert "sharpe_ratio" in worker_out
    assert "robustness" in worker_out and "robustness_score" in worker_out["robustness"]
    assert len(redis.streams) >= 2

    async with sf() as session:
        db_job = await session.scalar(select(BacktestJob).where(BacktestJob.id == job_id))
        assert db_job is not None
        assert db_job.status == BacktestStatus.COMPLETED.value
        assert db_job.progress_pct == 100

        db_bt = await session.scalar(
            select(BacktestResultRecord).where(BacktestResultRecord.job_id == job_id)
        )
        assert db_bt is not None
        assert db_bt.total_trades >= 2
        assert len(db_bt.monthly_returns_json) >= 2
        assert len(db_bt.equity_curve_json) == len(bars)

    # 套餐配额与上线门槛测试
    q_free_fail = check_backtest_quota(
        plan_tier="free",
        active_jobs_count=1,
        start_at=start_dt,
        end_at=start_dt + timedelta(days=10),
    )
    assert q_free_fail.allowed is False
    q_free_days = check_backtest_quota(
        plan_tier="free",
        active_jobs_count=0,
        start_at=start_dt,
        end_at=start_dt + timedelta(days=45),
    )
    assert q_free_days.allowed is False
    q_pro_ok = check_backtest_quota(
        plan_tier="pro",
        active_jobs_count=1,
        start_at=start_dt,
        end_at=start_dt + timedelta(days=90),
    )
    assert q_pro_ok.allowed is True

    evaluator = PromotionGateEvaluator(PromotionThresholds(min_backtest_trades=5, min_paper_days=7))
    poor_metrics = {
        "total_trades": 2,
        "total_return_pct": "-5",
        "max_drawdown_pct": "30",
        "sharpe_ratio": "0.1",
        "win_rate_pct": "20",
    }
    steady_fail = evaluator.evaluate_backtest_to_paper(
        trading_mode="steady", backtest_metrics=poor_metrics, skip_with_risk_ack=True
    )
    assert steady_fail.passed is False and steady_fail.can_bypass_with_risk_ack is False

    agg_no_ack = evaluator.evaluate_paper_to_live(
        trading_mode="aggressive", paper_running_days=Decimal("2"), skip_with_risk_ack=False
    )
    assert agg_no_ack.passed is False and agg_no_ack.can_bypass_with_risk_ack is True

    agg_skip = evaluator.evaluate_paper_to_live(
        trading_mode="aggressive", paper_running_days=Decimal("2"), skip_with_risk_ack=True
    )
    assert agg_skip.passed is True and agg_skip.bypassed is True

    await db_engine.dispose()
