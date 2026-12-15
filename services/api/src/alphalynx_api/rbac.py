"""RBAC 权限校验依赖注入工厂、装饰器与系统默认角色初始化。"""

from collections.abc import Callable, Coroutine
from typing import Any

from alphalynx_shared.crypto.envelope import EncryptedEnvelope, EnvelopeCipher
from alphalynx_shared.db.models import Permission, Role, RolePermission, User
from alphalynx_shared.enums import DEFAULT_ROLE_PERMISSIONS, RoleCode
from alphalynx_shared.exceptions import AuthorizationError
from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_envelope_cipher,
    get_rls_session,
)
from alphalynx_api.security.totp import decrypt_totp_secret, verify_totp_code

_ROLE_LABELS: dict[RoleCode, str] = {
    RoleCode.SUPER_ADMIN: "超级管理员",
    RoleCode.OPERATOR: "运营管理员",
    RoleCode.SUPPORT: "客服支持",
    RoleCode.AGENT: "代理商",
    RoleCode.USER: "普通用户",
}


async def ensure_system_roles_seeded(session: AsyncSession) -> dict[RoleCode, Role]:
    """幂等初始化 5 类系统角色与默认权限矩阵。"""
    existing_roles = {r.code: r for r in (await session.scalars(select(Role))).all()}
    existing_perms = {p.code: p for p in (await session.scalars(select(Permission))).all()}

    role_map: dict[RoleCode, Role] = {}
    for role_code, perm_codes in DEFAULT_ROLE_PERMISSIONS.items():
        role = existing_roles.get(role_code.value)
        if role is None:
            role = Role(
                code=role_code.value,
                name=_ROLE_LABELS[role_code],
                description=f"系统内置角色: {role_code.value}",
                is_system=True,
            )
            session.add(role)
            await session.flush()
        role_map[role_code] = role

        for perm_code in perm_codes:
            perm = existing_perms.get(perm_code)
            if perm is None:
                parts = perm_code.split(":")
                resource = parts[0] if parts else "*"
                action = parts[-1] if len(parts) > 1 else "*"
                perm = Permission(
                    code=perm_code,
                    resource=resource,
                    action=action,
                    description=f"权限: {perm_code}",
                )
                session.add(perm)
                await session.flush()
                existing_perms[perm_code] = perm

            link_exists = await session.scalar(
                select(RolePermission).where(
                    RolePermission.role_id == role.id,
                    RolePermission.permission_id == perm.id,
                )
            )
            if link_exists is None:
                session.add(RolePermission(role_id=role.id, permission_id=perm.id))

    await session.flush()
    return role_map


def require_roles(
    *allowed_roles: RoleCode | str,
) -> Callable[..., Coroutine[Any, Any, TenantUserContext]]:
    """RBAC 角色依赖注入校验器（支持 super_admin 自动通行或精确角色白名单）。"""
    expected = {r.value if isinstance(r, RoleCode) else str(r) for r in allowed_roles}

    async def _checker(
        ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    ) -> TenantUserContext:
        user_roles = set(ctx.roles)
        if RoleCode.SUPER_ADMIN.value in user_roles or bool(user_roles & expected):
            return ctx
        raise AuthorizationError("当前角色无权执行此操作")

    return _checker


def require_permissions(
    *required_perms: str,
) -> Callable[..., Coroutine[Any, Any, TenantUserContext]]:
    """RBAC 细粒度权限点依赖注入校验器。"""
    needed = set(required_perms)

    async def _checker(
        ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    ) -> TenantUserContext:
        if RoleCode.SUPER_ADMIN.value in ctx.roles or "*" in ctx.permissions:
            return ctx
        if needed.issubset(set(ctx.permissions)):
            return ctx
        raise AuthorizationError("缺少执行该操作所需的权限点")

    return _checker


async def require_admin_totp(
    request: Request,
    x_totp_code: str | None = Header(default=None, alias="X-TOTP-Code"),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> TenantUserContext:
    """管理端 2FA TOTP 二次核验（支持会话级免重复验证窗口；仅在开启严格模式时强制校验）。"""
    settings = get_api_settings(request)
    explicit_enforce = getattr(request.app.state, "enforce_admin_2fa", None)
    strict_2fa = (
        bool(explicit_enforce)
        if explicit_enforce is not None
        else bool(getattr(settings, "admin_require_2fa", False))
    )
    user = await session.scalar(select(User).where(User.id == ctx.user_id))
    if user is None:
        if strict_2fa:
            raise AuthorizationError("管理后台强制要求真实启用 2FA 的管理员账号")
        return ctx
    if strict_2fa and not user.totp_enabled:
        raise AuthorizationError("管理后台强制开启 2FA，请先完成 TOTP 绑定")
    if user.totp_enabled:
        kv = getattr(request.app.state, "redis", None) or getattr(request.app.state, "kv_store", None)
        session_key = f"admin:2fa_session:{user.id}"
        # 非测试强制单次校验模式下，若会话已通过 2FA 解锁则免重复输入
        if explicit_enforce is not True and kv is not None and hasattr(kv, "get"):
            unlocked = await kv.get(session_key)
            if unlocked:
                return ctx
        code = (x_totp_code or "").strip()
        if not code or not user.totp_secret_encrypted:
            raise AuthorizationError("敏感管理操作必须提供有效的 X-TOTP-Code 2FA 验证码")
        envelope = EncryptedEnvelope.model_validate(user.totp_secret_encrypted)
        secret = await decrypt_totp_secret(
            cipher,
            envelope=envelope,
            tenant_id=str(user.tenant_id),
            user_id=str(user.id),
        )
        if not verify_totp_code(secret=secret, code=code):
            raise AuthorizationError("X-TOTP-Code 2FA 动态验证码无效或已过期")
        if kv is not None and hasattr(kv, "set"):
            ttl = int(getattr(settings, "admin_2fa_session_ttl_seconds", 7200))
            await kv.set(session_key, "1", ex=ttl)
    return ctx
