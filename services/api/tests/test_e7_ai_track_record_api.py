"""API 集成测试：AI 量化研究员、交叉验证、RAG 引用、无 AI 对照组与防篡改业绩。"""

import base64
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.billing.entitlements import ensure_default_plans_seeded
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    EquitySnapshot,
    ExchangeCredential,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import AccountEnvironment, RoleCode, TradingMode
from fastapi import Header


async def test_e7_ai_lab_and_verifiable_track_record_api(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e7_ai_track.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    settings = ApiSettings(
        env="development",
        database_url=db_url,
        kms_provider="env",
        kms_master_key_b64=master_b64,  # type: ignore[arg-type]
        jwt_secret_key="test_jwt_secret_key_at_least_32_bytes_ok",  # type: ignore[arg-type]
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
        key_fingerprint_pepper="test_fingerprint_pepper_at_least_32_bytes",  # type: ignore[arg-type]
    )

    t_free_id = uuid.uuid4()
    t_elite_id = uuid.uuid4()
    u_free_id = uuid.uuid4()
    u_elite_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    prof_id = uuid.uuid4()
    bot_id = uuid.uuid4()
    now = datetime.now(UTC)

    async with sf() as session, session.begin():
        await ensure_default_plans_seeded(session)
        session.add_all(
            [
                Tenant(
                    id=t_free_id,
                    name="Free Tenant",
                    slug=f"free-{t_free_id.hex[:6]}",
                    plan_tier="free",
                ),
                Tenant(
                    id=t_elite_id,
                    name="Elite Tenant",
                    slug=f"elite-{t_elite_id.hex[:6]}",
                    plan_tier="elite",
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                User(
                    id=u_free_id,
                    tenant_id=t_free_id,
                    email="free@e7.test",
                    display_name="Free",
                    password_hash="x",  # noqa: S106
                    is_active=True,
                ),
                User(
                    id=u_elite_id,
                    tenant_id=t_elite_id,
                    email="elite@e7.test",
                    display_name="Elite",
                    password_hash="x",  # noqa: S106
                    is_active=True,
                ),
            ]
        )
        await session.flush()
        session.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=t_elite_id,
                user_id=u_elite_id,
                exchange="okx",
                environment="live",
                label="Live Account",
                masked_api_key="okx***live",
                key_fingerprint=f"fp-{uuid.uuid4().hex[:16]}",
                encrypted_envelope={"ciphertext": "enc"},
            )
        )
        session.add(
            TradingModeProfile(
                id=prof_id,
                tenant_id=t_elite_id,
                user_id=u_elite_id,
                name="Steady",
                mode=TradingMode.STEADY.value,
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=[],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
        await session.flush()
        session.add(
            Bot(
                id=bot_id,
                tenant_id=t_elite_id,
                user_id=u_elite_id,
                credential_id=cred_id,
                profile_id=prof_id,
                exchange="okx",
                symbol="BTC/USDT",
                strategy_code="spot_grid",
                name="Verified Bot",
                trading_mode=TradingMode.STEADY.value,
                environment=AccountEnvironment.LIVE.value,
                market_type="spot",
                strategy_params={},
                allocated_equity_usdt=Decimal("1000"),
                current_equity_usdt=Decimal("1120"),
                peak_equity_usdt=Decimal("1150"),
                created_at=now - timedelta(days=10),
            )
        )
        session.add_all(
            [
                EquitySnapshot(
                    tenant_id=t_elite_id,
                    user_id=u_elite_id,
                    scope="bot",
                    bot_id=bot_id,
                    equity_usdt=Decimal("1000"),
                    snapshot_at=now - timedelta(days=10),
                ),
                EquitySnapshot(
                    tenant_id=t_elite_id,
                    user_id=u_elite_id,
                    scope="bot",
                    bot_id=bot_id,
                    equity_usdt=Decimal("1120"),
                    snapshot_at=now - timedelta(minutes=5),
                ),
            ]
        )

    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf

    async def _fake_user(x_test_tier: str = Header("elite")) -> TenantUserContext:
        if x_test_tier == "free":
            return TenantUserContext(
                tenant_id=t_free_id,
                user_id=u_free_id,
                roles=(RoleCode.USER.value,),
                permissions=("self:profile:read",),
            )
        return TenantUserContext(
            tenant_id=t_elite_id,
            user_id=u_elite_id,
            roles=(RoleCode.USER.value,),
            permissions=("self:profile:read",),
        )

    async def _test_rls_session() -> Any:
        async with sf() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_current_user] = _fake_user
    app.dependency_overrides[get_rls_session] = _test_rls_session

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1. Free 套餐访问 AI 量化研究员 -> 403
        res_free = await client.post(
            "/api/v1/ai-lab/researcher/propose",
            headers={"X-Test-Tier": "free"},
            json={
                "hypotheses": [
                    {
                        "hypothesis_id": "h1",
                        "title": "均线趋势",
                        "strategy_code": "trend_following",
                        "symbol": "BTC/USDT:USDT",
                        "timeframe": "1h",
                    }
                ]
            },
        )
        assert res_free.status_code == 403

        # 2. 携带 Python 代码注入片段 -> 422 拦截
        res_code = await client.post(
            "/api/v1/ai-lab/researcher/propose",
            headers={"X-Test-Tier": "elite"},
            json={
                "hypotheses": [
                    {
                        "hypothesis_id": "h-bad",
                        "title": "def exploit(): import os",
                        "strategy_code": "trend_following",
                        "symbol": "BTC/USDT:USDT",
                        "timeframe": "1h",
                    }
                ]
            },
        )
        assert res_code.status_code == 422

        # 3. 合法 Elite 提出 2 个研究假设 -> 返回多重检验惩罚 + auto_live_allowed=False
        res_ok = await client.post(
            "/api/v1/ai-lab/researcher/propose",
            headers={"X-Test-Tier": "elite"},
            json={
                "hypotheses": [
                    {
                        "hypothesis_id": "h-trend",
                        "title": "均线交叉动量",
                        "strategy_code": "trend_following",
                        "symbol": "BTC/USDT:USDT",
                        "timeframe": "1h",
                        "strategy_params": {
                            "entry_mode": "ema_cross",
                            "fast_period": 5,
                            "slow_period": 12,
                        },
                    },
                    {
                        "hypothesis_id": "h-dca",
                        "title": "智能定投平滑",
                        "strategy_code": "smart_dca",
                        "symbol": "BTC/USDT:USDT",
                        "timeframe": "1h",
                    },
                ]
            },
        )
        assert res_ok.status_code == 200
        body_ok = res_ok.json()["data"]
        assert body_ok["auto_live_allowed"] is False
        assert body_ok["multiple_testing_trials"] >= 2

        # 4. 多模型交叉验证 / RAG 问答 / 无 AI 对照组
        res_cv = await client.post(
            "/api/v1/ai-lab/cross-validate",
            headers={"X-Test-Tier": "elite"},
            json={"symbol": "BTC/USDT:USDT", "market_summary": {"trend": "up", "rsi": 58}},
        )
        assert res_cv.status_code == 200
        assert res_cv.json()["data"]["consensus_status"] == "consensus"

        res_rag = await client.post(
            "/api/v1/ai-lab/rag/query",
            headers={"X-Test-Tier": "elite"},
            json={"query": "OKX 模拟盘 网格策略"},
        )
        assert res_rag.status_code == 200
        assert len(res_rag.json()["data"]["citations"]) >= 1

        res_sc = await client.post(
            "/api/v1/ai-lab/shadow-control/evaluate",
            headers={"X-Test-Tier": "elite"},
            json={
                "bot_id": str(bot_id),
                "initial_capital_usdt": "1000",
                "ai_track": {
                    "gross_return_pct": "2.0",
                    "trading_fees_usdt": "5",
                    "ai_token_cost_usdt": "30",
                    "sharpe_ratio": "0.5",
                    "max_drawdown_pct": "6",
                    "trades_count": 10,
                },
                "rule_only_track": {
                    "gross_return_pct": "4.0",
                    "trading_fees_usdt": "5",
                    "ai_token_cost_usdt": "0",
                    "sharpe_ratio": "1.2",
                    "max_drawdown_pct": "5",
                    "trades_count": 10,
                },
            },
        )
        assert res_sc.status_code == 200
        assert res_sc.json()["data"]["auto_deweighted"] is True

        # 5. 防篡改 HMAC 业绩证明：越权拦截(404) -> 签发脱敏凭证 -> 公开验真 -> 篡改失败
        res_idor = await client.post(
            "/api/v1/track-records/issue",
            headers={"X-Test-Tier": "free"},
            json={"bot_id": str(bot_id), "hide_absolute_amounts": True},
        )
        assert res_idor.status_code == 404

        res_issue = await client.post(
            "/api/v1/track-records/issue",
            headers={"X-Test-Tier": "elite"},
            json={"bot_id": str(bot_id), "hide_absolute_amounts": True},
        )
        assert res_issue.status_code == 200
        rec = res_issue.json()["data"]
        assert rec["amounts_masked"] is True
        assert rec["initial_equity_usdt"] is None
        assert rec["roi_pct"] == "12.00"

        res_pub = await client.get(f"/api/v1/track-records/verify/{rec['share_token']}")
        assert res_pub.status_code == 200
        assert res_pub.json()["data"]["verification"]["valid"] is True

        tampered = dict(rec)
        tampered["roi_pct"] = "999.00"
        res_tamper = await client.post("/api/v1/track-records/verify-payload", json=tampered)
        assert res_tamper.status_code == 200
        assert res_tamper.json()["data"]["valid"] is False
        assert res_tamper.json()["data"]["tampered"] is True

    await engine.dispose()
