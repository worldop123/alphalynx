"""tests/test_user_tenant_auth_rbac.py — 用户体系、Argon2、JWT轮换、2FA、OAuth与RBAC测试。"""

import base64
import os
import time
import uuid
from pathlib import Path
from typing import Any

import pyotp
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.rate_limit import RedisSlidingWindowBackend
from alphalynx_api.security.oauth import GoogleUserProfile
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.enums import DEFAULT_ROLE_PERMISSIONS, RoleCode
from alphalynx_shared.exceptions import ErrorCode
from fastapi.testclient import TestClient


class _CapturingEmailSender:
    """记录验证码与异地登录告警邮件发送记录。"""

    def __init__(self) -> None:
        self.codes: dict[tuple[str, str], str] = {}
        self.anomalous_alerts: list[tuple[str, str, str]] = []

    async def send_verification_code(self, *, to_email: str, code: str, purpose: str) -> None:
        self.codes[(purpose, to_email)] = code

    async def send_anomalous_login_alert(
        self, *, to_email: str, ip_address: str, geo_country: str
    ) -> None:
        self.anomalous_alerts.append((to_email, ip_address, geo_country))


class _FakeGoogleOAuth:
    def build_authorize_url(self, *, state: str) -> str:
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}"

    async def exchange_code(self, *, code: str) -> GoogleUserProfile:
        return GoogleUserProfile(
            sub=f"google-sub-{code}",
            email="oauth.trader@alphalynx.io",
            email_verified=True,
            display_name="OAuth Trader",
            avatar_url="https://example.com/avatar.png",
        )


async def _build_test_app(
    tmp_path: Path,
    *,
    max_failed: int = 5,
) -> tuple[TestClient, _CapturingEmailSender, ApiSettings, object]:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'auth_test.db'}"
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
        key_fingerprint_pepper="test_fingerprint_pepper_at_least_32_bytes",  # type: ignore[arg-type]
        login_max_failed_attempts=max_failed,
        login_lockout_minutes=15,
    )
    app = create_app(settings=settings)
    email_sender = _CapturingEmailSender()
    app.state.public_session_factory = session_factory
    app.state.email_sender = email_sender
    app.state.google_oauth = _FakeGoogleOAuth()
    return TestClient(app), email_sender, settings, engine


