"""services/api/tests/test_exchange_accounts_routes.py — 交易所账户绑定路由测试。"""

import base64
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.routes.exchange_accounts import AccountPermissionCheck
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.crypto.kms import EnvMasterKeyProvider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeAccount
from alphalynx_shared.enums import AccountEnvironment, ExchangeId
from alphalynx_shared.exceptions import ErrorCode
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _setup_accounts_app(
    tmp_path: Path,
    *,
    withdraw: bool = False,
) -> tuple[TestClient, AsyncSession, uuid.UUID, uuid.UUID, object, str]:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'exchange_accounts_test.db'}"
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
        platform_egress_ips=["203.0.113.10", "203.0.113.11"],
    )
    app = create_app(settings=settings)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()

    async def _fake_checker(
        _ex: ExchangeId, _env: AccountEnvironment, _payload: ExchangeSecretPayload
    ) -> AccountPermissionCheck:
        return AccountPermissionCheck(
            read=True,
            trade=True,
            withdraw=withdraw,
            ip_restricted=False,
        )

    app.state.account_permission_checker = _fake_checker

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(tenant_id=tenant_id, user_id=user_id)

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session
    return TestClient(app), session_factory(), tenant_id, user_id, engine, master_b64


async def test_exchange_account_bind_encrypt_mask_and_egress_ips(tmp_path: Path) -> None:
    client, session, tid, uid, engine, master_b64 = await _setup_accounts_app(tmp_path)
    try:
        raw_key = "okx_abcd_key_value_wxyz"
        raw_secret = "okx_super_secret_987654"
        raw_pass = "okx_pass_4321"
        res = client.post(
            "/api/v1/exchange-accounts",
            json={
                "exchange": "okx",
                "env": "demo",
                "label": "OKX Demo Account",
                "api_key": raw_key,
                "api_secret": raw_secret,
                "passphrase": raw_pass,
            },
        )
        assert res.status_code == 201
        data = res.json()["data"]
        assert data["account"]["masked_api_key"] == "okx_****wxyz"
        assert data["account"]["is_simulated"] is True
        assert data["platform_egress_ips"] == ["203.0.113.10", "203.0.113.11"]
        assert "203.0.113.10" in data["ip_whitelist_guide"]
        assert raw_secret not in json.dumps(data)

        # 验证数据库内无明文，且仅由信封密文构成
        record = await session.scalar(select(ExchangeAccount).where(ExchangeAccount.user_id == uid))
        assert record is not None
        assert raw_key not in json.dumps(record.encrypted_key)
        assert raw_secret not in json.dumps(record.encrypted_secret)

        # 校验分字段加密可被 engine 同源密钥正确解封
        cipher = EnvelopeCipher(EnvMasterKeyProvider(master_b64))
        aad = build_credential_aad(
            tenant_id=str(tid),
            user_id=str(uid),
            credential_id=str(record.id),
        )
        from alphalynx_shared.crypto.envelope import EncryptedAccountSecrets, EncryptedFieldBlob

        decrypted = await cipher.decrypt_account_fields(
            EncryptedAccountSecrets(
                version=1,
                key_id=record.key_id,
                dek_nonce_b64=record.dek_nonce_b64,
                encrypted_dek_b64=record.encrypted_dek_b64,
                encrypted_key=EncryptedFieldBlob(**record.encrypted_key),
                encrypted_secret=EncryptedFieldBlob(**record.encrypted_secret),
                encrypted_passphrase=(
                    EncryptedFieldBlob(**record.encrypted_passphrase)
                    if record.encrypted_passphrase
                    else None
                ),
            ),
            aad=aad,
        )
        assert decrypted.api_key == raw_key
        assert decrypted.api_secret == raw_secret
        assert decrypted.passphrase == raw_pass

        listed = client.get("/api/v1/exchange-accounts")
        assert listed.status_code == 200
        assert len(listed.json()["data"]) == 1
        assert listed.json()["data"][0]["masked_api_key"] == "okx_****wxyz"

        deleted = client.delete(f"/api/v1/exchange-accounts/{record.id}")
        assert deleted.status_code == 200
        assert client.get("/api/v1/exchange-accounts").json()["data"] == []
    finally:
        await session.close()
        await engine.dispose()  # type: ignore[attr-defined]


async def test_exchange_account_rejects_withdraw_and_shadow(tmp_path: Path) -> None:
    client, session, _tid, _uid, engine, _ = await _setup_accounts_app(tmp_path, withdraw=True)
    try:
        res = client.post(
            "/api/v1/exchange-accounts",
            json={
                "exchange": "binance",
                "env": "live",
                "label": "Withdraw Enabled",
                "api_key": "bn_withdraw_12345678",
                "api_secret": "bn_secret_87654321",
            },
        )
        assert res.status_code == 400
        assert res.json()["code"] == int(ErrorCode.WITHDRAW_PERMISSION_FORBIDDEN)

        shadow_res = client.post(
            "/api/v1/exchange-accounts",
            json={
                "exchange": "okx",
                "env": "shadow",
                "label": "Shadow Invalid",
                "api_key": "okx_shadow_12345678",
                "api_secret": "okx_secret_87654321",
            },
        )
        assert shadow_res.status_code == 422
    finally:
        await session.close()
        await engine.dispose()  # type: ignore[attr-defined]
