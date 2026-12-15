"""用户认证、注册合规校验、JWT 轮换、TOTP 2FA、设备管理与 Google OAuth 路由。"""

import secrets
import uuid
from datetime import timedelta
from typing import Any, Literal

from alphalynx_shared.crypto.envelope import EncryptedEnvelope, EnvelopeCipher
from alphalynx_shared.db.models import (
    AuditLog,
    Device,
    Invitation,
    LoginLog,
    Permission,
    RefreshTokenRecord,
    Role,
    RolePermission,
    Tenant,
    User,
    UserProfile,
    UserRole,
)
from alphalynx_shared.enums import InvitationStatus, LoginMethod, RoleCode
from alphalynx_shared.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import utc_now
from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_email_sender,
    get_envelope_cipher,
    get_public_db_session,
    get_rls_session,
    verify_hs256_jwt,
)
from alphalynx_api.rate_limit import get_client_ip, rate_limit_dependency
from alphalynx_api.rbac import ensure_system_roles_seeded
from alphalynx_api.security.oauth import GoogleOAuthClient, GoogleOAuthVerifier
from alphalynx_api.security.passwords import (
    generate_numeric_otp,
    hash_password,
    verify_password,
)
from alphalynx_api.security.tokens import (
    EmailVerificationService,
    InMemoryKeyValueStore,
    JwtTokenManager,
    KeyValueExStore,
)
from alphalynx_api.security.totp import (
    build_totp_uri,
    consume_recovery_code,
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_recovery_codes,
    generate_totp_secret,
    verify_totp_code,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


# --- 依赖辅助 ---


def _get_kv_store(request: Request) -> KeyValueExStore:
    store: KeyValueExStore | None = getattr(request.app.state, "kv_store", None)
    if store is None:
        store = InMemoryKeyValueStore()
        request.app.state.kv_store = store
    return store


def _get_token_manager(request: Request) -> JwtTokenManager:
    settings = get_api_settings(request)
    return JwtTokenManager(
        secret_key=settings.jwt_secret_key.get_secret_value(),
        access_expire_minutes=settings.jwt_access_token_expire_minutes,
        refresh_expire_days=settings.jwt_refresh_token_expire_days,
        blacklist_store=_get_kv_store(request),
    )


def _get_verification_service(request: Request) -> EmailVerificationService:
    settings = get_api_settings(request)
    return EmailVerificationService(
        store=_get_kv_store(request),
        pepper=settings.key_fingerprint_pepper.get_secret_value(),
    )


def _get_google_oauth(request: Request) -> GoogleOAuthVerifier:
    override: GoogleOAuthVerifier | None = getattr(request.app.state, "google_oauth", None)
    if override is not None:
        return override
    settings = get_api_settings(request)
    return GoogleOAuthClient(
        client_id=settings.google_oauth_client_id,
        client_secret=settings.google_oauth_client_secret.get_secret_value(),
        redirect_uri=settings.google_oauth_redirect_uri,
    )


async def _load_user_roles_and_perms(
    session: AsyncSession, *, user_id: uuid.UUID
) -> tuple[list[str], list[str]]:
    rows = (
        await session.execute(
            select(Role.code, Permission.code)
            .select_from(UserRole)
            .join(Role, UserRole.role_id == Role.id)
            .outerjoin(RolePermission, RolePermission.role_id == Role.id)
            .outerjoin(Permission, RolePermission.permission_id == Permission.id)
            .where(UserRole.user_id == user_id)
        )
    ).all()
    roles = sorted({str(r[0]) for r in rows if r[0]}) or [RoleCode.USER.value]
    perms = sorted({str(r[1]) for r in rows if r[1]})
    return roles, perms


def _new_invite_code() -> str:
    return f"LYNX{secrets.token_hex(3).upper()}"


async def _build_parent_chain(
    session: AsyncSession, inviter_id: uuid.UUID, *, max_depth: int = 10
) -> list[str]:
    """向上追溯邀请链路（用于未来多级返佣），并防止环形引用。"""
    chain: list[str] = []
    current_id: uuid.UUID | None = inviter_id
    visited: set[uuid.UUID] = set()
    while current_id is not None and len(chain) < max_depth:
        if current_id in visited:
            break
        visited.add(current_id)
        chain.append(str(current_id))
        current_id = await session.scalar(select(User.inviter_user_id).where(User.id == current_id))
    return chain


# --- 请求与响应模型 ---


class SendEmailCodeRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    purpose: Literal["register", "reset_password"]


class RegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=100)
    verification_code: str = Field(min_length=4, max_length=12)
    invite_code: str | None = Field(default=None, max_length=32)
    # 合规强制勾选与版本号
    terms_accepted: bool
    terms_version: str = Field(min_length=1, max_length=32)
    privacy_accepted: bool
    privacy_version: str = Field(min_length=1, max_length=32)
    risk_disclosure_accepted: bool
    risk_disclosure_version: str = Field(min_length=1, max_length=32)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    locale: str = Field(default="zh-CN", max_length=16)


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)
    totp_code: str | None = Field(default=None, max_length=16)
    recovery_code: str | None = Field(default=None, max_length=24)
    device_fingerprint: str = Field(default="web-default", min_length=3, max_length=128)
    device_name: str = Field(default="Web Browser", min_length=1, max_length=120)
    geo_country: str = Field(default="CN", max_length=64)
    geo_city: str = Field(default="", max_length=80)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class LogoutRequest(BaseModel):
    refresh_token: str | None = None


class ResetPasswordRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    verification_code: str = Field(min_length=4, max_length=12)
    new_password: str = Field(min_length=8, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class EnableTotpRequest(BaseModel):
    secret: str = Field(min_length=16, max_length=64)
    totp_code: str = Field(min_length=6, max_length=8)


class DisableTotpRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    totp_code: str | None = None
    recovery_code: str | None = None


class GoogleCallbackRequest(BaseModel):
    code: str = Field(min_length=4)
    state: str = Field(min_length=8)
    terms_accepted: bool = False
    terms_version: str = "v1.0"
    privacy_accepted: bool = False
    privacy_version: str = "v1.0"
    risk_disclosure_accepted: bool = False
    risk_disclosure_version: str = "v1.0"
    invite_code: str | None = None
    device_fingerprint: str = "google-oauth-web"
    device_name: str = "Web Browser"
    geo_country: str = "CN"


# --- 路由实现 ---


@router.post(
    "/email/send-code",
    response_model=ApiResponse[dict[str, str]],
    dependencies=[Depends(rate_limit_dependency(scope="email_otp", limit=3, window_seconds=60))],
)
async def send_email_verification_code(
    body: SendEmailCodeRequest,
    request: Request,
) -> ApiResponse[dict[str, str]]:
    """发送邮箱验证码（单独滑动窗口限流：每分钟最多 3 次）。"""
    email = body.email.strip().lower()
    code = generate_numeric_otp(6)
    svc = _get_verification_service(request)
    await svc.store_code(purpose=body.purpose, email=email, code=code, ttl_seconds=600)
    sender = get_email_sender(request)
    await sender.send_verification_code(to_email=email, code=code, purpose=body.purpose)
    return success_response({"status": "sent", "purpose": body.purpose})


@router.post(
    "/register",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_dependency(scope="register", limit=5, window_seconds=60))],
)
async def register_user(
    body: RegisterRequest,
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """邮箱验证码注册（强制校验三项法律协议同意与版本、支持邀请码上下级建链）。"""
    if not (body.terms_accepted and body.privacy_accepted and body.risk_disclosure_accepted):
        raise ValidationError("注册前必须阅读并勾选用户协议、隐私政策与风险告知书")

    email = body.email.strip().lower()
    otp_ok = await _get_verification_service(request).verify_and_consume(
        purpose="register", email=email, code=body.verification_code
    )
    if not otp_ok:
        raise ValidationError("邮箱验证码无效或已过期")

    existing = await session.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise ConflictError("该邮箱已注册")

    role_map = await ensure_system_roles_seeded(session)

    inviter: User | None = None
    if body.invite_code:
        inviter = await session.scalar(
            select(User).where(User.invite_code == body.invite_code.strip().upper())
        )
        if inviter is None:
            raise ValidationError("邀请码无效")

    now = utc_now()
    tenant = Tenant(
        id=uuid.uuid4(),
        name=f"{body.display_name.strip()} Workspace",
        slug=f"t-{uuid.uuid4().hex[:12]}",
        plan_tier="free",
        is_active=True,
    )
    session.add(tenant)
    await session.flush()

    user = User(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        email=email,
        display_name=body.display_name.strip(),
        password_hash=hash_password(body.password),
        timezone=body.timezone,
        locale=body.locale,
        email_verified=True,
        invite_code=_new_invite_code(),
        inviter_user_id=inviter.id if inviter else None,
    )
    session.add(user)
    await session.flush()

    profile = UserProfile(
        tenant_id=tenant.id,
        user_id=user.id,
        terms_accepted_at=now,
        terms_version=body.terms_version,
        privacy_accepted_at=now,
        privacy_version=body.privacy_version,
        risk_disclosure_accepted_at=now,
        risk_disclosure_version=body.risk_disclosure_version,
    )
    session.add(profile)
    session.add(
        UserRole(
            tenant_id=tenant.id,
            user_id=user.id,
            role_id=role_map[RoleCode.USER].id,
        )
    )

    if inviter is not None:
        chain = await _build_parent_chain(session, inviter.id)
        session.add(
            Invitation(
                tenant_id=inviter.tenant_id,
                user_id=inviter.id,
                inviter_user_id=inviter.id,
                invitee_user_id=user.id,
                invite_code=inviter.invite_code or "",
                level=1,
                parent_chain_json=chain,
                status=InvitationStatus.ACCEPTED,
                accepted_at=now,
            )
        )

    session.add(
        AuditLog(
            tenant_id=tenant.id,
            user_id=user.id,
            actor_role=RoleCode.USER.value,
            action="user_registered",
            resource_type="user",
            resource_id=str(user.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={
                "terms_version": body.terms_version,
                "privacy_version": body.privacy_version,
                "risk_disclosure_version": body.risk_disclosure_version,
                "invited_by": str(inviter.id) if inviter else None,
            },
        )
    )
    await session.flush()

    return success_response(
        {
            "user_id": str(user.id),
            "tenant_id": str(tenant.id),
            "email": user.email,
            "invite_code": user.invite_code,
        },
        message="registered",
    )


async def _issue_login_session(
    *,
    request: Request,
    session: AsyncSession,
    user: User,
    device_fingerprint: str,
    device_name: str,
    ip_address: str,
    geo_country: str,
    geo_city: str,
    login_method: LoginMethod,
) -> dict[str, Any]:
    settings = get_api_settings(request)
    now = utc_now()
    user_agent = request.headers.get("user-agent", "")[:512]

    # 检测异地登录（对比历史最近登录国家）
    is_anomalous = bool(
        user.last_login_country
        and geo_country
        and user.last_login_country.upper() != geo_country.upper()
    )

    device = await session.scalar(
        select(Device).where(
            Device.user_id == user.id,
            Device.device_fingerprint == device_fingerprint,
        )
    )
    if device is not None and device.is_revoked:
        raise AuthenticationError("该登录设备已被吊销，请重新授权")
    if device is None:
        device = Device(
            id=uuid.uuid4(),
            tenant_id=user.tenant_id,
            user_id=user.id,
            device_fingerprint=device_fingerprint,
            device_name=device_name,
            user_agent=user_agent,
            last_ip=ip_address,
            last_country=geo_country,
            last_seen_at=now,
        )
        session.add(device)
        await session.flush()
    else:
        device.last_ip = ip_address
        device.last_country = geo_country
        device.user_agent = user_agent
        device.last_seen_at = now

    roles, perms = await _load_user_roles_and_perms(session, user_id=user.id)
    token_mgr = _get_token_manager(request)
    pair = token_mgr.issue_token_pair(
        user_id=user.id,
        tenant_id=user.tenant_id,
        roles=roles,
        permissions=perms,
        device_id=device.id,
    )

    session.add(
        RefreshTokenRecord(
            tenant_id=user.tenant_id,
            user_id=user.id,
            device_id=device.id,
            jti=pair.refresh_jti,
            family_id=pair.family_id,
            expires_at=now + timedelta(days=settings.jwt_refresh_token_expire_days),
        )
    )
    session.add(
        LoginLog(
            tenant_id=user.tenant_id,
            user_id=user.id,
            email=user.email,
            ip_address=ip_address,
            geo_country=geo_country,
            geo_city=geo_city,
            user_agent=user_agent,
            device_id=device.id,
            login_method=login_method.value,
            success=True,
            is_anomalous_location=is_anomalous,
        )
    )

    user.failed_login_attempts = 0
    user.locked_until = None
    user.last_login_ip = ip_address
    user.last_login_country = geo_country
    user.last_login_at = now

    if is_anomalous:
        await get_email_sender(request).send_anomalous_login_alert(
            to_email=user.email,
            ip_address=ip_address,
            geo_country=geo_country,
        )

    return {
        "access_token": pair.access_token,
        "refresh_token": pair.refresh_token,
        "token_type": "bearer",
        "expires_in": pair.access_expires_in_seconds,
        "refresh_expires_in": pair.refresh_expires_in_seconds,
        "device_id": str(device.id),
        "anomalous_location_alert": is_anomalous,
        "roles": roles,
    }


@router.post(
    "/login",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(rate_limit_dependency(scope="login", limit=10, window_seconds=60))],
)
async def login_user(
    body: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """密码 + 可选 TOTP 2FA 登录（支持失败锁定、设备登记与异地登录告警）。"""
    settings = get_api_settings(request)
    email = body.email.strip().lower()
    ip_address = get_client_ip(request)
    now = utc_now()

    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        raise AuthenticationError("邮箱或密码错误")
    if not user.is_active:
        raise AuthenticationError("账户已被禁用")
    if user.locked_until is not None:
        locked_until = user.locked_until
        if locked_until.tzinfo is None:
            from datetime import UTC

            locked_until = locked_until.replace(tzinfo=UTC)
        if locked_until > now:
            raise AuthenticationError("连续登录失败次数过多，账户已临时锁定")

    if not verify_password(body.password, user.password_hash):
        user.failed_login_attempts += 1
        if user.failed_login_attempts >= settings.login_max_failed_attempts:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
        session.add(
            LoginLog(
                tenant_id=user.tenant_id,
                user_id=user.id,
                email=email,
                ip_address=ip_address,
                geo_country=body.geo_country,
                geo_city=body.geo_city,
                user_agent=request.headers.get("user-agent", "")[:512],
                login_method=LoginMethod.PASSWORD.value,
                success=False,
                failure_reason="invalid_password",
            )
        )
        # 登录失败计数、锁定时间与审计日志必须先提交，防止抛出 401 时随事务回滚
        await session.commit()
        raise AuthenticationError("邮箱或密码错误")

    if user.totp_enabled:
        pepper = settings.key_fingerprint_pepper.get_secret_value()
        totp_ok = False
        if body.totp_code and user.totp_secret_encrypted:
            secret = await decrypt_totp_secret(
                cipher,
                envelope=EncryptedEnvelope.model_validate(user.totp_secret_encrypted),
                tenant_id=str(user.tenant_id),
                user_id=str(user.id),
            )
            totp_ok = verify_totp_code(secret=secret, code=body.totp_code)
        elif body.recovery_code:
            matched, remaining = consume_recovery_code(
                body.recovery_code, list(user.totp_recovery_codes_hash), pepper=pepper
            )
            if matched:
                user.totp_recovery_codes_hash = remaining
                totp_ok = True
        if not totp_ok:
            raise AuthenticationError("需要有效的 TOTP 动态验证码或恢复码")

    session_data = await _issue_login_session(
        request=request,
        session=session,
        user=user,
        device_fingerprint=body.device_fingerprint,
        device_name=body.device_name,
        ip_address=ip_address,
        geo_country=body.geo_country,
        geo_city=body.geo_city,
        login_method=LoginMethod.PASSWORD,
    )
    return success_response(session_data)


@router.post(
    "/refresh",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[
        Depends(rate_limit_dependency(scope="auth:refresh", limit=30, window_seconds=60))
    ],
)
async def refresh_tokens(
    body: RefreshRequest,
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """Refresh Token 轮换接口：旧令牌立即拉黑并检测重用攻击。"""
    settings = get_api_settings(request)
    token_mgr = _get_token_manager(request)
    # 先校验签名/过期/类型，再基于数据库 record.revoked_at 精准捕获刷新令牌重用攻击
    payload = verify_hs256_jwt(body.refresh_token, settings.jwt_secret_key.get_secret_value())
    if payload.get("token_type") != "refresh":  # noqa: S105
        raise AuthenticationError("令牌类型不匹配")
    jti = str(payload.get("jti") or "")
    if not jti:
        raise AuthenticationError("令牌缺少 jti")
    user_id = uuid.UUID(str(payload["sub"]))

    record = await session.scalar(select(RefreshTokenRecord).where(RefreshTokenRecord.jti == jti))
    if record is None:
        raise AuthenticationError("刷新令牌不存在")

    now = utc_now()
    if record.user_id != user_id:
        raise AuthenticationError("刷新令牌主体与持有人不匹配")

    exp_dt = record.expires_at
    if exp_dt.tzinfo is None:
        from datetime import UTC

        exp_dt = exp_dt.replace(tzinfo=UTC)
    if exp_dt <= now:
        raise AuthenticationError("刷新令牌已过期，请重新登录")

    if record.revoked_at is not None or await token_mgr.is_blacklisted(jti):
        # 检测到已轮换或已吊销令牌被重用：吊销同族全部会话并记录安全审计日志，防范令牌盗用
        family_records = (
            await session.scalars(
                select(RefreshTokenRecord).where(
                    RefreshTokenRecord.family_id == record.family_id,
                    RefreshTokenRecord.revoked_at.is_(None),
                )
            )
        ).all()
        for item in family_records:
            item.revoked_at = now
            await token_mgr.blacklist_jti(
                item.jti, ttl_seconds=settings.jwt_refresh_token_expire_days * 86400
            )
        session.add(
            AuditLog(
                tenant_id=record.tenant_id,
                user_id=record.user_id,
                actor_role="user",
                action="auth.refresh_token_reuse_detected",
                resource_type="refresh_token_family",
                resource_id=record.family_id,
                ip_address=get_client_ip(request),
                trace_id=getattr(request.state, "trace_id", None),
                details_json={"reused_jti": jti, "revoked_count": len(family_records)},
            )
        )
        await session.commit()
        raise AuthenticationError("检测到刷新令牌重用，同族会话已全部吊销")

    user = await session.scalar(select(User).where(User.id == user_id))
    if user is None or not user.is_active:
        raise AuthenticationError("用户不存在或已禁用")

    roles, perms = await _load_user_roles_and_perms(session, user_id=user.id)
    new_pair = token_mgr.issue_token_pair(
        user_id=user.id,
        tenant_id=user.tenant_id,
        roles=roles,
        permissions=perms,
        device_id=record.device_id,
        family_id=record.family_id,
    )
    record.revoked_at = now
    record.replaced_by_jti = new_pair.refresh_jti
    await token_mgr.blacklist_jti(jti, ttl_seconds=settings.jwt_refresh_token_expire_days * 86400)

    session.add(
        RefreshTokenRecord(
            tenant_id=user.tenant_id,
            user_id=user.id,
            device_id=record.device_id,
            jti=new_pair.refresh_jti,
            family_id=new_pair.family_id,
            expires_at=now + timedelta(days=settings.jwt_refresh_token_expire_days),
        )
    )
    await session.flush()

    return success_response(
        {
            "access_token": new_pair.access_token,
            "refresh_token": new_pair.refresh_token,
            "token_type": "bearer",
            "expires_in": new_pair.access_expires_in_seconds,
            "refresh_expires_in": new_pair.refresh_expires_in_seconds,
        }
    )


@router.post("/logout", response_model=ApiResponse[dict[str, str]])
async def logout_user(
    body: LogoutRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """注销当前会话：将 Access/Refresh JTI 加入黑名单并吊销刷新记录。"""
    settings = get_api_settings(request)
    token_mgr = _get_token_manager(request)
    if ctx.jti:
        await token_mgr.blacklist_jti(
            ctx.jti, ttl_seconds=settings.jwt_access_token_expire_minutes * 60
        )
    if body.refresh_token:
        try:
            payload = await token_mgr.decode_and_verify(body.refresh_token, expected_type="refresh")
            rjti = str(payload["jti"])
            await token_mgr.blacklist_jti(
                rjti, ttl_seconds=settings.jwt_refresh_token_expire_days * 86400
            )
            await session.execute(
                update(RefreshTokenRecord)
                .where(
                    RefreshTokenRecord.jti == rjti,
                    RefreshTokenRecord.user_id == ctx.user_id,
                )
                .values(revoked_at=utc_now())
            )
        except AuthenticationError:
            pass
    return success_response({"status": "logged_out"})


@router.post(
    "/password/reset",
    response_model=ApiResponse[dict[str, str]],
    dependencies=[
        Depends(rate_limit_dependency(scope="password_reset", limit=5, window_seconds=60))
    ],
)
async def reset_password(
    body: ResetPasswordRequest,
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """通过邮箱验证码重置密码并吊销历史全部 Refresh Token。"""
    email = body.email.strip().lower()
    ok = await _get_verification_service(request).verify_and_consume(
        purpose="reset_password", email=email, code=body.verification_code
    )
    if not ok:
        raise ValidationError("邮箱验证码无效或已过期")

    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        raise NotFoundError("用户不存在")

    user.password_hash = hash_password(body.new_password)
    user.failed_login_attempts = 0
    user.locked_until = None

    settings = get_api_settings(request)
    token_mgr = _get_token_manager(request)
    now = utc_now()
    active_tokens = (
        await session.scalars(
            select(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user.id,
                RefreshTokenRecord.revoked_at.is_(None),
            )
        )
    ).all()
    for rec in active_tokens:
        rec.revoked_at = now
        await token_mgr.blacklist_jti(
            rec.jti, ttl_seconds=settings.jwt_refresh_token_expire_days * 86400
        )

    session.add(
        AuditLog(
            tenant_id=user.tenant_id,
            user_id=user.id,
            actor_role=RoleCode.USER.value,
            action="password_reset",
            resource_type="user",
            resource_id=str(user.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
        )
    )
    return success_response({"status": "password_reset"})


@router.post(
    "/2fa/setup",
    response_model=ApiResponse[dict[str, str]],
    dependencies=[Depends(rate_limit_dependency(scope="auth:2fa", limit=10, window_seconds=60))],
)
async def setup_totp(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """生成 TOTP 绑定密钥与二维码 URI（尚未启用，需通过 /2fa/enable 校验）。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    secret = generate_totp_secret()
    uri = build_totp_uri(secret=secret, email=user.email)
    return success_response({"secret": secret, "otpauth_uri": uri})


@router.post(
    "/2fa/enable",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(rate_limit_dependency(scope="auth:2fa", limit=10, window_seconds=60))],
)
async def enable_totp(
    body: EnableTotpRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """校验动态口令并正式启用 TOTP 2FA，生成 8 个一次性恢复码。"""
    if not verify_totp_code(secret=body.secret, code=body.totp_code):
        raise ValidationError("TOTP 动态验证码无效")

    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")

    envelope = await encrypt_totp_secret(
        cipher,
        secret=body.secret,
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
    )
    pepper = get_api_settings(request).key_fingerprint_pepper.get_secret_value()
    plain_codes, hashed_codes = generate_recovery_codes(count=8, pepper=pepper)

    user.totp_enabled = True
    user.totp_secret_encrypted = envelope.model_dump()
    user.totp_recovery_codes_hash = hashed_codes

    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="totp_enabled",
            resource_type="user",
            resource_id=str(ctx.user_id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
        )
    )
    return success_response({"totp_enabled": True, "recovery_codes": plain_codes})


@router.post(
    "/2fa/disable",
    response_model=ApiResponse[dict[str, bool]],
    dependencies=[Depends(rate_limit_dependency(scope="auth:2fa", limit=10, window_seconds=60))],
)
async def disable_totp(
    body: DisableTotpRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> ApiResponse[dict[str, bool]]:
    """验证密码与 2FA 口令/恢复码后解绑 TOTP。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    if not verify_password(body.password, user.password_hash):
        raise AuthenticationError("登录密码错误")
    if not user.totp_enabled:
        return success_response({"totp_enabled": False})

    pepper = get_api_settings(request).key_fingerprint_pepper.get_secret_value()
    verified = False
    if body.totp_code and user.totp_secret_encrypted:
        secret = await decrypt_totp_secret(
            cipher,
            envelope=EncryptedEnvelope.model_validate(user.totp_secret_encrypted),
            tenant_id=str(ctx.tenant_id),
            user_id=str(ctx.user_id),
        )
        verified = verify_totp_code(secret=secret, code=body.totp_code)
    elif body.recovery_code:
        matched, _remaining = consume_recovery_code(
            body.recovery_code, list(user.totp_recovery_codes_hash), pepper=pepper
        )
        verified = matched

    if not verified:
        raise ValidationError("请提供有效的 TOTP 验证码或恢复码")

    user.totp_enabled = False
    user.totp_secret_encrypted = None
    user.totp_recovery_codes_hash = []
    return success_response({"totp_enabled": False})


@router.get("/devices", response_model=ApiResponse[list[dict[str, Any]]])
async def list_devices(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询当前用户全部登录设备列表。"""
    rows = (
        await session.scalars(
            select(Device).where(Device.user_id == ctx.user_id).order_by(Device.last_seen_at.desc())
        )
    ).all()
    return success_response(
        [
            {
                "id": str(d.id),
                "device_name": d.device_name,
                "last_ip": d.last_ip,
                "last_country": d.last_country,
                "is_trusted": d.is_trusted,
                "is_revoked": d.is_revoked,
                "last_seen_at": d.last_seen_at.isoformat(),
            }
            for d in rows
        ]
    )


@router.delete("/devices/{device_id}", response_model=ApiResponse[dict[str, str]])
async def revoke_device(
    device_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """吊销指定登录设备并拉黑该设备关联的全部 Refresh Token。"""
    device = await session.scalar(
        select(Device).where(Device.id == device_id, Device.user_id == ctx.user_id)
    )
    if device is None:
        raise NotFoundError("设备不存在")

    device.is_revoked = True
    device.is_trusted = False
    now = utc_now()
    settings = get_api_settings(request)
    token_mgr = _get_token_manager(request)
    tokens = (
        await session.scalars(
            select(RefreshTokenRecord).where(
                RefreshTokenRecord.device_id == device_id,
                RefreshTokenRecord.revoked_at.is_(None),
            )
        )
    ).all()
    for rec in tokens:
        rec.revoked_at = now
        await token_mgr.blacklist_jti(
            rec.jti, ttl_seconds=settings.jwt_refresh_token_expire_days * 86400
        )

    return success_response({"revoked_device_id": str(device_id)})


@router.get(
    "/oauth/google/url",
    response_model=ApiResponse[dict[str, str]],
    dependencies=[Depends(rate_limit_dependency(scope="auth:oauth", limit=30, window_seconds=60))],
)
async def get_google_oauth_url(request: Request) -> ApiResponse[dict[str, str]]:
    """生成预留 Google OAuth 登录授权 URL 与防 CSRF state。"""
    state = secrets.token_urlsafe(24)
    await _get_kv_store(request).set_ex(f"oauth:google:state:{state}", "1", 600)
    url = _get_google_oauth(request).build_authorize_url(state=state)
    return success_response({"authorize_url": url, "state": state})


@router.post(
    "/oauth/google/callback",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(rate_limit_dependency(scope="auth:oauth", limit=20, window_seconds=60))],
)
async def google_oauth_callback(
    body: GoogleCallbackRequest,
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
    _ua: str | None = Header(default=None, alias="User-Agent"),
) -> ApiResponse[dict[str, Any]]:
    """处理 Google OAuth 回调：首次注册同样要求同意三项法律协议。"""
    kv = _get_kv_store(request)
    state_key = f"oauth:google:state:{body.state}"
    if (await kv.get(state_key)) is None:
        raise AuthenticationError("Google OAuth state 无效或已过期")
    await kv.delete(state_key)

    profile_info = await _get_google_oauth(request).exchange_code(code=body.code)
    user = await session.scalar(
        select(User).where(
            (User.google_sub == profile_info.sub) | (User.email == profile_info.email)
        )
    )
    if user is None:
        if not (body.terms_accepted and body.privacy_accepted and body.risk_disclosure_accepted):
            raise ValidationError("首次通过 Google 登录注册必须同意用户协议、隐私政策与风险告知书")
        role_map = await ensure_system_roles_seeded(session)
        now = utc_now()
        tenant = Tenant(
            id=uuid.uuid4(),
            name=f"{profile_info.display_name} Workspace",
            slug=f"t-{uuid.uuid4().hex[:12]}",
        )
        session.add(tenant)
        await session.flush()

        user = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=profile_info.email,
            display_name=profile_info.display_name,
            password_hash=hash_password(secrets.token_urlsafe(24)),
            email_verified=profile_info.email_verified,
            google_sub=profile_info.sub,
            invite_code=_new_invite_code(),
        )
        session.add(user)
        await session.flush()
        session.add(
            UserProfile(
                tenant_id=tenant.id,
                user_id=user.id,
                terms_accepted_at=now,
                terms_version=body.terms_version,
                privacy_accepted_at=now,
                privacy_version=body.privacy_version,
                risk_disclosure_accepted_at=now,
                risk_disclosure_version=body.risk_disclosure_version,
                avatar_url=profile_info.avatar_url,
            )
        )
        session.add(
            UserRole(
                tenant_id=tenant.id,
                user_id=user.id,
                role_id=role_map[RoleCode.USER].id,
            )
        )
    elif user.google_sub is None:
        user.google_sub = profile_info.sub

    session_data = await _issue_login_session(
        request=request,
        session=session,
        user=user,
        device_fingerprint=body.device_fingerprint,
        device_name=body.device_name,
        ip_address=get_client_ip(request),
        geo_country=body.geo_country,
        geo_city="",
        login_method=LoginMethod.GOOGLE_OAUTH,
    )
    return success_response(session_data)


@router.post(
    "/password/change",
    response_model=ApiResponse[dict[str, str]],
    dependencies=[
        Depends(rate_limit_dependency(scope="password_change", limit=5, window_seconds=60))
    ],
)
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """已登录用户修改登录密码并吊销全部旧 Refresh Token。"""
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        raise NotFoundError("用户不存在")
    if not verify_password(body.current_password, user.password_hash):
        raise AuthenticationError("当前密码验证失败")
    if body.current_password == body.new_password:
        raise ValidationError("新密码不能与当前密码相同")

    user.password_hash = hash_password(body.new_password)
    settings = get_api_settings(request)
    token_mgr = _get_token_manager(request)
    now = utc_now()
    active_tokens = (
        await session.scalars(
            select(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user.id,
                RefreshTokenRecord.revoked_at.is_(None),
            )
        )
    ).all()
    for rec in active_tokens:
        rec.revoked_at = now
        await token_mgr.blacklist_jti(
            rec.jti, ttl_seconds=settings.jwt_refresh_token_expire_days * 86400
        )

    session.add(
        AuditLog(
            tenant_id=user.tenant_id,
            user_id=user.id,
            actor_role=ctx.primary_role,
            action="password_changed",
            resource_type="user",
            resource_id=str(user.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
        )
    )
    return success_response({"status": "password_changed"})
