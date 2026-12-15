"""集成测试：Free/Pro/Elite/Team 套餐权益联动拦截与后台 7 所健康/8 方案风控/AI 研究监控。"""

import base64
import os
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pyotp
from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.billing.entitlements import ensure_default_plans_seeded
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.rbac import ensure_system_roles_seeded
from alphalynx_api.security.totp import encrypt_totp_secret
from alphalynx_shared.crypto.envelope import EnvelopeCipher
from alphalynx_shared.crypto.kms import build_master_key_provider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import AuditLog, Tenant, User
from alphalynx_shared.enums import RoleCode
from fastapi import Header
from sqlalchemy import select


async def test_e9_entitlements_matrix_and_admin_ops(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e9_ops.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    totp_secret = pyotp.random_base32()

    settings = ApiSettings(
        env="development",
        database_url=db_url,
        kms_provider="env",
        kms_master_key_b64=master_b64,  # type: ignore[arg-type]
        jwt_secret_key="test_jwt_secret_key_at_least_32_bytes_ok",  # type: ignore[arg-type]
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
        key_fingerprint_pepper="test_fingerprint_pepper_at_least_32_bytes",  # type: ignore[arg-type]
    )

    tenants = {
        tier: uuid.uuid4() for tier in ("free", "pro", "elite", "team")
    }
    users = {
        tier: uuid.uuid4() for tier in ("free", "pro", "elite", "team", "admin")
    }
    cipher = EnvelopeCipher(build_master_key_provider(settings))
    enc_totp = await encrypt_totp_secret(
        cipher,
        secret=totp_secret,
        tenant_id=str(tenants["team"]),
        user_id=str(users["admin"]),
    )

    async with sf() as s, s.begin():
        await ensure_default_plans_seeded(s)
        await ensure_system_roles_seeded(s)
        for tier, tid in tenants.items():
            s.add(Tenant(id=tid, name=f"Org {tier}", slug=f"org-{tier}", plan_tier=tier))
        await s.flush()
        for tier in ("free", "pro", "elite", "team"):
            s.add(
                User(
                    id=users[tier],
                    tenant_id=tenants[tier],
                    email=f"{tier}@e9.test",
                    display_name=tier,
                    password_hash="x",  # noqa: S106
                    is_active=True,
                )
            )
        s.add(
            User(
                id=users["admin"],
                tenant_id=tenants["team"],
                email="ops-admin@e9.test",
                display_name="OpsAdmin",
                password_hash="x",  # noqa: S106
                is_active=True,
                totp_enabled=True,
                totp_secret_encrypted=enc_totp.model_dump(),
            )
        )

    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf

    async def _fake_user(x_actor: str = Header("free")) -> TenantUserContext:
        if x_actor == "admin":
            return TenantUserContext(
                tenant_id=tenants["team"],
                user_id=users["admin"],
                roles=(RoleCode.SUPER_ADMIN.value,),
                permissions=("*",),
            )
        tier = x_actor if x_actor in tenants else "free"
        return TenantUserContext(
            tenant_id=tenants[tier],
            user_id=users[tier],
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
        # 1. Free 套餐验证：L0 允许，L2/L4 资金仓被拦，压力测试被拦，SOR 被拦，回放每日限 3 次
        res_free_l0 = await client.post(
            "/api/v1/vaults",
            headers={"X-Actor": "free"},
            json={
                "name": "Free L0 Gold",
                "scheme_code": "l0_fixed_yield",
                "initial_principal_usdt": "200",
            },
        )
        assert res_free_l0.status_code == 201

        res_free_l2 = await client.post(
            "/api/v1/vaults",
            headers={"X-Actor": "free"},
            json={
                "name": "Free L2 Blocked",
                "scheme_code": "l2_all_weather",
                "initial_principal_usdt": "500",
            },
        )
        assert res_free_l2.status_code == 403

        res_free_stress = await client.post(
            "/api/v1/risk-lab/stress-test/run",
            headers={"X-Actor": "free"},
            json={"total_equity_usdt": "1000", "positions": []},
        )
        assert res_free_stress.status_code == 403

        for _ in range(3):
            ok_rep = await client.post(
                "/api/v1/risk-lab/replay/sessions",
                headers={"X-Actor": "free"},
                json={"symbol": "BTC/USDT:USDT", "initial_capital_usdt": "1000"},
            )
            assert ok_rep.status_code == 200
        blocked_rep = await client.post(
            "/api/v1/risk-lab/replay/sessions",
            headers={"X-Actor": "free"},
            json={"symbol": "BTC/USDT:USDT", "initial_capital_usdt": "1000"},
        )
        assert blocked_rep.status_code == 403

        # 2. Pro 套餐：解锁 L2 & 压力测试，但仍拦 Elite 智能路由 SOR 与 Team 子账户划转
        res_pro_l2 = await client.post(
            "/api/v1/vaults",
            headers={"X-Actor": "pro"},
            json={
                "name": "Pro L2",
                "scheme_code": "l2_all_weather",
                "initial_principal_usdt": "500",
            },
        )
        assert res_pro_l2.status_code == 201

        res_pro_stress = await client.post(
            "/api/v1/risk-lab/stress-test/run",
            headers={"X-Actor": "pro"},
            json={"total_equity_usdt": "1000", "positions": []},
        )
        assert res_pro_stress.status_code == 200

        sor_payload = {
            "symbol": "BTC/USDT:USDT",
            "side": "buy",
            "quantity": "0.1",
            "venues": [
                {
                    "exchange": "okx",
                    "available_balance": "10000",
                    "bids": [["60000", "2"]],
                    "asks": [["60010", "2"]],
                }
            ],
        }
        res_pro_sor = await client.post(
            "/api/v1/exchanges/smart-route-preview",
            headers={"X-Actor": "pro"},
            json=sor_payload,
        )
        assert res_pro_sor.status_code == 403

        # 3. Elite 套餐：解锁智能路由 & 多模型交叉验证，仍拦 Team 多子账户直连划转
        res_elite_sor = await client.post(
            "/api/v1/exchanges/smart-route-preview",
            headers={"X-Actor": "elite"},
            json=sor_payload,
        )
        assert res_elite_sor.status_code == 200

        res_elite_cv = await client.post(
            "/api/v1/ai-lab/cross-validate",
            headers={"X-Actor": "elite"},
            json={"symbol": "BTC/USDT:USDT", "enabled": True, "market_summary": {"trend": "up"}},
        )
        assert res_elite_cv.status_code == 200

        res_elite_sub = await client.post(
            "/api/v1/vaults",
            headers={"X-Actor": "elite"},
            json={
                "name": "Elite Sub Blocked",
                "scheme_code": "l2_all_weather",
                "preferred_isolation_mode": "exchange_subaccount",
                "initial_principal_usdt": "1000",
            },
        )
        assert res_elite_sub.status_code == 403

        # 4. Team 套餐：解锁交易所子账户直连划转隔离模式
        res_team_sub = await client.post(
            "/api/v1/vaults",
            headers={"X-Actor": "team"},
            json={
                "name": "Team Sub Unlocked",
                "scheme_code": "l2_all_weather",
                "preferred_isolation_mode": "exchange_subaccount",
                "initial_principal_usdt": "1000",
            },
        )
        assert res_team_sub.status_code == 201

        # 5. 管理端 运维路由：普通用户 403；管理员读取 7 所健康度 + 2FA 编辑方案风控 + AI 监控
        res_user_admin = await client.get(
            "/api/admin/v1/ops/exchanges/health",
            headers={"X-Actor": "elite"},
        )
        assert res_user_admin.status_code == 403

        res_health = await client.get(
            "/api/admin/v1/ops/exchanges/health",
            headers={"X-Actor": "admin"},
        )
        assert res_health.status_code == 200
        ex_list = res_health.json()["data"]
        assert len(ex_list) == 7
        assert any(item["exchange"] == "hyperliquid" for item in ex_list)

        totp_code = pyotp.TOTP(totp_secret).now()
        res_scheme_upd = await client.put(
            "/api/admin/v1/ops/schemes/l2_all_weather",
            headers={"X-Actor": "admin", "X-TOTP-Code": totp_code},
            json={
                "max_leverage": "4",
                "daily_loss_limit_pct": "3.5",
                "max_drawdown_limit_pct": "14",
                "min_equity_usdt": "150",
                "enabled_by_default": True,
            },
        )
        assert res_scheme_upd.status_code == 200
        assert Decimal(res_scheme_upd.json()["data"]["max_leverage"]) == Decimal("4")

        res_ai_ops = await client.get(
            "/api/admin/v1/ops/ai-research/overview",
            headers={"X-Actor": "admin"},
        )
        assert res_ai_ops.status_code == 200
        assert res_ai_ops.json()["data"]["auto_live_always_blocked"] is True

    async with sf() as check_sess:
        audits = list((await check_sess.scalars(select(AuditLog))).all())
        assert any(a.action == "earn_scheme_risk.update" for a in audits)

    await engine.dispose()
