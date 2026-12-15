"""交易所 API Key 绑定与权限校验路由（禁止提现权限 Key，密文信封落库）。"""

import importlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.db.models import ExchangeCredential
from alphalynx_shared.enums import AccountEnvironment, ExchangeId
from alphalynx_shared.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
    WithdrawPermissionForbiddenError,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.schemas import ApiResponse, success_response
from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_envelope_cipher,
    get_rls_session,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/credentials", tags=["credentials"])


@dataclass(frozen=True, slots=True)
class InspectedPermission:
    """API Key 权限探测标准化结果。"""

    can_read: bool
    can_trade: bool
    can_withdraw: bool
    raw_flags: dict[str, bool]


PermissionInspector = Callable[
    [ExchangeId, AccountEnvironment, ExchangeSecretPayload],
    Awaitable[InspectedPermission],
]


async def default_permission_inspector(
    exchange_id: ExchangeId,
    environment: AccountEnvironment,
    payload: ExchangeSecretPayload,
) -> InspectedPermission:
    """通过交易引擎适配器探测 API Key 权限，检测提现权限即拒绝。"""
    mod = importlib.import_module("alphalynx_engine.exchange_adapters.ccxt_adapter")
    adapter_cls: Any = mod.CCXTExchangeAdapter
    adapter = adapter_cls(
        exchange_id=exchange_id,
        environment=environment,
        credentials=payload,
    )
    try:
        report = await adapter.inspect_api_permissions()
        return InspectedPermission(
            can_read=report.can_read,
            can_trade=report.can_trade,
            can_withdraw=report.can_withdraw,
            raw_flags=dict(report.raw_flags),
        )
    finally:
        await adapter.close()


class BindCredentialRequest(BaseModel):
    """绑定交易所 API Key 请求体（敏感字段均使用 SecretStr 防止日志误印）。"""

    exchange: ExchangeId
    environment: AccountEnvironment = AccountEnvironment.DEMO
    label: str = Field(min_length=1, max_length=80)
    api_key: SecretStr = Field(min_length=4)
    api_secret: SecretStr = Field(min_length=4)
    passphrase: SecretStr | None = None


class CredentialResponse(BaseModel):
    """对外返回的脱敏凭证视图（永远不含明文或密文）。"""

    id: uuid.UUID
    exchange: str
    environment: str
    is_simulated: bool
    label: str
    masked_api_key: str
    permissions: dict[str, Any]
    ws_status: str
    is_active: bool
    created_at: datetime


def _to_response(model: ExchangeCredential) -> CredentialResponse:
    return CredentialResponse(
        id=model.id,
        exchange=model.exchange,
        environment=model.environment,
        is_simulated=(model.environment != AccountEnvironment.LIVE.value),
        label=model.label,
        masked_api_key=model.masked_api_key,
        permissions=model.permissions,
        ws_status=model.ws_status,
        is_active=model.is_active,
        created_at=model.created_at,
    )


def get_permission_inspector(request: Request) -> PermissionInspector:
    inspector: PermissionInspector | None = getattr(request.app.state, "permission_inspector", None)
    return inspector or default_permission_inspector


@router.post(
    "",
    response_model=ApiResponse[CredentialResponse],
    status_code=status.HTTP_201_CREATED,
)
async def bind_credential(
    body: BindCredentialRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
    inspector: PermissionInspector = Depends(get_permission_inspector),  # noqa: B008
) -> ApiResponse[CredentialResponse]:
    """绑定交易所 API Key：强制拒绝带提现权限的 Key，并以 AES-256-GCM 信封加密存储。"""
    if body.environment == AccountEnvironment.SHADOW:
        raise ValidationError("本地影子盘直接使用平台实盘行情，无需绑定独立 API Key")

    raw_key = body.api_key.get_secret_value().strip()
    raw_secret = body.api_secret.get_secret_value().strip()
    raw_passphrase = (
        body.passphrase.get_secret_value().strip() if body.passphrase is not None else None
    )
    payload = ExchangeSecretPayload(
        api_key=raw_key,
        api_secret=raw_secret,
        passphrase=raw_passphrase,
    )

    # 1. 权限探测：存在提现权限立即拒绝绑定
    perm = await inspector(body.exchange, body.environment, payload)
    if perm.can_withdraw:
        logger.warning(
            "credential_bind_rejected_withdraw_permission",
            user_id=str(ctx.user_id),
            exchange=body.exchange.value,
            environment=body.environment.value,
        )
        raise WithdrawPermissionForbiddenError()
    if not perm.can_read or not perm.can_trade:
        raise ValidationError("API Key 必须同时具备读取与交易权限，且严禁开启提现权限")

    # 2. 基于 HMAC 指纹查重（避免明文存储）
    settings = get_api_settings(request)
    fingerprint = compute_key_fingerprint(
        exchange=body.exchange.value,
        environment=body.environment.value,
        api_key=raw_key,
        pepper=settings.key_fingerprint_pepper.get_secret_value(),
    )
    existing = await session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.tenant_id == ctx.tenant_id,
            ExchangeCredential.user_id == ctx.user_id,
            ExchangeCredential.exchange == body.exchange.value,
            ExchangeCredential.environment == body.environment.value,
            ExchangeCredential.key_fingerprint == fingerprint,
        )
    )
    if existing is not None:
        raise ConflictError("该交易所 API Key 已绑定，请勿重复添加")

    # 3. 信封加密并入库（AAD 绑定租户、用户与凭证 ID）
    cred_id = uuid.uuid4()
    aad = build_credential_aad(
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        credential_id=str(cred_id),
    )
    envelope = await cipher.encrypt_secret(payload, aad=aad)

    record = ExchangeCredential(
        id=cred_id,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        exchange=body.exchange.value,
        environment=body.environment.value,
        label=body.label.strip(),
        masked_api_key=mask_api_key(raw_key),
        key_fingerprint=fingerprint,
        encrypted_envelope=envelope.model_dump(),
        permissions={
            "read": perm.can_read,
            "trade": perm.can_trade,
            "withdraw": False,
            "raw_flags": perm.raw_flags,
        },
        has_withdraw_permission=False,
        ws_status="pending_connect",
        is_active=True,
    )
    session.add(record)
    await session.flush()
    await session.refresh(record)

    logger.info(
        "credential_bound",
        user_id=str(ctx.user_id),
        exchange=body.exchange.value,
        environment=body.environment.value,
        credential_id=str(record.id),
    )
    return success_response(_to_response(record))


@router.get("", response_model=ApiResponse[list[CredentialResponse]])
async def list_credentials(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[CredentialResponse]]:
    """查询当前用户绑定的全部交易所凭证（严格按 user_id 隔离，仅返回脱敏状态信息）。"""
    rows = (
        await session.scalars(
            select(ExchangeCredential)
            .where(
                ExchangeCredential.tenant_id == ctx.tenant_id,
                ExchangeCredential.user_id == ctx.user_id,
            )
            .order_by(ExchangeCredential.created_at.desc())
        )
    ).all()
    return success_response([_to_response(row) for row in rows])


@router.delete("/{credential_id}", response_model=ApiResponse[dict[str, str]])
async def delete_credential(
    credential_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """解绑并删除当前用户的交易所 API Key。"""
    record = await session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.id == credential_id,
            ExchangeCredential.tenant_id == ctx.tenant_id,
            ExchangeCredential.user_id == ctx.user_id,
        )
    )
    if record is None:
        raise NotFoundError("未找到对应的交易所 API Key 凭证")
    await session.delete(record)
    return success_response({"deleted_id": str(credential_id)})
