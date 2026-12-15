"""API 侧雷达套餐隔离（Free/Pro/Elite）、自定义筛选器、动态币池与后台参数配置集成测试。"""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    ExchangeCredential,
    RadarOpportunity,
    RadarSnapshot,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import RadarOpportunityType
from alphalynx_shared.types import utc_now
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


async def test_radar_tiers_filters_universe_safety_gate_and_admin_config(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'radar_tiers.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    t_free, t_pro, t_elite = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    u_free, u_pro, u_elite = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cred_id = uuid.uuid4()
    steady_pid, aggr_pid, bot_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = utc_now()

    async with sf() as sess, sess.begin():
        sess.add(Tenant(id=t_free, name="Free", slug="free-t", plan_tier="free"))
        sess.add(Tenant(id=t_pro, name="Pro", slug="pro-t", plan_tier="pro"))
        sess.add(Tenant(id=t_elite, name="Elite", slug="elite-t", plan_tier="elite"))
        for uid, tid, mail in (
            (u_free, t_free, "f@a.io"),
            (u_pro, t_pro, "p@a.io"),
            (u_elite, t_elite, "e@a.io"),
        ):
            sess.add(
                User(
                    id=uid,
                    tenant_id=tid,
                    email=mail,
                    display_name=mail,
                    password_hash="h",  # noqa: S106
                    is_admin=(uid == u_elite),
                )
            )
        sess.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=t_elite,
                user_id=u_elite,
                exchange="okx",
                environment="demo",
                label="L",
                masked_api_key="okx_****1234",
                key_fingerprint="fp-rad-tier",
                encrypted_envelope={"version": 1},
            )
        )
        sess.add(
            TradingModeProfile(
                id=steady_pid,
                tenant_id=t_elite,
                user_id=u_elite,
                name="稳健",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["momentum_breakout"],
            )
        )
        sess.add(
            TradingModeProfile(
                id=aggr_pid,
                tenant_id=t_elite,
                user_id=u_elite,
                name="激进",
                mode="aggressive",
                max_leverage=Decimal("10"),
                risk_per_trade_pct=Decimal("3"),
                daily_loss_limit_pct=Decimal("8"),
                max_drawdown_limit_pct=Decimal("25"),
                allowed_strategies=["momentum_breakout"],
            )
        )
        sess.add(
            Bot(
                id=bot_id,
                tenant_id=t_elite,
                user_id=u_elite,
                credential_id=cred_id,
                profile_id=aggr_pid,
                name="UniBot",
                exchange="okx",
                environment="demo",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                strategy_code="trend_following",
                trading_mode="aggressive",
            )
        )
        # 为 Free 租户插入 12 条 10 分钟前机会 + 1 条最新实时机会
        for i in range(12):
            sess.add(
                RadarOpportunity(
                    tenant_id=t_free,
                    user_id=u_free,
                    exchange="okx",
                    market_type="linear_perp",
                    symbol=f"OLD{i}/USDT:USDT",
                    opportunity_type=RadarOpportunityType.TREND_BREAKOUT.value,
                    score=Decimal(str(50 + i)),
                    detected_at=now - timedelta(minutes=10),
                )
            )
        sess.add(
            RadarOpportunity(
                tenant_id=t_free,
                user_id=u_free,
                exchange="okx",
                market_type="linear_perp",
                symbol="LIVE_ONLY/USDT:USDT",
                opportunity_type=RadarOpportunityType.NEW_LISTING.value,
                score=Decimal("99"),
                detected_at=now,
            )
        )
        # Pro 实时机会与 Elite 高危 new_listing 机会
        sess.add(
            RadarOpportunity(
                tenant_id=t_pro,
                user_id=u_pro,
                exchange="okx",
                market_type="linear_perp",
                symbol="PRO_LIVE/USDT:USDT",
                opportunity_type=RadarOpportunityType.TREND_BREAKOUT.value,
                score=Decimal("88"),
                detected_at=now,
            )
        )
        opp_new_id = uuid.uuid4()
        sess.add(
            RadarOpportunity(
                id=opp_new_id,
                tenant_id=t_elite,
                user_id=u_elite,
                exchange="okx",
                market_type="spot",
                symbol="NEWCOIN/USDT",
                opportunity_type=RadarOpportunityType.NEW_LISTING.value,
                score=Decimal("92"),
                detected_at=now,
            )
        )
        sess.add(
            RadarSnapshot(
                captured_at=now - timedelta(hours=25),
                exchange="okx",
                market_type="spot",
                symbol="NEWCOIN/USDT",
                opportunity_type=RadarOpportunityType.NEW_LISTING.value,
                score=Decimal("85"),
                price=Decimal("10"),
                return_1h_pct=Decimal("3"),
                return_4h_pct=Decimal("6"),
                return_24h_pct=Decimal("12"),
            )
        )

    app = create_app(settings=ApiSettings())
    current_ctx = {"ctx": TenantUserContext(tenant_id=t_free, user_id=u_free, roles=("user",))}

    async def _override_user() -> TenantUserContext:
        return current_ctx["ctx"]

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with sf() as s:
            yield s
            await s.commit()

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session

    try:
        with TestClient(app) as client:
            # 1. Free 套餐仅看前 10 个且屏蔽 5 分钟内实时机会，禁止创建筛选器
            res_free = client.get("/api/v1/radar/opportunities")
            assert res_free.status_code == 200
            free_syms = [o["symbol"] for o in res_free.json()["data"]]
            assert len(free_syms) == 10
            assert "LIVE_ONLY/USDT:USDT" not in free_syms

            res_free_filter = client.post(
                "/api/v1/radar/filters",
                json={"name": "f", "condition_tree": {"op": "AND", "rules": []}},
            )
            assert res_free_filter.status_code == 403

            # 2. Pro 套餐可读实时机会但无权访问 Elite 自定义筛选器
            current_ctx["ctx"] = TenantUserContext(tenant_id=t_pro, user_id=u_pro, roles=("user",))
            res_pro = client.get("/api/v1/radar/opportunities")
            assert res_pro.status_code == 200
            assert [o["symbol"] for o in res_pro.json()["data"]] == ["PRO_LIVE/USDT:USDT"]
            assert (
                client.post(
                    "/api/v1/radar/filters",
                    json={"name": "f", "condition_tree": {}},
                ).status_code
                == 403
            )

            # 3. Elite 套餐 + 管理员：可保存筛选器、配置动态币池、校验 new_listing 自动交易安全门禁
            current_ctx["ctx"] = TenantUserContext(
                tenant_id=t_elite, user_id=u_elite, roles=("super_admin", "user")
            )
            res_flt = client.post(
                "/api/v1/radar/filters",
                json={
                    "name": "高分套利",
                    "condition_tree": {
                        "op": "AND",
                        "rules": [{"factor": "score", "cmp": ">=", "value": "70"}],
                    },
                },
            )
            assert res_flt.status_code == 201
            assert len(client.get("/api/v1/radar/filters").json()["data"]) == 1

            res_uni = client.post(
                f"/api/v1/radar/bots/{bot_id}/universe",
                json={"top_n": 5, "on_remove_action": "close_immediately"},
            )
            assert res_uni.status_code == 200
            assert res_uni.json()["data"]["universe_config"]["on_remove_action"] == (
                "close_immediately"
            )

            # new_listing 自动交易安全校验：稳健模式拦截、未签风险确认拦截、激进+已签确认放行
            r_bad_mode = client.post(
                f"/api/v1/radar/opportunities/{opp_new_id}/create-bot",
                json={
                    "credential_id": str(cred_id),
                    "profile_id": str(steady_pid),
                    "strategy_code": "momentum_breakout",
                    "auto_trade_enabled": True,
                    "risk_acknowledged": True,
                },
            )
            assert r_bad_mode.status_code == 422

            r_no_ack = client.post(
                f"/api/v1/radar/opportunities/{opp_new_id}/create-bot",
                json={
                    "credential_id": str(cred_id),
                    "profile_id": str(aggr_pid),
                    "strategy_code": "momentum_breakout",
                    "auto_trade_enabled": True,
                    "risk_acknowledged": False,
                },
            )
            assert r_no_ack.status_code == 422

            r_ok = client.post(
                f"/api/v1/radar/opportunities/{opp_new_id}/create-bot",
                json={
                    "credential_id": str(cred_id),
                    "profile_id": str(aggr_pid),
                    "strategy_code": "momentum_breakout",
                    "auto_trade_enabled": True,
                    "risk_acknowledged": True,
                },
            )
            assert r_ok.status_code == 201
            assert r_ok.json()["data"]["auto_trade_enabled"] is True

            # 4. 历史信号表现统计 & 后台质量过滤/评分权重设置
            res_perf = client.get("/api/v1/radar/snapshots/performance")
            assert res_perf.status_code == 200
            assert res_perf.json()["data"]["new_listing"]["win_rate_24h_pct"] == "100.00"

            res_admin_qf = client.put(
                "/api/admin/v1/radar/quality-filter",
                json={"platform_blacklist": ["BAD/USDT"], "min_volume_24h_usdt": "1000000"},
            )
            assert res_admin_qf.status_code == 200
            assert "BAD/USDT" in res_admin_qf.json()["data"]["platform_blacklist"]

            res_admin_w = client.put(
                "/api/admin/v1/radar/scoring-weights",
                json={"momentum_weight": "0.30"},
            )
            assert res_admin_w.status_code == 200
            assert res_admin_w.json()["data"]["momentum_weight"] == "0.30"
    finally:
        await engine.dispose()
