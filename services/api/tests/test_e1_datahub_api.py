"""DataHub 2.0 API 集成测试：冷启动导数、健康看板、全景指标、冷归档与 Elite 数据集权益门禁。"""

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
from alphalynx_shared.db.models import Tenant, User
from alphalynx_shared.enums import PlanTier, RoleCode


async def test_e1_datahub_seed_indices_quality_and_plan_entitlement(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e1_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)
    settings = ApiSettings(
        env="development",
        database_url=db_url,
        datahub_parquet_local_dir=str(tmp_path / "cold_archive"),
    )
    cipher = EnvelopeCipher(build_master_key_provider(settings))

    t_id = uuid.uuid4()
    u_id = uuid.uuid4()

    totp_secret = pyotp.random_base32()
    enc_totp = await encrypt_totp_secret(
        cipher, secret=totp_secret, tenant_id=str(t_id), user_id=str(u_id)
    )

    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="E1Org", slug="e1org", plan_tier=PlanTier.FREE.value))
        s.add(
            User(
                id=u_id,
                tenant_id=t_id,
                email="dataadmin@alphalynx.io",
                display_name="DataAdmin",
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
        # 1. 后台一键导入冷启动数据包（强制 TOTP 验证）
        r_no_2fa = await client.post("/api/admin/v1/datahub/seed")
        assert r_no_2fa.status_code == 403

        code = pyotp.TOTP(totp_secret).now()
        r_seed = await client.post("/api/admin/v1/datahub/seed", headers={"X-TOTP-Code": code})
        assert r_seed.status_code == 200
        assert r_seed.json()["data"]["black_swans_inserted"] == 5

        # 2. 公开接口查询采集器健康度（未配 FRED 等付费 Key 明确显示 skipped_no_key）
        r_health = await client.get("/api/v1/datahub/health")
        assert r_health.status_code == 200
        health_map = {h["collector_name"]: h for h in r_health.json()["data"]}
        assert health_map["macro_fred_and_tradfi"]["status"] == "skipped_no_key"

        # 3. 全景合成指标 / 宏观振幅统计 / 5 大黑天鹅 / 已下架谱系查询
        assert len((await client.get("/api/v1/datahub/indices")).json()["data"]) >= 1
        assert len((await client.get("/api/v1/datahub/macro-impacts")).json()["data"]) >= 5
        assert len((await client.get("/api/v1/datahub/black-swans")).json()["data"]) == 5
        lin_res = await client.get("/api/v1/datahub/lineage?status=delisted")
        assert any(r["legacy_symbol"] == "LUNA/USDT" for r in lin_res.json()["data"])

        # 4. 套餐门禁：Free 版访问历史数据集接口被拦截；升级 Elite 后返回清洗数据集与版本
        r_free_ds = await client.get(
            "/api/v1/datahub/datasets/history?exchange=binance&symbol=LUNA/USDT&timeframe=1h"
        )
        assert r_free_ds.status_code == 403

        async with sf() as s, s.begin():
            from sqlalchemy import update

            await s.execute(
                update(Tenant)
                .where(Tenant.id == t_id)
                .values(plan_tier=PlanTier.ELITE.value)
            )

        r_elite_ds = await client.get(
            "/api/v1/datahub/datasets/history?exchange=binance&symbol=LUNA/USDT&timeframe=1h"
        )
        assert r_elite_ds.status_code == 200
        ds_data = r_elite_ds.json()["data"]
        assert ds_data["includes_delisted"] is True
        assert ds_data["count"] == 24

        # 5. 后台冷归档与质量看板
        r_arch = await client.post(
            "/api/admin/v1/datahub/cold-archive",
            json={"cutoff_days": 30},
            headers={"X-TOTP-Code": code},
        )
        assert r_arch.status_code == 200
        assert r_arch.json()["data"]["archived_rows"] >= 1

        r_qual = await client.get("/api/admin/v1/datahub/quality")
        assert r_qual.status_code == 200
        assert len(r_qual.json()["data"]["quality_events"]) >= 1

    await engine.dispose()
