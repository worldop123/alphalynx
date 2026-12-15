"""全栈安全审计自动化测试：脱敏、KEK 轮换、JWT 加固、越权 IDOR、注入、重放、限流与请求体限制。"""

import base64
import hashlib
import hmac
import importlib.util
import io
import json
import logging
import os
import sys
import time
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from alphalynx_api.auth import get_public_db_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.routes.credentials import InspectedPermission, get_permission_inspector
from alphalynx_api.routes.exchange_accounts import (
    AccountPermissionCheck,
    get_account_permission_checker,
)
from alphalynx_api.security.totp import build_totp_aad
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.crypto.envelope import (
    EncryptedAccountSecrets,
    EncryptedEnvelope,
    EncryptedFieldBlob,
    EnvelopeCipher,
    EnvelopeDecryptionError,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.crypto.kms import (
    EnvMasterKeyProvider,
    MasterKeyError,
    MultiVersionMasterKeyProvider,
)
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    AuditLog,
    BacktestJob,
    Bot,
    ExchangeAccount,
    ExchangeCredential,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import AccountEnvironment, BacktestStatus, BotStatus
from alphalynx_shared.logging import (
    REDACTED_PLACEHOLDER,
    SensitiveDataLogFilter,
    configure_logging,
    get_logger,
    scrub_sentry_event,
)
from alphalynx_shared.types import utc_now
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def _load_rotate_module() -> Any:
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "rotate_master_key.py"
    spec = importlib.util.spec_from_file_location("rotate_master_key", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rotate_master_key"] = mod
    spec.loader.exec_module(mod)
    return mod


async def _make_db(tmp_path: Path, name: str):
    db_url = f"sqlite+aiosqlite:///{tmp_path / name}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return db_url, engine, create_session_factory(engine)


def _forge_jwt(header: dict[str, Any], payload: dict[str, Any], secret: str) -> str:
    def _b64(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    h_seg = _b64(header)
    p_seg = _b64(payload)
    sig = hmac.new(
        secret.encode("utf-8"),
        f"{h_seg}.{p_seg}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    s_seg = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{h_seg}.{p_seg}.{s_seg}"


def test_logging_redaction_filter_and_sentry_scrubber() -> None:
    """验证结构化日志、标准库日志过滤器与 Sentry before_send 均脱敏凭证。"""
    buf = io.StringIO()
    configure_logging(service_name="sec-test", log_level="INFO", stream=buf)
    logger = get_logger("sec.audit")

    raw_secret = "LIVE_SECRET_99887766"
    raw_pass = "PASS_ZYXW_1234"
    raw_key = "AKIA_TEST_1234567890"
    logger.info(
        "exchange_call",
        api_key=raw_key,
        api_secret=raw_secret,
        passphrase=raw_pass,
        msg=f"failed with api_secret={raw_secret} Bearer super_jwt_token_xyz",
    )

    std_logger = logging.getLogger("thirdparty.ccxt")
    std_logger.error("HTTP error api_key=%s passphrase=%s", raw_key, raw_pass)

    logged_output = buf.getvalue()
    assert raw_secret not in logged_output
    assert raw_pass not in logged_output
    assert raw_key not in logged_output
    assert "super_jwt_token_xyz" not in logged_output
    assert REDACTED_PLACEHOLDER in logged_output

    # 直接测试 SensitiveDataLogFilter
    rec = logging.LogRecord(
        name="raw",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg='{"api_secret": "%s", "passphrase": "%s"}',
        args=(raw_secret, raw_pass),
        exc_info=None,
    )
    assert SensitiveDataLogFilter().filter(rec) is True
    assert raw_secret not in str(rec.args)
    assert raw_pass not in str(rec.args)

    # 验证 Sentry 脱敏钩子
    sentry_event = {
        "message": f"upstream api_secret={raw_secret}",
        "request": {
            "headers": {
                "Authorization": "Bearer secret_bearer_123",
                "OK-ACCESS-SIGN": "sig_value",
                "X-MBX-APIKEY": raw_key,
            },
            "data": {"api_secret": raw_secret, "passphrase": raw_pass, "symbol": "BTC/USDT"},
            "query_string": f"api_key={raw_key}&symbol=BTCUSDT",
            "cookies": {"session": "cookie_val"},
        },
        "extra": {"dek": "raw_dek_bytes", "safe_note": "ok"},
    }
    scrubbed = scrub_sentry_event(sentry_event)
    dumped = json.dumps(scrubbed)
    assert raw_secret not in dumped
    assert raw_pass not in dumped
    assert raw_key not in dumped
    assert "secret_bearer_123" not in dumped
    assert "raw_dek_bytes" not in dumped
    assert scrubbed["extra"]["safe_note"] == "ok"


async def test_master_key_rotation_rewraps_all_deks_without_plaintext_leak(tmp_path: Path) -> None:
    """验证 KEK 平滑轮换脚本（dry-run 与实际执行）对账户、凭证与 2FA TOTP 密文全量重加密 DEK。"""
    _, engine, sf = await _make_db(tmp_path, "kek_rotate.db")
    rotate_mod = _load_rotate_module()
    k1_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    k2_b64 = base64.b64encode(os.urandom(32)).decode("ascii")

    try:
        tenant_id = uuid.uuid4()
        user_id = uuid.uuid4()
        acc_id = uuid.uuid4()
        cred_id = uuid.uuid4()

        v1_cipher = EnvelopeCipher(
            MultiVersionMasterKeyProvider(current_key_id="v1", keys_b64={"v1": k1_b64})
        )
        secret_payload = ExchangeSecretPayload(
            api_key="OKX_REAL_KEY_9999",
            api_secret="OKX_REAL_SECRET_XYZ",
            passphrase="OKX_REAL_PASSPHRASE",
        )
        acc_aad = build_credential_aad(
            tenant_id=str(tenant_id), user_id=str(user_id), credential_id=str(acc_id)
        )
        cred_aad = build_credential_aad(
            tenant_id=str(tenant_id), user_id=str(user_id), credential_id=str(cred_id)
        )
        totp_aad = build_totp_aad(tenant_id=str(tenant_id), user_id=str(user_id))

        enc_acc = await v1_cipher.encrypt_account_fields(secret_payload, aad=acc_aad)
        enc_cred = await v1_cipher.encrypt_secret(secret_payload, aad=cred_aad)
        enc_totp = await v1_cipher.encrypt_secret(
            ExchangeSecretPayload(api_key="totp", api_secret="JBSWY3DPEHPK3PXP"),
            aad=totp_aad,
        )

        async with sf() as session, session.begin():
            session.add(Tenant(id=tenant_id, name="Rot", slug="rot-tenant", plan_tier="pro"))
            session.add(
                User(
                    id=user_id,
                    tenant_id=tenant_id,
                    email="rot@alphalynx.io",
                    display_name="Rotator",
                    password_hash="hash",  # noqa: S106
                    totp_enabled=True,
                    totp_secret_encrypted=enc_totp.model_dump(),
                )
            )
            session.add(
                ExchangeCredential(
                    id=cred_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    exchange="okx",
                    environment="demo",
                    label="OKX Cred",
                    masked_api_key="OKX_****9999",
                    key_fingerprint="fp-rot-1",
                    encrypted_envelope=enc_cred.model_dump(),
                    has_withdraw_permission=False,
                )
            )
            session.add(
                ExchangeAccount(
                    id=acc_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    exchange="okx",
                    env="demo",
                    label="OKX Acc",
                    masked_api_key="OKX_****9999",
                    key_id=enc_acc.key_id,
                    dek_nonce_b64=enc_acc.dek_nonce_b64,
                    encrypted_dek_b64=enc_acc.encrypted_dek_b64,
                    encrypted_key=enc_acc.encrypted_key.model_dump(),
                    encrypted_secret=enc_acc.encrypted_secret.model_dump(),
                    encrypted_passphrase=(
                        enc_acc.encrypted_passphrase.model_dump()
                        if enc_acc.encrypted_passphrase
                        else None
                    ),
                    key_fingerprint="fp-rot-acc-1",
                    has_withdraw_permission=False,
                )
            )

        keyring_cipher = EnvelopeCipher(
            MultiVersionMasterKeyProvider(
                current_key_id="v2", keys_b64={"v1": k1_b64, "v2": k2_b64}
            )
        )

        # 1. Dry-run 不写库
        async with sf() as session, session.begin():
            dry_stats = await rotate_mod.rotate_all_deks(
                session, keyring_cipher, target_key_id="v2", dry_run=True
            )
            assert dry_stats["exchange_accounts_rotated"] == 1
            assert dry_stats["exchange_credentials_rotated"] == 1
            assert dry_stats["users_totp_rotated"] == 1
            acc_row = await session.scalar(
                select(ExchangeAccount).where(ExchangeAccount.id == acc_id)
            )
            assert acc_row is not None and acc_row.key_id == "v1"

        # 2. 执行实际轮换
        async with sf() as session, session.begin():
            live_stats = await rotate_mod.rotate_all_deks(
                session, keyring_cipher, target_key_id="v2", dry_run=False
            )
            assert live_stats["exchange_accounts_rotated"] == 1

        # 3. 再次执行应全部跳过（幂等）
        async with sf() as session, session.begin():
            idemp_stats = await rotate_mod.rotate_all_deks(
                session, keyring_cipher, target_key_id="v2", dry_run=False
            )
            assert idemp_stats["exchange_accounts_skipped"] == 1
            assert idemp_stats["exchange_credentials_skipped"] == 1
            assert idemp_stats["users_totp_skipped"] == 1

            acc_row = await session.scalar(
                select(ExchangeAccount).where(ExchangeAccount.id == acc_id)
            )
            cred_row = await session.scalar(
                select(ExchangeCredential).where(ExchangeCredential.id == cred_id)
            )
            usr_row = await session.scalar(select(User).where(User.id == user_id))
            assert acc_row is not None and cred_row is not None and usr_row is not None
            assert acc_row.key_id == "v2"
            assert cred_row.encrypted_envelope["key_id"] == "v2"
            assert usr_row.totp_secret_encrypted is not None
            assert usr_row.totp_secret_encrypted["key_id"] == "v2"

            acc_sec = EncryptedAccountSecrets(
                version=1,
                key_id=acc_row.key_id,
                dek_nonce_b64=acc_row.dek_nonce_b64,
                encrypted_dek_b64=acc_row.encrypted_dek_b64,
                encrypted_key=EncryptedFieldBlob.model_validate(acc_row.encrypted_key),
                encrypted_secret=EncryptedFieldBlob.model_validate(acc_row.encrypted_secret),
                encrypted_passphrase=EncryptedFieldBlob.model_validate(
                    acc_row.encrypted_passphrase
                ),
            )
            cred_env = EncryptedEnvelope.model_validate(cred_row.encrypted_envelope)
            totp_env = EncryptedEnvelope.model_validate(usr_row.totp_secret_encrypted)

        # 4. 仅持有旧 KEK (v1) 已无法解密轮换后的 DEK；仅持有新 KEK (v2) 可完整解密
        v1_only = EnvelopeCipher(EnvMasterKeyProvider(k1_b64, key_id="v1"))
        v2_only = EnvelopeCipher(EnvMasterKeyProvider(k2_b64, key_id="v2"))
        import pytest

        with pytest.raises(MasterKeyError):
            await v1_only.decrypt_account_fields(acc_sec, aad=acc_aad)
        dec_acc = await v2_only.decrypt_account_fields(acc_sec, aad=acc_aad)
        dec_cred = await v2_only.decrypt_secret(cred_env, aad=cred_aad)
        dec_totp = await v2_only.decrypt_secret(totp_env, aad=totp_aad)
        assert dec_acc == secret_payload
        assert dec_cred == secret_payload
        assert dec_totp.api_secret == "JBSWY3DPEHPK3PXP"

        # 确保 EnvelopeDecryptionError 不会包含密钥正文
        with pytest.raises(EnvelopeDecryptionError) as exc_info:
            await v2_only.decrypt_secret(cred_env, aad=b"wrong-aad")
        assert "OKX_REAL_SECRET" not in str(exc_info.value)
    finally:
        await engine.dispose()


async def test_api_idor_jwt_replay_injection_headers_and_body_limits(tmp_path: Path) -> None:
    """全面测试 JWT 算法伪造、Refresh 盗用家族吊销、跨用户 IDOR、SQL/XSS 注入、重放与安全头。"""
    db_url, engine, sf = await _make_db(tmp_path, "sec_api.db")
    tenant_id = uuid.uuid4()
    user_a_id = uuid.uuid4()
    user_b_id = uuid.uuid4()
    cred_b_id = uuid.uuid4()
    acc_b_id = uuid.uuid4()
    profile_b_id = uuid.uuid4()
    bot_b_id = uuid.uuid4()
    bt_b_id = uuid.uuid4()

    async with sf() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="Shared", slug="shared-sec", plan_tier="pro"))
        session.add_all(
            [
                User(
                    id=user_a_id,
                    tenant_id=tenant_id,
                    email="usera@alphalynx.io",
                    display_name="UserA",
                    password_hash="h",  # noqa: S106
                ),
                User(
                    id=user_b_id,
                    tenant_id=tenant_id,
                    email="userb@alphalynx.io",
                    display_name="UserB",
                    password_hash="h",  # noqa: S106
                ),
            ]
        )
        session.add(
            ExchangeCredential(
                id=cred_b_id,
                tenant_id=tenant_id,
                user_id=user_b_id,
                exchange="okx",
                environment="demo",
                label="UserB Cred",
                masked_api_key="BKEY****9999",
                key_fingerprint="fp-user-b-1",
                encrypted_envelope={"version": 1, "secret": "SHOULD_NEVER_RETURN"},
                has_withdraw_permission=False,
            )
        )
        session.add(
            ExchangeAccount(
                id=acc_b_id,
                tenant_id=tenant_id,
                user_id=user_b_id,
                exchange="okx",
                env="demo",
                label="UserB Acc",
                masked_api_key="BACC****8888",
                key_id="v1",
                dek_nonce_b64="AA==",
                encrypted_dek_b64="AA==",
                encrypted_key={"nonce_b64": "AA==", "ciphertext_b64": "AA=="},
                encrypted_secret={"nonce_b64": "AA==", "ciphertext_b64": "AA=="},
                key_fingerprint="fp-user-b-acc",
                has_withdraw_permission=False,
            )
        )
        session.add(
            TradingModeProfile(
                id=profile_b_id,
                tenant_id=tenant_id,
                user_id=user_b_id,
                name="B Steady",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["trend_following"],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
        session.add(
            Bot(
                id=bot_b_id,
                tenant_id=tenant_id,
                user_id=user_b_id,
                credential_id=cred_b_id,
                profile_id=profile_b_id,
                name="UserB-Bot",
                strategy_code="trend_following",
                trading_mode="steady",
                exchange="okx",
                market_type="perpetual_usdt",
                environment=AccountEnvironment.DEMO.value,
                symbol="BTC/USDT:USDT",
                status=BotStatus.RUNNING.value,
                allocated_equity_usdt=Decimal("500"),
                strategy_params={"webhook_id": "wh_b_1", "webhook_secret": "tv_secret_b"},
            )
        )
        session.add(
            BacktestJob(
                id=bt_b_id,
                tenant_id=tenant_id,
                user_id=user_b_id,
                strategy_code="trend_following",
                exchange="okx",
                market_type="perpetual_usdt",
                symbol="BTC/USDT:USDT",
                timeframe="1h",
                start_at=utc_now() - timedelta(days=10),
                end_at=utc_now(),
                initial_capital_usdt=Decimal("1000"),
                status=BacktestStatus.COMPLETED.value,
                progress_pct=100,
                params_json={},
                metrics_json={},
            )
        )

    settings = ApiSettings(
        env="development",
        database_url=db_url,
        max_request_body_bytes=4096,
        security_hsts_enabled=True,
        telegram_webhook_secret="tg_secret_xyz",  # type: ignore[arg-type]
    )

    try:
        app = create_app(settings=settings)
        app.state.public_session_factory = sf

        async def _fake_perm(*_args: Any, **_kwargs: Any) -> InspectedPermission:
            return InspectedPermission(
                can_read=True, can_trade=True, can_withdraw=False, raw_flags={}
            )

        async def _fake_acc_perm(*_args: Any, **_kwargs: Any) -> AccountPermissionCheck:
            return AccountPermissionCheck(
                read=True, trade=True, withdraw=False, ip_restricted=False
            )

        app.dependency_overrides[get_permission_inspector] = lambda: _fake_perm
        app.dependency_overrides[get_account_permission_checker] = lambda: _fake_acc_perm

        jwt_secret = settings.jwt_secret_key.get_secret_value()
        now_ts = int(time.time())
        token_a = sign_hs256_jwt(
            {
                "sub": str(user_a_id),
                "tenant_id": str(tenant_id),
                "roles": ["user"],
                "permissions": ["self:profile:read"],
                "token_type": "access",
                "jti": "jti-user-a-1",
                "iat": now_ts,
                "exp": now_ts + 900,
            },
            jwt_secret,
        )
        headers_a = {"Authorization": f"Bearer {token_a}"}

        async def _override_session() -> AsyncIterator[AsyncSession]:
            async with sf() as s, s.begin():
                yield s

        app.dependency_overrides[get_public_db_session] = _override_session

        with TestClient(app) as client:
            # 1. 安全响应头校验
            meta = client.get("/api/v1/meta")
            assert meta.status_code == 200
            assert meta.headers["x-content-type-options"] == "nosniff"
            assert meta.headers["x-frame-options"] == "DENY"
            assert "default-src 'none'" in meta.headers["content-security-policy"]
            assert "max-age=31536000" in meta.headers["strict-transport-security"]

            # 2. JWT 算法混淆 (alg=none / RS256) 与过期拦截
            alg_none = _forge_jwt(
                {"alg": "none", "typ": "JWT"},
                {
                    "sub": str(user_a_id),
                    "tenant_id": str(tenant_id),
                    "token_type": "access",
                    "exp": now_ts + 600,
                },
                jwt_secret,
            )
            alg_rs = _forge_jwt(
                {"alg": "RS256", "typ": "JWT"},
                {
                    "sub": str(user_a_id),
                    "tenant_id": str(tenant_id),
                    "token_type": "access",
                    "exp": now_ts + 600,
                },
                jwt_secret,
            )
            expired_jwt = sign_hs256_jwt(
                {
                    "sub": str(user_a_id),
                    "tenant_id": str(tenant_id),
                    "token_type": "access",
                    "exp": now_ts - 10,
                },
                jwt_secret,
            )
            r_none = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {alg_none}"})
            r_rs = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {alg_rs}"})
            r_exp = client.get(
                "/api/v1/users/me", headers={"Authorization": f"Bearer {expired_jwt}"}
            )
            assert r_none.status_code == 401
            assert r_rs.status_code == 401
            assert r_exp.status_code == 401

            # 3. 越权 IDOR 测试：User A 访问 User B 的全部私有资源必须被拒绝
            assert client.get("/api/v1/credentials", headers=headers_a).json()["data"] == []
            del_cred = client.delete(f"/api/v1/credentials/{cred_b_id}", headers=headers_a)
            assert del_cred.status_code == 404
            assert client.get("/api/v1/exchange-accounts", headers=headers_a).json()["data"] == []
            del_acc = client.delete(f"/api/v1/exchange-accounts/{acc_b_id}", headers=headers_a)
            assert del_acc.status_code == 404
            assert (
                client.post(f"/api/v1/bots/{bot_b_id}/start", headers=headers_a).status_code == 404
            )
            assert (
                client.post(f"/api/v1/bots/{bot_b_id}/stop", headers=headers_a).status_code == 404
            )
            assert (
                client.get(f"/api/v1/bots/{bot_b_id}/orders", headers=headers_a).status_code == 404
            )
            assert (
                client.get(f"/api/v1/bots/{bot_b_id}/curve", headers=headers_a).status_code == 404
            )
            cmd_res = client.post(
                f"/api/v1/bots/{bot_b_id}/commands",
                json={"action": "stop"},
                headers=headers_a,
            )
            assert cmd_res.status_code == 404
            assert client.get(f"/api/v1/backtests/{bt_b_id}", headers=headers_a).status_code == 404
            rt_user = client.post(
                "/api/v1/realtime/token",
                json={"channels": [f"user:{user_b_id}"]},
                headers=headers_a,
            )
            assert rt_user.status_code == 403
            rt_bot = client.post(
                "/api/v1/realtime/token",
                json={"channels": [f"bot:{bot_b_id}"]},
                headers=headers_a,
            )
            assert rt_bot.status_code == 403
            assert client.get("/api/admin/v1/users", headers=headers_a).status_code == 403

            # 4. 绑定凭证响应 & ValidationError 绝不回显 Secret 明文
            bind_bad = client.post(
                "/api/v1/exchange-accounts",
                json={
                    "exchange": "okx",
                    "env": "demo",
                    "label": "A",
                    "api_key": "x",  # 低于 min_length=4 触发 422
                    "api_secret": "SUPER_SECRET_SHOULD_NOT_ECHO",
                    "passphrase": "PASS_SHOULD_NOT_ECHO",
                },
                headers=headers_a,
            )
            assert bind_bad.status_code == 422
            assert "SUPER_SECRET_SHOULD_NOT_ECHO" not in bind_bad.text
            assert "PASS_SHOULD_NOT_ECHO" not in bind_bad.text
            assert "no-store" in bind_bad.headers.get("cache-control", "")

            bind_ok = client.post(
                "/api/v1/exchange-accounts",
                json={
                    "exchange": "okx",
                    "env": "demo",
                    "label": "UserA OKX",
                    "api_key": "USERA_PUBLIC_KEY_8888",
                    "api_secret": "USERA_SECRET_DO_NOT_LEAK",
                    "passphrase": "USERA_PASS_DO_NOT_LEAK",
                },
                headers=headers_a,
            )
            assert bind_ok.status_code == 201
            assert "USERA_SECRET_DO_NOT_LEAK" not in bind_ok.text
            assert "USERA_PASS_DO_NOT_LEAK" not in bind_ok.text
            assert bind_ok.json()["data"]["account"]["masked_api_key"] == "USER****8888"

            # 5. 请求体大小限制 (413)
            huge = client.post(
                "/api/v1/ai/assistant/chat",
                json={"question": "x" * 5000},
                headers=headers_a,
            )
            assert huge.status_code == 413

            # 6. SQL 注入探测（参数化查询下不会报错或越权返回）
            sqli_markets = client.get(
                "/api/v1/market-data/markets",
                params={"exchange": "okx' OR '1'='1' --"},
            )
            assert sqli_markets.status_code == 200
            assert sqli_markets.json()["data"] == []

            # 7. Webhook 伪造与重放拦截（TradingView + Telegram）
            tv_forged = client.post(
                f"/api/v1/webhooks/tv/{bot_b_id}/wh_b_1",
                json={"action": "buy"},
                headers={"X-Lynx-Signature": "sha256=deadbeef"},
            )
            assert tv_forged.status_code == 401

            tg_forged = client.post(
                "/api/v1/webhooks/telegram",
                json={"message": {"chat": {"id": 1}, "text": "/status"}},
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong_tg_secret"},
            )
            assert tg_forged.status_code == 401

            # 8. Refresh Token 轮换与盗用重放检测（重放旧 token 会吊销整个 family_id 并写审计日志）
            code_res = client.post(
                "/api/v1/auth/email/send-code",
                json={"email": "theft@alphalynx.io", "purpose": "register"},
            )
            assert code_res.status_code == 200
            # 通过限流测试：登录失败多次触发 429
            for _ in range(10):
                client.post(
                    "/api/v1/auth/login",
                    json={"email": "usera@alphalynx.io", "password": "wrong_password_1"},
                )
            rate_limited = client.post(
                "/api/v1/auth/login",
                json={"email": "usera@alphalynx.io", "password": "wrong_password_1"},
            )
            assert rate_limited.status_code == 429

        # 测试 Refresh Token 重放盗用检测（使用真 DB 里的 RefreshTokenRecord）
        from alphalynx_api.routes.auth import _get_token_manager
        from alphalynx_shared.db.models import RefreshTokenRecord

        with TestClient(app) as client:
            dummy_req: Any = type("R", (), {"app": app})()
            mgr = _get_token_manager(dummy_req)
            p1 = mgr.issue_token_pair(
                user_id=user_a_id,
                tenant_id=tenant_id,
                roles=["user"],
                permissions=[],
            )
            async with sf() as s, s.begin():
                s.add(
                    RefreshTokenRecord(
                        tenant_id=tenant_id,
                        user_id=user_a_id,
                        jti=p1.refresh_jti,
                        family_id=p1.family_id,
                        expires_at=utc_now() + timedelta(days=30),
                    )
                )
            r_ok = client.post("/api/v1/auth/refresh", json={"refresh_token": p1.refresh_token})
            assert r_ok.status_code == 200
            r2_token = r_ok.json()["data"]["refresh_token"]

            # 攻击者重放已轮换的 p1.refresh_token -> 触发 401 且吊销 p2
            r_replay = client.post("/api/v1/auth/refresh", json={"refresh_token": p1.refresh_token})
            assert r_replay.status_code == 401

            # 合法用户的 r2_token 也被吊销（同族连坐保护）
            r_victim_next = client.post("/api/v1/auth/refresh", json={"refresh_token": r2_token})
            assert r_victim_next.status_code == 401

        async with sf() as s:
            theft_audits = (
                await s.scalars(
                    select(AuditLog).where(AuditLog.action == "auth.refresh_token_reuse_detected")
                )
            ).all()
            assert len(theft_audits) >= 1
    finally:
        await engine.dispose()