def _register_user(
    client: TestClient,
    sender: _CapturingEmailSender,
    *,
    email: str,
    password: str | None = None,
    display_name: str = "Trader",
    invite_code: str | None = None,
    ip: str = "10.0.0.1",
) -> dict[str, Any]:
    raw_pwd = password or "StrongPass#2026"
    otp_res = client.post(
        "/api/v1/auth/email/send-code",
        headers={"X-Forwarded-For": ip},
        json={"email": email, "purpose": "register"},
    )
    assert otp_res.status_code == 200
    code = sender.codes[("register", email.lower())]

    payload: dict[str, Any] = {
        "email": email,
        "password": raw_pwd,
        "display_name": display_name,
        "verification_code": code,
        "terms_accepted": True,
        "terms_version": "2026.1",
        "privacy_accepted": True,
        "privacy_version": "2026.1",
        "risk_disclosure_accepted": True,
        "risk_disclosure_version": "2026.1",
    }
    if invite_code is not None:
        payload["invite_code"] = invite_code

    res = client.post("/api/v1/auth/register", headers={"X-Forwarded-For": ip}, json=payload)
    assert res.status_code == 201, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def test_register_requires_legal_consents_and_builds_invitation_tree(
    tmp_path: Path,
) -> None:
    client, sender, _settings, engine = await _build_test_app(tmp_path)
    try:
        client.post(
            "/api/v1/auth/email/send-code",
            headers={"X-Forwarded-For": "1.1.1.1"},
            json={"email": "bad@alphalynx.io", "purpose": "register"},
        )
        bad_code = sender.codes[("register", "bad@alphalynx.io")]
        bad_res = client.post(
            "/api/v1/auth/register",
            headers={"X-Forwarded-For": "1.1.1.1"},
            json={
                "email": "bad@alphalynx.io",
                "password": "StrongPass#2026",
                "display_name": "NoConsent",
                "verification_code": bad_code,
                "terms_accepted": True,
                "terms_version": "2026.1",
                "privacy_accepted": True,
                "privacy_version": "2026.1",
                "risk_disclosure_accepted": False,
                "risk_disclosure_version": "2026.1",
            },
        )
        assert bad_res.status_code == 422

        # 注册 A -> 邀请 B -> 邀请 C，验证多级邀请链
        user_a = _register_user(client, sender, email="a@alphalynx.io", ip="1.1.1.2")
        user_b = _register_user(
            client,
            sender,
            email="b@alphalynx.io",
            invite_code=user_a["invite_code"],
            ip="1.1.1.3",
        )
        user_c = _register_user(
            client,
            sender,
            email="c@alphalynx.io",
            invite_code=user_b["invite_code"],
            ip="1.1.1.4",
        )

        login_b = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "1.1.1.3"},
            json={"email": "b@alphalynx.io", "password": "StrongPass#2026"},
        )
        assert login_b.status_code == 200
        token_b = login_b.json()["data"]["access_token"]

        inv_res = client.get(
            "/api/v1/invitations/me",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert inv_res.status_code == 200
        inv_data = inv_res.json()["data"]
        assert inv_data["inviter_user_id"] == user_a["user_id"]
        assert len(inv_data["invites"]) == 1
        assert inv_data["invites"][0]["invitee_user_id"] == user_c["user_id"]
        assert inv_data["invites"][0]["parent_chain"] == [
            user_b["user_id"],
            user_a["user_id"],
        ]

        me_res = client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert me_res.status_code == 200
        assert me_res.json()["data"]["consents"]["risk_disclosure_version"] == "2026.1"
    finally:
        await engine.dispose()  # type: ignore[attr-defined]


async def test_login_lockout_anomalous_location_and_jwt_rotation_reuse(
    tmp_path: Path,
) -> None:
    client, sender, _settings, engine = await _build_test_app(tmp_path, max_failed=3)
    try:
        _register_user(client, sender, email="sec@alphalynx.io", ip="2.2.2.1")

        # 连续 3 次错误密码触发账户锁定
        for _ in range(3):
            fail = client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "2.2.2.1"},
                json={"email": "sec@alphalynx.io", "password": "WrongPassword!"},
            )
            assert fail.status_code == 401

        locked = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "2.2.2.1"},
            json={"email": "sec@alphalynx.io", "password": "StrongPass#2026"},
        )
        assert locked.status_code == 401
        assert "锁定" in locked.json()["message"]

        # 通过邮箱验证码重置密码解锁并登录
        client.post(
            "/api/v1/auth/email/send-code",
            headers={"X-Forwarded-For": "2.2.2.2"},
            json={"email": "sec@alphalynx.io", "purpose": "reset_password"},
        )
        reset_code = sender.codes[("reset_password", "sec@alphalynx.io")]
        reset_res = client.post(
            "/api/v1/auth/password/reset",
            headers={"X-Forwarded-For": "2.2.2.2"},
            json={
                "email": "sec@alphalynx.io",
                "verification_code": reset_code,
                "new_password": "NewStrongPass#2026",
            },
        )
        assert reset_res.status_code == 200

        # 首次正常登录 (CN)
        login_cn = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "2.2.2.2"},
            json={
                "email": "sec@alphalynx.io",
                "password": "NewStrongPass#2026",
                "geo_country": "CN",
                "device_fingerprint": "macbook-pro-1",
                "device_name": "MacBook Pro",
            },
        )
        assert login_cn.status_code == 200
        data_cn = login_cn.json()["data"]
        assert data_cn["expires_in"] == 900  # 15 分钟
        assert data_cn["refresh_expires_in"] == 2592000  # 30 天
        assert data_cn["anomalous_location_alert"] is False

        # 异地登录 (US) 应触发异地提醒与邮件告警
        login_us = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "8.8.8.8"},
            json={
                "email": "sec@alphalynx.io",
                "password": "NewStrongPass#2026",
                "geo_country": "US",
                "device_fingerprint": "win-pc-2",
                "device_name": "Windows Desktop",
            },
        )
        assert login_us.status_code == 200
        assert login_us.json()["data"]["anomalous_location_alert"] is True
        assert sender.anomalous_alerts == [("sec@alphalynx.io", "8.8.8.8", "US")]

        # Refresh 轮换 + 重用检测
        refresh_1 = login_cn.json()["data"]["refresh_token"]
        rot = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
        assert rot.status_code == 200
        refresh_2 = rot.json()["data"]["refresh_token"]
        access_2 = rot.json()["data"]["access_token"]

        # 恶意重用已轮换的 refresh_1 -> 同族 refresh_2 也应被连带吊销
        reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
        assert reuse.status_code == 401
        follow_up = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_2})
        assert follow_up.status_code == 401

        # Logout 黑名单立即使 access_2 失效
        logout = client.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {access_2}"},
            json={},
        )
        assert logout.status_code == 200
        after_logout = client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {access_2}"},
        )
        assert after_logout.status_code == 401
    finally:
        await engine.dispose()  # type: ignore[attr-defined]


