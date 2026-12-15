"""TradingView Webhook 专属接入路由（独立 URL / Secret 生成与 HMAC-SHA256 验签）。"""

import importlib
import inspect
import json
import uuid
from typing import Any, Literal

from alphalynx_shared.config import get_settings
from alphalynx_shared.crypto.envelope import (
    EncryptedAccountSecrets,
    EncryptedFieldBlob,
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.db.base import set_rls_context
from alphalynx_shared.db.models import Bot
from alphalynx_shared.enums import RoleCode
from alphalynx_shared.exceptions import AuthenticationError, NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import to_utc_ms, utc_now
from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_current_user,
    get_envelope_cipher,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.rate_limit import rate_limit_dependency

bot_webhook_router = APIRouter(prefix="/api/v1/bots", tags=["webhooks"])
tv_webhook_router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])


class TvWebhookPayload(BaseModel):
    """TradingView Webhook 触发请求体 Schema。"""

    action: Literal["buy", "sell", "close", "long", "short", "flat"] = Field(description="信号动作")
    symbol: str | None = Field(default=None, max_length=64, description="交易对（可选）")
    qty: str | None = Field(default=None, max_length=32, description="建议下单数量（可选）")
    price: str | None = Field(default=None, max_length=32, description="触发价格（可选）")
    comment: str = Field(default="", max_length=256, description="策略报警备注")


def _load_tv_helpers() -> Any:
    """加载引擎侧 TradingView 凭证生成与 HMAC-SHA256 验签工具。"""
    return importlib.import_module("alphalynx_engine.strategies.batch2_standard")


