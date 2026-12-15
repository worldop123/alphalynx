"""认证上下文、JWT 校验与带 PostgreSQL RLS 注入的异步数据库会话依赖。"""

import base64
import hashlib
import hmac
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from alphalynx_shared.centrifugo import CentrifugoTokenService
from alphalynx_shared.crypto.envelope import EnvelopeCipher
from alphalynx_shared.crypto.kms import build_master_key_provider
from alphalynx_shared.db.base import (
    create_async_db_engine,
    create_session_factory,
    set_rls_context,
)
from alphalynx_shared.exceptions import AuthenticationError
from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from alphalynx_api.deps import ApiSettings


@dataclass(frozen=True, slots=True)
class TenantUserContext:
    """当前请求已认证的租户、用户身份与 RBAC 角色权限上下文。"""

    tenant_id: uuid.UUID
    user_id: uuid.UUID
    roles: tuple[str, ...] = ("user",)
    permissions: tuple[str, ...] = ()
    jti: str | None = None

    @property
    def primary_role(self) -> str:
        if "super_admin" in self.roles:
            return "super_admin"
        if "operator" in self.roles:
            return "operator"
        if "support" in self.roles:
            return "support"
        return self.roles[0] if self.roles else "user"


class EmailSender(Protocol):
    """邮件发送接口协议（验证码与异常登录告警）。"""

    async def send_verification_code(self, *, to_email: str, code: str, purpose: str) -> None: ...

    async def send_anomalous_login_alert(
        self, *, to_email: str, ip_address: str, geo_country: str
    ) -> None: ...


class NoopEmailSender:
    """默认开发占位邮件发送器（不向外网发送邮件）。"""

    async def send_verification_code(self, *, to_email: str, code: str, purpose: str) -> None:
        _ = (to_email, code, purpose)

    async def send_anomalous_login_alert(
        self, *, to_email: str, ip_address: str, geo_country: str
    ) -> None:
        _ = (to_email, ip_address, geo_country)


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def verify_hs256_jwt(token: str, secret: str) -> dict[str, object]:
    """校验 HS256 JWT 算法头、签名、生效时间与过期时间（拒绝 alg=none 或算法混淆）。"""
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthenticationError("JWT 格式无效")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        actual_sig = _b64url_decode(sig_b64)
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise AuthenticationError("JWT 载荷解析失败") from exc

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise AuthenticationError("仅支持 HS256 JWT 签名算法")
    if header.get("typ") not in (None, "JWT"):
        raise AuthenticationError("不支持的 JWT typ 头")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise AuthenticationError("JWT 签名校验失败")

    if not isinstance(payload, dict):
        raise AuthenticationError("JWT 载荷格式无效")
    now = time.time()
    nbf = payload.get("nbf")
    if nbf is not None and (not isinstance(nbf, (int, float)) or nbf > now):
        raise AuthenticationError("JWT 尚未生效")
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or exp < now:
        raise AuthenticationError("JWT 已过期")

    return dict(payload)


def get_api_settings(request: Request) -> ApiSettings:
    """从 FastAPI app.state 获取配置实例。"""
    settings: ApiSettings = request.app.state.settings
    return settings


def get_envelope_cipher(request: Request) -> EnvelopeCipher:
    """获取信封加密器实例。"""
    cipher: EnvelopeCipher | None = getattr(request.app.state, "envelope_cipher", None)
    if cipher is None:
        settings = get_api_settings(request)
        cipher = EnvelopeCipher(build_master_key_provider(settings))
        request.app.state.envelope_cipher = cipher
    return cipher


def get_centrifugo_token_service(request: Request) -> CentrifugoTokenService:
    """获取 Centrifugo JWT 签发服务。"""
    settings = get_api_settings(request)
    return CentrifugoTokenService(
        settings.centrifugo_token_hmac_secret.get_secret_value(),
        ttl_seconds=3600,
    )


