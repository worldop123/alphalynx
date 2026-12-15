"""tests/test_credentials_and_realtime_routes.py — API Key 绑定安全校验与实时令牌接口测试。"""

import base64
import os
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.routes.credentials import InspectedPermission
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.crypto.envelope import ExchangeSecretPayload
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.enums import AccountEnvironment, ExchangeId
from alphalynx_shared.exceptions import ErrorCode
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


async def _setup_sqlite_app(
    tmp_path: Path,
    *,
    can_withdraw: bool = False,
) -> tuple[TestClient, AsyncSession, uuid.UUID, uuid.UUID, object]:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'api_test.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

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
    app = create_app(settings=settings)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()

    async def _fake_inspector(
        _ex: ExchangeId, _env: AccountEnvironment, _payload: ExchangeSecretPayload
    ) -> InspectedPermission:
        return InspectedPermission(
            can_read=True,
            can_trade=True,
            can_withdraw=can_withdraw,
            raw_flags={"read": True, "trade": True, "withdraw": can_withdraw},
        )

    app.state.permission_inspector = _fake_inspector

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(tenant_id=tenant_id, user_id=user_id)

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session

    client = TestClient(app)
    session = session_factory()
    return client, session, tenant_id, user_id, engine


async def test_bind_credential_rejects_withdraw_permission(tmp_path: Path) -> None:
    client, session, _tid, _uid, engine = await _setup_sqlite_app(tmp_path, can_withdraw=True)
    try:
        res = client.post(
            "/api/v1/credentials",
            json={
                "exchange": "binance",
                "environment": "live",
                "label": "Unsafe Key",
                "api_key": "bn_live_key_12345678",
                "api_secret": "bn_live_secret_87654321",
            },
        )
        assert res.status_code == 400
        assert res.json()["code"] == int(ErrorCode.WITHDRAW_PERMISSION_FORBIDDEN)

        listed = client.get("/api/v1/credentials")
        assert listed.status_code == 200
        assert listed.json()["data"] == []
    finally:
        await session.close()
        await engine.dispose()  # type: ignore[attr-defined]


async def test_bind_list_delete_credential_never_exposes_plaintext(tmp_path: Path) -> None:
    client, session, _tid, _uid, engine = await _setup_sqlite_app(tmp_path, can_withdraw=False)
    try:
        raw_key = "okx_demo_key_12345678abcd"
        raw_secret = "okx_demo_secret_never_return_xyz"
        res = client.post(
            "/api/v1/credentials",
            json={
                "exchange": "okx",
                "environment": "demo",
                "label": "我的 OKX 模拟盘",
                "api_key": raw_key,
                "api_secret": raw_secret,
                "passphrase": "demo_passphrase_123",
            },
        )
        assert res.status_code == 201
        body_text = res.text
        assert raw_key not in body_text
        assert raw_secret not in body_text
        assert "demo_passphrase_123" not in body_text

        data = res.json()["data"]
        assert data["masked_api_key"] == "okx_****abcd"
        assert data["is_simulated"] is True
        cred_id = data["id"]

        # 重复绑定同 Key 应被拒绝（409）
        dup = client.post(
            "/api/v1/credentials",
            json={
                "exchange": "okx",
                "environment": "demo",
                "label": "重复",
                "api_key": raw_key,
                "api_secret": raw_secret,
                "passphrase": "demo_passphrase_123",
            },
        )
        assert dup.status_code == 409
        assert dup.json()["code"] == int(ErrorCode.CONFLICT)

        # 删除凭证
        deleted = client.delete(f"/api/v1/credentials/{cred_id}")
        assert deleted.status_code == 200
        assert deleted.json()["data"]["deleted_id"] == cred_id
    finally:
        await session.close()
        await engine.dispose()  # type: ignore[attr-defined]


async def test_realtime_token_blocks_cross_tenant_channel(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rt_test.db'}"
    jwt_secret = "test_jwt_secret_key_at_least_32_bytes_ok"
    settings = ApiSettings(
        env="development",
        database_url=db_url,
        jwt_secret_key=jwt_secret,  # type: ignore[arg-type]
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    uid = str(uuid.uuid4())
    tid = str(uuid.uuid4())
    bearer = sign_hs256_jwt(
        {"sub": uid, "tenant_id": tid, "exp": int(time.time()) + 300},
        jwt_secret,
    )
    headers = {"Authorization": f"Bearer {bearer}"}

    ok_res = client.post(
        "/api/v1/realtime/token",
        headers=headers,
        json={
            "channels": [
                "public:ticker.okx.BTC-USDT-USDT",
                f"user:{uid}",
                "radar:opportunities",
            ]
        },
    )
    assert ok_res.status_code == 200
    rt_data = ok_res.json()["data"]
    assert rt_data["connection_token"]
    assert f"user:{uid}" in rt_data["subscription_tokens"]

    other_uid = str(uuid.uuid4())
    forbidden_res = client.post(
        "/api/v1/realtime/token",
        headers=headers,
        json={"channels": [f"user:{other_uid}"]},
    )
    assert forbidden_res.status_code == 403
    assert forbidden_res.json()["code"] == int(ErrorCode.FORBIDDEN)
