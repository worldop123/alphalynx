"""arq 异步回测队列任务定义（进度实时更新、结果存入 backtests 与 backtest_jobs 表）。"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.config import get_settings
from alphalynx_shared.db.models import BacktestJob, BacktestResultRecord
from alphalynx_shared.enums import (
    AccountEnvironment,
    BacktestStatus,
    ExchangeId,
    MarketType,
    TradingMode,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import to_decimal
from arq.connections import RedisSettings
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.backtest.simulator import serialize_backtest_payload
from alphalynx_engine.backtest.validation import evaluate_robustness
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import FundingHistoryItem
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker, channel_for_user

logger = get_logger(__name__)


def _parse_klines(
    cfg: BacktestConfig, raw_bars: list[dict[str, Any]], *, timeframe: str | None = None
) -> list[NormalizedKline]:
    tf = timeframe or cfg.timeframe
    return [
        NormalizedKline(
            exchange=cfg.exchange,
            environment=AccountEnvironment.SHADOW,
            market_type=cfg.market_type,
            symbol=cfg.symbol,
            timeframe=str(b.get("timeframe") or tf),
            open_time_ms=int(b["open_time_ms"]),
            open=to_decimal(b["open"]),
            high=to_decimal(b["high"]),
            low=to_decimal(b["low"]),
            close=to_decimal(b["close"]),
            volume=to_decimal(b["volume"]),
            is_closed=True,
        )
        for b in raw_bars
    ]


def _parse_funding(
    symbol: str, raw_funding: list[dict[str, Any]] | None
) -> list[FundingHistoryItem]:
    if not raw_funding:
        return []
    out: list[FundingHistoryItem] = []
    for item in raw_funding:
        ts_val = int(item["timestamp_ms"])
        out.append(
            FundingHistoryItem(
                symbol=symbol,
                funding_rate=to_decimal(item["funding_rate"]),
                timestamp=datetime.fromtimestamp(ts_val / 1000, tz=UTC),
            )
        )
    return out


async def _update_job_progress(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None,
    job_uuid: uuid.UUID | None,
    pct: int,
    bus: RedisEventBus | None,
    seq_tracker: ChannelSequenceTracker | None,
    user_id: str | None,
) -> None:
    if session_factory is not None and job_uuid is not None:
        async with session_factory() as session, session.begin():
            job = await session.scalar(select(BacktestJob).where(BacktestJob.id == job_uuid))
            if job is not None:
                job.status = BacktestStatus.RUNNING.value
                job.progress_pct = pct
    if bus is not None and seq_tracker is not None and user_id:
        await bus.publish(
            await seq_tracker.build_envelope(
                channel=channel_for_user(user_id),
                event_type="backtest_progress",
                environment=AccountEnvironment.SHADOW,
                event_ts_ms=int(datetime.now(UTC).timestamp() * 1000),
                payload={
                    "job_id": str(job_uuid) if job_uuid else None,
                    "progress_pct": pct,
                    "status": BacktestStatus.RUNNING.value,
                },
            )
        )


async def run_backtest_job(
    ctx: dict[str, Any],
    job_payload: dict[str, Any],
    bars_payload: list[dict[str, Any]],
) -> dict[str, Any]:
    """arq 后台回测任务：实时更新进度，并将完整绩效、曲线及稳健性报告写入 backtests 表。"""
    session_factory: async_sessionmaker[AsyncSession] | None = ctx.get("session_factory")
    bus: RedisEventBus | None = ctx.get("bus")
    seq_tracker: ChannelSequenceTracker | None = ctx.get("seq_tracker")

    raw_job_id = job_payload.get("job_id")
    job_uuid = uuid.UUID(str(raw_job_id)) if raw_job_id else None
    user_id_str = str(job_payload["user_id"]) if job_payload.get("user_id") else None
    tenant_id_str = str(job_payload["tenant_id"]) if job_payload.get("tenant_id") else None

    cfg = BacktestConfig(
        strategy_code=str(job_payload["strategy_code"]),
        strategy_params=dict(job_payload.get("strategy_params", {})),
        exchange=ExchangeId(job_payload.get("exchange", "okx")),
        market_type=MarketType(job_payload.get("market_type", "linear_perp")),
        symbol=str(job_payload.get("symbol", "BTC/USDT:USDT")),
        timeframe=str(job_payload.get("timeframe", "1h")),
        initial_capital_usdt=to_decimal(job_payload.get("initial_capital_usdt", "10000")),
        trading_mode=TradingMode(job_payload.get("trading_mode", "steady")),
        leverage=to_decimal(job_payload.get("leverage", "1")),
    )
    bars = _parse_klines(cfg, bars_payload)
    fine_raw = job_payload.get("fine_1m_bars")
    fine_bars = _parse_klines(cfg, fine_raw, timeframe="1m") if fine_raw else None
    funding_hist = _parse_funding(cfg.symbol, job_payload.get("funding_history"))

    engine = BacktestEngine()

    async def _on_prog(pct: int) -> None:
        await _update_job_progress(
            session_factory=session_factory,
            job_uuid=job_uuid,
            pct=pct,
            bus=bus,
            seq_tracker=seq_tracker,
            user_id=user_id_str,
        )

    try:
        res = await engine.run(
            cfg,
            bars,
            fine_bars=fine_bars,
            funding_history=funding_hist,
            on_progress=_on_prog,
        )
        robust_dict: dict[str, Any] = {}
        robust_score: Decimal | None = None
        if job_payload.get("run_robustness"):
            rob = await evaluate_robustness(
                engine=engine,
                base_config=cfg,
                bars=bars,
                full_result=res,
                monte_carlo_simulations=int(job_payload.get("monte_carlo_simulations", 100)),
            )
            robust_dict = rob.to_dict()
            robust_score = rob.robustness_score

        serialized = serialize_backtest_payload(
            metrics=res.metrics,
            equity_curve=res.equity_curve,
            drawdown_curve=res.drawdown_curve,
            monthly_returns=res.monthly_returns,
            trades=res.trades,
            robustness=robust_dict,
        )

        if session_factory is not None and job_uuid is not None:
            async with session_factory() as session, session.begin():
                job = await session.scalar(select(BacktestJob).where(BacktestJob.id == job_uuid))
                t_id = (
                    uuid.UUID(tenant_id_str)
                    if tenant_id_str
                    else (job.tenant_id if job is not None else uuid.uuid4())
                )
                u_id = (
                    uuid.UUID(user_id_str)
                    if user_id_str
                    else (job.user_id if job is not None else uuid.uuid4())
                )
                if job is not None:
                    job.status = BacktestStatus.COMPLETED.value
                    job.progress_pct = 100
                    job.metrics_json = serialized["metrics"]

                existing_rep = await session.scalar(
                    select(BacktestResultRecord).where(BacktestResultRecord.job_id == job_uuid)
                )
                if existing_rep is None:
                    session.add(
                        BacktestResultRecord(
                            tenant_id=t_id,
                            user_id=u_id,
                            job_id=job_uuid,
                            strategy_code=cfg.strategy_code,
                            symbol=cfg.symbol,
                            timeframe=cfg.timeframe,
                            total_return_pct=res.metrics.total_return_pct,
                            annualized_return_pct=res.metrics.annualized_return_pct,
                            max_drawdown_pct=res.metrics.max_drawdown_pct,
                            max_drawdown_duration_hours=res.metrics.max_drawdown_duration_hours,
                            sharpe_ratio=res.metrics.sharpe_ratio,
                            sortino_ratio=res.metrics.sortino_ratio,
                            calmar_ratio=res.metrics.calmar_ratio,
                            win_rate_pct=res.metrics.win_rate_pct,
                            profit_factor=res.metrics.profit_factor,
                            total_trades=res.metrics.total_trades,
                            avg_holding_hours=res.metrics.avg_holding_hours,
                            fee_ratio_pct=res.metrics.fee_ratio_pct,
                            funding_income_usdt=res.metrics.funding_income_usdt,
                            robustness_score=robust_score,
                            equity_curve_json=serialized["equity_curve"],
                            drawdown_curve_json=serialized["drawdown_curve"],
                            monthly_returns_json=serialized["monthly_returns"],
                            trades_json=serialized["trades"],
                            robustness_json=robust_dict,
                            metrics_json=serialized["metrics"],
                        )
                    )

        logger.info(
            "arq_backtest_completed",
            strategy=cfg.strategy_code,
            total_trades=res.total_trades,
            total_return_pct=format(res.total_return_pct, "f"),
        )
        return {
            **serialized["metrics"],
            "rejected_by_risk_count": res.rejected_by_risk_count,
            "monthly_returns": serialized["monthly_returns"],
            "robustness": robust_dict,
        }
    except Exception as exc:
        if session_factory is not None and job_uuid is not None:
            async with session_factory() as session, session.begin():
                job = await session.scalar(select(BacktestJob).where(BacktestJob.id == job_uuid))
                if job is not None:
                    job.status = BacktestStatus.FAILED.value
                    job.error_message = str(exc)
        raise


class WorkerSettings:
    """arq Worker 启动配置类。"""

    functions = [run_backtest_job]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
