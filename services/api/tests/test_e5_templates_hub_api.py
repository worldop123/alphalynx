"""API 集成测试：资金测评、情景剧本、150+模板目录适配与后台衰退实证下架审计。"""

import base64
import os
import uuid
from typing import Any

import httpx
import pyotp
from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.security.totp import encrypt_totp_secret
from alphalynx_shared.crypto.envelope import EnvelopeCipher
from alphalynx_shared.crypto.kms import build_master_key_provider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import AuditLog, Tenant, User
from alphalynx_shared.enums import RoleCode
from sqlalchemy import select


async def test_e5_templates_hub_api_and_admin_decay_demotion(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e5_templates.db'}"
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
    cipher = EnvelopeCipher(build_master_key_provider(settings))
    t_id = uuid.uuid4()
    u_id = uuid.uuid4()
    totp_secret = pyotp.random_base32()
    enc_totp = await encrypt_totp_secret(
        cipher, secret=totp_secret, tenant_id=str(t_id), user_id=str(u_id)
    )
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="E5Tenant", slug="e5tenant"))
        s.add(
            User(
                id=u_id,
                tenant_id=t_id,
                email="tpladmin@alphalynx.io",
                display_name="TplAdmin",
                password_hash="h",  # noqa: S106
                totp_enabled=True,
                totp_secret_encrypted=enc_totp.model_dump(),
            )
        )

    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf
    app.state.enforce_admin_2fa = True
    app.dependency_overrides[get_current_user] = lambda: TenantUserContext(
        tenant_id=t_id,
        user_id=u_id,
        roles=(RoleCode.SUPER_ADMIN.value, RoleCode.USER.value),
        permissions=("*",),
    )

    async def _test_rls_session() -> Any:
        async with sf() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_rls_session] = _test_rls_session

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1. 资金测评 5 题 & 评估
        r_q = await client.get("/api/v1/templates/quiz/questions")
        assert r_q.status_code == 200 and len(r_q.json()["data"]) == 5

        r_eval = await client.post(
            "/api/v1/templates/quiz/evaluate",
            json={"capital_tier": "growth_5000", "max_drawdown_tolerance": "medium"},
        )
        assert r_eval.status_code == 200
        assert r_eval.json()["data"]["recommended_scheme"]

        # 2. 6 大市场情景剧本 & 应用
        r_pbs = await client.get("/api/v1/templates/playbooks")
        assert r_pbs.status_code == 200 and len(r_pbs.json()["data"]) == 6

        r_apply = await client.post(
            "/api/v1/templates/playbooks/bull_main_wave/apply",
            json={"capital_usdt": "5000"},
        )
        assert r_apply.status_code == 200
        assert r_apply.json()["data"]["capital_compatible"] is True

        # 3. 150+ 官方模板库 & 小资金适配拦截
        r_cat = await client.get("/api/v1/templates/catalog")
        assert r_cat.status_code == 200
        cat_data = r_cat.json()["data"]
        assert cat_data["total"] >= 150

        r_adapt = await client.post(
            "/api/v1/templates/catalog/tpl_spot_grid_btc_5000/adapt",
            json={"available_capital_usdt": "40", "min_notional_usdt": "10"},
        )
        assert r_adapt.status_code == 200
        assert r_adapt.json()["data"]["compatible"] is False
        assert len(r_adapt.json()["data"]["fallback_templates"]) >= 1

        # 4. 5 AI 人设 & 30+ 自动化模板
        r_ai = await client.get("/api/v1/templates/ai-personas")
        assert r_ai.status_code == 200 and len(r_ai.json()["data"]) == 5
        r_auto = await client.get("/api/v1/templates/automation-presets")
        assert r_auto.status_code == 200 and r_auto.json()["data"]["total"] >= 30

        # 5. 后台实证评估与自动衰退下架（强制 2FA + 写审计日志 + 目录降权）
        r_no_2fa = await client.post(
            "/api/admin/v1/templates/evidence/evaluate",
            json={
                "template_id": "tpl_spot_grid_btc_500",
                "rolling_90d_return_pct": "-12",
                "rolling_365d_return_pct": "8",
                "rolling_90d_drawdown_pct": "22",
                "historical_max_drawdown_pct": "15",
                "rolling_90d_sharpe": "-0.4",
                "walk_forward_score": "0.3",
                "shadow_30d_return_pct": "-4",
                "shadow_drawdown_pct": "16",
            },
        )
        assert r_no_2fa.status_code == 403

        code = pyotp.TOTP(totp_secret).now()
        r_ev = await client.post(
            "/api/admin/v1/templates/evidence/evaluate",
            headers={"X-TOTP-Code": code},
            json={
                "template_id": "tpl_spot_grid_btc_500",
                "rolling_90d_return_pct": "-12",
                "rolling_365d_return_pct": "8",
                "rolling_90d_drawdown_pct": "22",
                "historical_max_drawdown_pct": "15",
                "rolling_90d_sharpe": "-0.4",
                "walk_forward_score": "0.3",
                "shadow_30d_return_pct": "-4",
                "shadow_drawdown_pct": "16",
            },
        )
        assert r_ev.status_code == 200
        assert r_ev.json()["data"]["recommendation_status"] == "demoted_decay"
        assert "暂不推荐（策略衰退）" in r_ev.json()["data"]["demotion_reason_zh"]

        # 检查前端目录已反映该模板被降权，且审计日志已落库
        r_cat2 = await client.get("/api/v1/templates/catalog?strategy_key=spot_grid")
        items2 = {i["template_id"]: i for i in r_cat2.json()["data"]["items"]}
        assert (
            items2["tpl_spot_grid_btc_500"]["evidence"]["recommendation_status"] == "demoted_decay"
        )

    async with sf() as s:
        audit = await s.scalar(
            select(AuditLog).where(AuditLog.action == "template_evidence_evaluated")
        )
        assert audit is not None

    await engine.dispose()