async def test_totp_2fa_and_device_revocation_and_google_oauth(tmp_path: Path) -> None:
    client, sender, _settings, engine = await _build_test_app(tmp_path)
    try:
        _register_user(client, sender, email="2fa@alphalynx.io", ip="3.3.3.1")
        login = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "3.3.3.1"},
            json={
                "email": "2fa@alphalynx.io",
                "password": "StrongPass#2026",
                "device_fingerprint": "dev-fp-1",
                "device_name": "iPhone 16",
            },
        ).json()["data"]
        access = login["access_token"]
        device_id = login["device_id"]

        # 绑定 TOTP 2FA
        setup = client.post(
            "/api/v1/auth/2fa/setup",
            headers={"Authorization": f"Bearer {access}"},
        )
        assert setup.status_code == 200
        secret = setup.json()["data"]["secret"]
        totp_now = pyotp.TOTP(secret).now()

        enable = client.post(
            "/api/v1/auth/2fa/enable",
            headers={"Authorization": f"Bearer {access}"},
            json={"secret": secret, "totp_code": totp_now},
        )
        assert enable.status_code == 200
        recovery_codes = enable.json()["data"]["recovery_codes"]
        assert len(recovery_codes) == 8

        # 未带 TOTP 登录被拒绝
        no_2fa = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "3.3.3.2"},
            json={"email": "2fa@alphalynx.io", "password": "StrongPass#2026"},
        )
        assert no_2fa.status_code == 401

        # 一次性恢复码登录成功且不可重复使用
        with_rec = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "3.3.3.2"},
            json={
                "email": "2fa@alphalynx.io",
                "password": "StrongPass#2026",
                "recovery_code": recovery_codes[0],
            },
        )
        assert with_rec.status_code == 200
        reuse_rec = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "3.3.3.2"},
            json={
                "email": "2fa@alphalynx.io",
                "password": "StrongPass#2026",
                "recovery_code": recovery_codes[0],
            },
        )
        assert reuse_rec.status_code == 401

        # 解绑 TOTP
        disable = client.post(
            "/api/v1/auth/2fa/disable",
            headers={"Authorization": f"Bearer {access}"},
            json={"password": "StrongPass#2026", "totp_code": pyotp.TOTP(secret).now()},
        )
        assert disable.status_code == 200
        assert disable.json()["data"]["totp_enabled"] is False

        # 设备管理与吊销后禁止该设备指纹再登录
        devices = client.get(
            "/api/v1/auth/devices",
            headers={"Authorization": f"Bearer {access}"},
        )
        assert devices.status_code == 200
        assert len(devices.json()["data"]) >= 1

        rev = client.delete(
            f"/api/v1/auth/devices/{device_id}",
            headers={"Authorization": f"Bearer {access}"},
        )
        assert rev.status_code == 200
        revoked_login = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "3.3.3.3"},
            json={
                "email": "2fa@alphalynx.io",
                "password": "StrongPass#2026",
                "device_fingerprint": "dev-fp-1",
            },
        )
        assert revoked_login.status_code == 401

        # Google OAuth 预留登录
        g_url = client.get("/api/v1/auth/oauth/google/url")
        assert g_url.status_code == 200
        state = g_url.json()["data"]["state"]
        g_cb = client.post(
            "/api/v1/auth/oauth/google/callback",
            json={
                "code": "auth-code-001",
                "state": state,
                "terms_accepted": True,
                "privacy_accepted": True,
                "risk_disclosure_accepted": True,
            },
        )
        assert g_cb.status_code == 200
        assert g_cb.json()["data"]["access_token"]
    finally:
        await engine.dispose()  # type: ignore[attr-defined]


