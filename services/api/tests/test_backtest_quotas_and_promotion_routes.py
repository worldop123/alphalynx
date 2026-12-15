"""API 套餐回测配额限制、backtests 详细报告查询与机器人上线门槛接口测试。"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    BacktestJob,
    BacktestResultRecord,
    Bot,
    ExchangeCredential,
    Tenant,
    User,
)
from alphalynx_shared.enums import BacktestStatus, BotStatus
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def test_backtest_plan_quotas_and_bot_promotion_gates(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bt_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    async with sf() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="BT Tenant", slug="bt-quota", plan_tier="free"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="btquota@alphalynx.io",
                display_name="BT Quota",
                password_hash="hash",  # noqa: S106
            )
        )
        session.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx-****1234",
                key_fingerprint="fp-bt-quota-1",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=False,
            )
        )

    app = create_app(settings=ApiSettings(env="development", database_url=db_url))

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(
            tenant_id=tenant_id,
            user_id=user_id,
            roles=("user",),
            permissions=(),
            jti="jti-bt-quota",
        )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with sf() as session, session.begin():
            yield session

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session

    with TestClient(app) as client:
        # 1. free 套餐请求 45 天回测 -> 被拒绝 (403)
        too_long = client.post(
            "/api/v1/backtests",
            json={
                "strategy_code": "ema_trend",
                "symbol": "BTC/USDT:USDT",
                "timeframe": "1h",
                "start_at": "2026-10-01T00:00:00Z",
                "end_at": "2026-11-15T00:00:00Z",
            },
        )
        assert too_long.status_code == 403

        # 2. free 套餐提交合法 20 天任务 -> 成功 (QUEUED)
        ok_bt = client.post(
            "/api/v1/backtests",
            json={
                "strategy_code": "ema_trend",
                "symbol": "BTC/USDT:USDT",
                "timeframe": "1h",
                "start_at": "2026-11-01T00:00:00Z",
                "end_at": "2026-11-20T00:00:00Z",
            },
        )
        assert ok_bt.status_code == 201
        job1_id = uuid.UUID(ok_bt.json()["data"]["id"])

        # free 套餐第 2 个并发任务 -> 被拒绝 (403)
        dup_bt = client.post(
            "/api/v1/backtests",
            json={
                "strategy_code": "ema_trend",
                "symbol": "BTC/USDT:USDT",
                "timeframe": "1h",
                "start_at": "2026-11-01T00:00:00Z",
                "end_at": "2026-11-15T00:00:00Z",
            },
        )
        assert dup_bt.status_code == 403

        # 3. 创建稳健/激进配置，写入完成态 backtests 记录验证详情查询与上线门槛
        steady_prof = client.post(
            "/api/v1/trading-modes/profiles",
            json={"name": "稳健", "mode": "steady", "is_default": True},
        ).json()["data"]["id"]
        agg_prof = client.post(
            "/api/v1/trading-modes/profiles",
            json={"name": "激进", "mode": "aggressive"},
        ).json()["data"]["id"]

        bot_steady_id = client.post(
            "/api/v1/bots",
            json={
                "name": "稳健一号",
                "credential_id": str(cred_id),
                "profile_id": steady_prof,
                "exchange": "okx",
                "strategy_code": "ema_trend",
                "symbol": "BTC/USDT:USDT",
                "allocated_equity_usdt": "1000",
            },
        ).json()["data"]["id"]
        bot_agg_id = client.post(
            "/api/v1/bots",
            json={
                "name": "激进一号",
                "credential_id": str(cred_id),
                "profile_id": agg_prof,
                "exchange": "okx",
                "strategy_code": "ema_trend",
                "symbol": "BTC/USDT:USDT",
                "allocated_equity_usdt": "1000",
            },
        ).json()["data"]["id"]

        # 稳健机器人尚无合格回测 -> 晋级模拟盘被拒 (422)
        fail_paper = client.post(
            f"/api/v1/bots/{bot_steady_id}/promote",
            json={"target_stage": "paper", "skip_gate_with_risk_ack": True},
        )
        assert fail_paper.status_code == 422

        # 将任务 1 标记完成并插入 backtests 表完整报告
        async with sf() as session, session.begin():
            j1 = await session.scalar(select(BacktestJob).where(BacktestJob.id == job1_id))
            assert j1 is not None
            j1.status = BacktestStatus.COMPLETED.value
            j1.progress_pct = 100
            good_metrics = {
                "total_trades": 12,
                "total_return_pct": "18.5",
                "max_drawdown_pct": "6.2",
                "sharpe_ratio": "1.9",
                "win_rate_pct": "58.3",
            }
            j1.metrics_json = good_metrics
            session.add(
                BacktestResultRecord(
                    tenant_id=j1.tenant_id,
                    user_id=j1.user_id,
                    job_id=j1.id,
                    strategy_code="ema_trend",
                    symbol="BTC/USDT:USDT",
                    timeframe="1h",
                    total_return_pct=Decimal("18.5"),
                    annualized_return_pct=Decimal("60"),
                    max_drawdown_pct=Decimal("6.2"),
                    max_drawdown_duration_hours=Decimal("12"),
                    sharpe_ratio=Decimal("1.9"),
                    sortino_ratio=Decimal("2.4"),
                    calmar_ratio=Decimal("3.0"),
                    win_rate_pct=Decimal("58.3"),
                    profit_factor=Decimal("2.1"),
                    total_trades=12,
                    avg_holding_hours=Decimal("6"),
                    fee_ratio_pct=Decimal("0.4"),
                    funding_income_usdt=Decimal("3.2"),
                    robustness_score=Decimal("78"),
                    equity_curve_json=[{"timestamp_ms": 1, "equity_usdt": "11850"}],
                    monthly_returns_json=[
                        {
                            "year": 2026,
                            "month": 11,
                            "label": "2026-11",
                            "return_pct": "18.5",
                        }
                    ],
                    trades_json=[{"trade_id": "t1", "net_pnl_usdt": "185"}],
                    robustness_json={"robustness_score": "78", "verdict": "robust"},
                    metrics_json=good_metrics,
                )
            )

        # GET /backtests/{job_id} 返回完整 backtests 报告
        det = client.get(f"/api/v1/backtests/{job1_id}")
        assert det.status_code == 200
        assert det.json()["data"]["robustness"]["verdict"] == "robust"
        assert len(det.json()["data"]["monthly_returns"]) == 1

        # 稳健机器人回测达标 -> 成功进入模拟盘
        pass_paper = client.post(
            f"/api/v1/bots/{bot_steady_id}/promote",
            json={"target_stage": "paper", "backtest_id": str(job1_id)},
        )
        assert pass_paper.status_code == 200
        assert pass_paper.json()["data"]["bot"]["status"] == BotStatus.PAPER.value

        # 模拟盘运行 1 天 (<7 天)：稳健禁止进入实盘；激进确认风险后允许跳过进入实盘
        async with sf() as session, session.begin():
            for bid in (bot_steady_id, bot_agg_id):
                b_row = await session.scalar(select(Bot).where(Bot.id == uuid.UUID(bid)))
                assert b_row is not None
                b_row.paper_started_at = datetime.now(UTC) - timedelta(days=1)
            t_row = await session.scalar(select(Tenant))
            assert t_row is not None
            t_row.plan_tier = "pro"

        assert (
            client.post(
                f"/api/v1/bots/{bot_steady_id}/promote",
                json={"target_stage": "live", "skip_gate_with_risk_ack": True},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/bots/{bot_agg_id}/promote",
                json={"target_stage": "live", "skip_gate_with_risk_ack": False},
            ).status_code
            == 422
        )
        agg_skip = client.post(
            f"/api/v1/bots/{bot_agg_id}/promote",
            json={"target_stage": "live", "skip_gate_with_risk_ack": True},
        )
        assert agg_skip.status_code == 200
        assert agg_skip.json()["data"]["promotion_gate"]["bypassed"] is True
        assert agg_skip.json()["data"]["bot"]["environment"] == "live"

        # pro 套餐允许 90 天回测区间
        pro_bt = client.post(
            "/api/v1/backtests",
            json={
                "strategy_code": "ema_trend",
                "symbol": "BTC/USDT:USDT",
                "timeframe": "4h",
                "start_at": "2026-09-01T00:00:00Z",
                "end_at": "2026-11-30T00:00:00Z",
            },
        )
        assert pro_bt.status_code == 201

    await engine.dispose()