def get_db_engine(request: Request) -> AsyncEngine:
    """延迟初始化并复用异步数据库引擎。"""
    engine: AsyncEngine | None = getattr(request.app.state, "db_engine", None)
    if engine is None:
        settings = get_api_settings(request)
        engine = create_async_db_engine(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        request.app.state.db_engine = engine
    return engine


def get_db_admin_engine(request: Request) -> AsyncEngine:
    """复用用于未认证公共查询与系统运维的数据库引擎（绕过租户 RLS 以便按邮箱登录或读取公开市场/广场数据）。"""
    engine: AsyncEngine | None = getattr(request.app.state, "db_admin_engine", None)
    if engine is None:
        settings = get_api_settings(request)
        admin_url = getattr(settings, "database_admin_url", "") or ""
        if (
            not settings.database_url.startswith("postgresql")
            or not admin_url.startswith("postgresql")
            or admin_url == settings.database_url
        ):
            return get_db_engine(request)
        engine = create_async_db_engine(
            admin_url,
            pool_size=max(2, settings.db_pool_size // 2),
            max_overflow=max(2, settings.db_max_overflow // 2),
        )
        request.app.state.db_admin_engine = engine
    return engine


def get_email_sender(request: Request) -> EmailSender:
    sender: EmailSender | None = getattr(request.app.state, "email_sender", None)
    if sender is None:
        sender = NoopEmailSender()
        request.app.state.email_sender = sender
    return sender


async def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> TenantUserContext:
    """解析 Bearer JWT 并校验黑名单，返回租户/用户/RBAC 上下文（Fail-Closed）。"""
    if not authorization or not authorization.startswith("Bearer "):
        raise AuthenticationError("缺少 Bearer 认证令牌")
    token = authorization.removeprefix("Bearer ").strip()
    settings = get_api_settings(request)
    payload = verify_hs256_jwt(token, settings.jwt_secret_key.get_secret_value())

    token_type = payload.get("token_type")
    if token_type is not None and token_type != "access":  # noqa: S105
        raise AuthenticationError("必须使用 access 令牌访问受保护接口")

    jti_raw = payload.get("jti")
    jti = str(jti_raw) if jti_raw else None
    if jti is not None:
        kv_store = getattr(request.app.state, "kv_store", None)
        if kv_store is not None and (await kv_store.get(f"jwt:blacklist:{jti}")) is not None:
            raise AuthenticationError("令牌已注销或被吊销")

    try:
        user_id = uuid.UUID(str(payload.get("sub")))
        tenant_id = uuid.UUID(str(payload.get("tenant_id")))
    except (ValueError, TypeError) as exc:
        raise AuthenticationError("JWT 缺少有效的 tenant_id 或 sub") from exc

    raw_roles = payload.get("roles")
    roles = (
        tuple(str(r) for r in raw_roles) if isinstance(raw_roles, list) and raw_roles else ("user",)
    )
    raw_perms = payload.get("permissions")
    permissions = tuple(str(p) for p in raw_perms) if isinstance(raw_perms, list) else ()
    return TenantUserContext(
        tenant_id=tenant_id,
        user_id=user_id,
        roles=roles,
        permissions=permissions,
        jti=jti,
    )


async def get_public_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """无需用户身份的公共数据库会话（用于注册/登录/刷新令牌与公开目录查询）。"""
    override = getattr(request.app.state, "public_session_factory", None)
    if override is not None:
        factory: async_sessionmaker[AsyncSession] = override
    else:
        factory = create_session_factory(get_db_admin_engine(request))
    async with factory() as session:
        try:
            yield session
            if session.in_transaction():
                await session.commit()
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise


async def get_rls_session(
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> AsyncIterator[AsyncSession]:
    """开启事务并注入 PostgreSQL RLS 上下文（含 app.current_user_id 与 app.current_tenant_id）。"""
    override = getattr(request.app.state, "public_session_factory", None)
    if override is not None:
        factory: async_sessionmaker[AsyncSession] = override
    else:
        factory = create_session_factory(get_db_engine(request))
    async with factory() as session, session.begin():
        await set_rls_context(
            session,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            role=ctx.primary_role,
        )
        yield session