async def test_rbac_admin_separation_and_rate_limiting(tmp_path: Path) -> None:
    client, sender, settings, engine = await _build_test_app(tmp_path)
    try:
        reg = _register_user(client, sender, email="normal@alphalynx.io", ip="4.4.4.1")
        normal_login = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "4.4.4.1"},
            json={"email": "normal@alphalynx.io", "password": "StrongPass#2026"},
        ).json()["data"]
        normal_token = normal_login["access_token"]

        # 普通用户访问 /api/admin/v1/* 必须 403
        denied = client.get(
            "/api/admin/v1/users",
            headers={"Authorization": f"Bearer {normal_token}"},
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == int(ErrorCode.FORBIDDEN)

        # 客服角色 support 可以查询用户列表与登录日志，但不能授予角色
        secret = settings.jwt_secret_key.get_secret_value()
        support_token = sign_hs256_jwt(
            {
                "sub": str(uuid.uuid4()),
                "tenant_id": reg["tenant_id"],
                "roles": [RoleCode.SUPPORT.value],
                "permissions": list(DEFAULT_ROLE_PERMISSIONS[RoleCode.SUPPORT]),
                "token_type": "access",
                "jti": uuid.uuid4().hex,
                "exp": int(time.time()) + 600,
            },
            secret,
        )
        sup_users = client.get(
            "/api/admin/v1/users",
            headers={"Authorization": f"Bearer {support_token}"},
        )
        assert sup_users.status_code == 200
        sup_assign = client.post(
            f"/api/admin/v1/users/{reg['user_id']}/roles",
            headers={"Authorization": f"Bearer {support_token}"},
            json={"role_code": "agent"},
        )
        assert sup_assign.status_code == 403

        # super_admin 可授予代理商 agent 角色并写审计日志
        admin_token = sign_hs256_jwt(
            {
                "sub": reg["user_id"],
                "tenant_id": reg["tenant_id"],
                "roles": [RoleCode.SUPER_ADMIN.value],
                "permissions": ["*"],
                "token_type": "access",
                "jti": uuid.uuid4().hex,
                "exp": int(time.time()) + 600,
            },
            secret,
        )
        assign_ok = client.post(
            f"/api/admin/v1/users/{reg['user_id']}/roles",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"role_code": "agent"},
        )
        assert assign_ok.status_code == 200
        assert assign_ok.json()["data"]["role_code"] == "agent"

        audit = client.get(
            "/api/admin/v1/audit-logs",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert audit.status_code == 200
        assert any(row["action"] == "role_assigned" for row in audit.json()["data"])

        # 验证码接口滑动窗口限流（每分钟最多 3 次，第 4 次触发 429）
        for i in range(4):
            rl_res = client.post(
                "/api/v1/auth/email/send-code",
                headers={"X-Forwarded-For": "9.9.9.9"},
                json={"email": f"rl{i}@alphalynx.io", "purpose": "register"},
            )
            if i < 3:
                assert rl_res.status_code == 200
            else:
                assert rl_res.status_code == 429
                assert rl_res.json()["code"] == int(ErrorCode.RATE_LIMITED)
    finally:
        await engine.dispose()  # type: ignore[attr-defined]


async def test_redis_sliding_window_backend_with_mock_pipeline() -> None:
    class _FakePipe:
        def __init__(self, store: list[float]) -> None:
            self._store = store
            self._ops: list[str] = []

        async def __aenter__(self) -> "_FakePipe":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def zremrangebyscore(self, _k: str, _min: float, max_score: float) -> None:
            self._ops.append("rem")
            self._store[:] = [s for s in self._store if s > max_score]

        def zcard(self, _k: str) -> None:
            self._ops.append("card")

        def zadd(self, _k: str, mapping: dict[str, float]) -> None:
            self._ops.append("add")
            self._store.extend(mapping.values())

        def expire(self, _k: str, _ttl: int) -> None:
            self._ops.append("exp")

        async def execute(self) -> list[int]:
            if "card" in self._ops:
                return [0, len(self._store)]
            return [1, 1]

    class _FakeRedis:
        def __init__(self) -> None:
            self.scores: list[float] = []

        def pipeline(self, *, transaction: bool = True) -> _FakePipe:
            _ = transaction
            return _FakePipe(self.scores)

    backend = RedisSlidingWindowBackend(_FakeRedis())  # type: ignore[arg-type]
    assert await backend.check_and_record("rl:login:1.2.3.4", limit=2, window_seconds=60) == (
        True,
        1,
    )
    assert await backend.check_and_record("rl:login:1.2.3.4", limit=2, window_seconds=60) == (
        True,
        0,
    )
    assert await backend.check_and_record("rl:login:1.2.3.4", limit=2, window_seconds=60) == (
        False,
        0,
    )