@bot_webhook_router.post(
    "/{bot_id}/webhook-credentials",
    response_model=ApiResponse[dict[str, Any]],
)
async def create_bot_webhook_credentials(
    bot_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """为指定机器人生成或重置唯一的 TradingView Webhook URL 与签名密钥（密文落库）。"""
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("未找到该机器人或无权访问")

    helpers = _load_tv_helpers()
    creds: dict[str, str] = helpers.generate_tv_webhook_credentials(str(bot.id))
    aad = build_credential_aad(
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        credential_id=f"tv:{bot.id}",
    )
    enc = await cipher.encrypt_account_fields(
        ExchangeSecretPayload(api_key=creds["webhook_id"], api_secret=creds["webhook_secret"]),
        aad=aad,
    )
    env_dict = {
        "key_id": enc.key_id,
        "dek_nonce_b64": enc.dek_nonce_b64,
        "encrypted_dek_b64": enc.encrypted_dek_b64,
        "encrypted_key": {
            "nonce_b64": enc.encrypted_key.nonce_b64,
            "ciphertext_b64": enc.encrypted_key.ciphertext_b64,
        },
        "encrypted_secret": {
            "nonce_b64": enc.encrypted_secret.nonce_b64,
            "ciphertext_b64": enc.encrypted_secret.ciphertext_b64,
        },
    }

    updated_params = dict(bot.strategy_params or {})
    updated_params["webhook_id"] = creds["webhook_id"]
    updated_params.pop("webhook_secret", None)
    updated_params["webhook_secret_envelope"] = env_dict
    bot.strategy_params = updated_params
    await session.flush()

    record = {
        "bot_id": str(bot.id),
        "user_id": str(ctx.user_id),
        "tenant_id": str(ctx.tenant_id),
        "webhook_id": creds["webhook_id"],
        "webhook_secret": creds["webhook_secret"],
        "symbol": bot.symbol,
    }
    cache = getattr(request.app.state, "tv_webhooks", None)
    if cache is None:
        cache = {}
        request.app.state.tv_webhooks = cache
    cache[str(bot.id)] = record

    redis_client = getattr(request.app.state, "bot_command_redis", None) or getattr(
        request.app.state, "kv_store", None
    )
    if redis_client is not None and hasattr(redis_client, "set"):
        await redis_client.set(
            f"alphalynx:tv_webhook:{bot.id}",
            json.dumps(record, separators=(",", ":")),
        )

    return success_response(
        {
            "bot_id": str(bot.id),
            "webhook_id": creds["webhook_id"],
            "webhook_url": creds["webhook_url"],
            "webhook_secret": creds["webhook_secret"],
            "signature_header": "X-Lynx-Signature",
        },
        message="已生成机器人专属 TradingView Webhook 凭证",
    )


@tv_webhook_router.post(
    "/tv/{bot_id}/{webhook_id}",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(rate_limit_dependency(scope="webhook:tv", limit=120, window_seconds=60))],
)
async def receive_tv_webhook(
    bot_id: uuid.UUID,
    webhook_id: str,
    request: Request,
    x_lynx_signature: str | None = Header(default=None, alias="X-Lynx-Signature"),
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """接收外部 TradingView 报警信号并校验 HMAC-SHA256 签名后投递至策略执行队列。"""
    raw_body = await request.body()
    cache: dict[str, dict[str, Any]] = getattr(request.app.state, "tv_webhooks", {})
    record = cache.get(str(bot_id))

    redis_client = getattr(request.app.state, "bot_command_redis", None) or getattr(
        request.app.state, "kv_store", None
    )
    if record is None and redis_client is not None and hasattr(redis_client, "get"):
        raw_rec = await redis_client.get(f"alphalynx:tv_webhook:{bot_id}")
        if raw_rec:
            decoded = raw_rec.decode() if isinstance(raw_rec, bytes) else str(raw_rec)
            loaded = json.loads(decoded)
            if isinstance(loaded, dict):
                record = loaded

    if record is None:
        await set_rls_context(
            session,
            tenant_id=uuid.UUID(int=0),
            user_id=uuid.UUID(int=0),
            role=RoleCode.SUPER_ADMIN.value,
        )
        bot = await session.scalar(select(Bot).where(Bot.id == bot_id))
        if bot is not None and isinstance(bot.strategy_params, dict):
            w_id = bot.strategy_params.get("webhook_id")
            w_sec = bot.strategy_params.get("webhook_secret")
            env_doc = bot.strategy_params.get("webhook_secret_envelope")
            if not w_sec and isinstance(env_doc, dict):
                enc_obj = EncryptedAccountSecrets(
                    key_id=str(env_doc["key_id"]),
                    dek_nonce_b64=str(env_doc["dek_nonce_b64"]),
                    encrypted_dek_b64=str(env_doc["encrypted_dek_b64"]),
                    encrypted_key=EncryptedFieldBlob(**env_doc["encrypted_key"]),
                    encrypted_secret=EncryptedFieldBlob(**env_doc["encrypted_secret"]),
                )
                dec = await cipher.decrypt_account_fields(
                    enc_obj,
                    aad=build_credential_aad(
                        tenant_id=str(bot.tenant_id),
                        user_id=str(bot.user_id),
                        credential_id=f"tv:{bot.id}",
                    ),
                )
                w_sec = dec.api_secret
            if w_id and w_sec:
                record = {
                    "bot_id": str(bot.id),
                    "webhook_id": str(w_id),
                    "webhook_secret": str(w_sec),
                    "symbol": bot.symbol,
                }

    if record is None or record.get("webhook_id") != webhook_id:
        raise NotFoundError("无效的 TradingView Webhook 端点")

    signature = x_lynx_signature or x_webhook_signature
    helpers = _load_tv_helpers()
    if not helpers.verify_tv_webhook_signature(raw_body, signature, str(record["webhook_secret"])):
        raise AuthenticationError("TradingView Webhook 签名校验失败")

    try:
        parsed_json = json.loads(raw_body.decode("utf-8"))
        signal = TvWebhookPayload.model_validate(parsed_json)
    except Exception as exc:
        raise ValidationError(f"TradingView Webhook 请求体格式无效: {exc}") from exc

    cmd_payload = {
        "command_id": uuid.uuid4().hex,
        "bot_id": str(bot_id),
        "action": "tv_signal",
        "params": {
            "action": signal.action,
            "symbol": signal.symbol or record.get("symbol"),
            "qty": signal.qty,
            "price": signal.price,
            "comment": signal.comment,
        },
        "issued_at_ms": to_utc_ms(utc_now()),
    }
    entry_id = "local-queued"
    if redis_client is not None and hasattr(redis_client, "xadd"):
        maxlen = get_settings().redis_stream_maxlen
        params = inspect.signature(redis_client.xadd).parameters
        if "maxlen" in params:
            raw_id = await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd_payload, separators=(",", ":"))},
                maxlen=maxlen,
                approximate=True,
            )
        else:
            raw_id = await redis_client.xadd(
                "alphalynx:bot:commands",
                {"command": json.dumps(cmd_payload, separators=(",", ":"))},
            )
        entry_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)

    return success_response(
        {
            "accepted": True,
            "bot_id": str(bot_id),
            "webhook_id": webhook_id,
            "action": signal.action,
            "stream_entry_id": entry_id,
        },
        message="TradingView 信号验签通过并已入队",
    )
