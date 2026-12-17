"""交易所 API Key 绑定管理路由 (/api/v1/exchange-accounts)。

安全约束：
1. 绑定时调用交易所适配器 check_api_permissions()，检测到提现权限立即拒绝并提示用户关闭。
2. 仅允许 api 服务加密落库及读取前 4 后 4 位脱敏展示，严禁在 api 服务调用解密方法。
3. 绑定成功响应中附带平台出口 IP（从配置读取），引导用户配置交易所 IP 白名单。
"""

import importlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.db.models import Bot, ExchangeAccount, TerminalOrderRecord, Vault
from alphalynx_shared.enums import AccountEnvironment, ExchangeId
from alphalynx_shared.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
    WithdrawPermissionForbiddenError,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import utc_now
from fastapi import APIRouter, Depends, Query, Request, status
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
router = APIRouter(prefix="/api/v1/exchange-accounts", tags=["exchange-accounts"])


@dataclass(frozen=True, slots=True)
class AccountPermissionCheck:
    """交易所权限探测标准返回结构。"""

    read: bool
    trade: bool
    withdraw: bool
    ip_restricted: bool = False
    ips: tuple[str, ...] = ()


AccountPermissionChecker = Callable[
    [ExchangeId, AccountEnvironment, ExchangeSecretPayload],
    Awaitable[AccountPermissionCheck],
]


def _map_exchange_error_to_human(raw_err: str, exchange: str) -> str:
    """将交易所英文报错码/异常统一翻译为通俗中文原因与修复建议。"""
    low = raw_err.lower()
    ex = exchange.upper()
    if any(k in low for k in ("-2015", "50110", "ip", "whitelist", "untrusted")):
        return (
            f"{ex} 提示当前 IP 未在白名单内：请复制页面上方的平台出口 IP，"
            f"到 {ex} 的 API 设置页填入「IP 白名单」后再试。"
        )
    if any(
        k in low
        for k in ("permission", "50119", "read-only", "insufficient privilege", "trade permission")
    ):
        return (
            f"{ex} 权限不足：请确认你已勾选「读取」与「交易」权限"
            "（同时保持关闭「提现」权限）。"
        )
    if any(k in low for k in ("50103", "50113", "timestamp", "recvwindow", "expired", "clock")):
        return (
            f"{ex} 请求时间校准异常（Timestamp）：请等待几秒后重试，"
            "若持续出现请联系客服核对服务器时间。"
        )
    if any(k in low for k in ("passphrase", "50105", "50111")):
        return f"{ex} API 口令（Passphrase）不正确，请核对创建 API Key 时设置的独立密码。"
    if any(k in low for k in ("invalid api", "api-key", "signature", "50112", "-2014", "-1022")):
        return (
            f"{ex} API Key 或 Secret 格式有误（可能多复制了空格，"
            "或模拟盘/实盘环境选反了），请检查后重新粘贴。"
        )
    if any(k in low for k in ("balance", "insufficient", "margin", "51008")):
        return f"{ex} 账户可用余额不足，请先在交易所模拟盘领取测试资金或向合约账户划转 USDT。"
    if any(k in low for k in ("min", "notional", "lot size", "51020")):
        return (
            f"当前下单金额低于 {ex} 最小下单额限制，"
            "建议适当提高金额或切换为适合小资金（50U）的交易对。"
        )
    return f"连接 {ex} 验证 API 凭证时遇到问题，请核对 Key/Secret/环境（实盘还是模拟盘）后重试。"


async def default_account_permission_checker(
    exchange: ExchangeId,
    env: AccountEnvironment,
    payload: ExchangeSecretPayload,
) -> AccountPermissionCheck:
    """调用交易引擎 exchanges 适配器工厂执行 API Key 权限探测。"""
    factory_mod = importlib.import_module("alphalynx_engine.exchanges.factory")
    factory_cls: Any = factory_mod.ExchangeAdapterFactory
    adapter = factory_cls.create(
        exchange.value,
        env=env,
        api_key=payload.api_key,
        api_secret=payload.api_secret,
        passphrase=payload.passphrase,
    )
    try:
        perm = await adapter.check_api_permissions()
        return AccountPermissionCheck(
            read=bool(perm.read),
            trade=bool(perm.trade),
            withdraw=bool(perm.withdraw),
            ip_restricted=bool(perm.ip_restricted),
            ips=tuple(perm.ips),
        )
    finally:
        await adapter.close()


class CreateExchangeAccountRequest(BaseModel):
    """绑定交易所账户请求体。"""

    exchange: ExchangeId
    env: AccountEnvironment = AccountEnvironment.DEMO
    label: str = Field(min_length=1, max_length=80)
    api_key: SecretStr = Field(min_length=4)
    api_secret: SecretStr = Field(min_length=4)
    passphrase: SecretStr | None = None


class ExchangeAccountView(BaseModel):
    """api 服务对外返回的脱敏账户视图（仅展示前 4 后 4 位，绝不含密文或明文）。"""

    id: uuid.UUID
    user_id: uuid.UUID
    exchange: str
    env: str
    is_simulated: bool
    label: str
    masked_api_key: str
    permissions: dict[str, Any]
    status: str
    last_checked_at: datetime | None
    created_at: datetime
    cached_equity_usdt: str | None = None
    free_usdt: str | None = None
    used_usdt: str | None = None
    total_usdt: str | None = None
    equity_usdt: str | None = None
    unrealized_pnl_usdt: str | None = None
    margin_ratio_pct: str | None = None
    assets: list[dict[str, Any]] | None = None
    balances_updated_at_ms: int | None = None
    sync_health: dict[str, Any] | None = None
    all_wallets: list[dict[str, Any]] | None = None


class CreateExchangeAccountResponse(BaseModel):
    """绑定成功响应（含脱敏账户详情与 IP 白名单引导信息）。"""

    account: ExchangeAccountView
    platform_egress_ips: list[str]
    ip_whitelist_configured: bool
    ip_whitelist_guide: str


def _parse_balance_summary(
    raw_balances: Any,
    pnl_data: dict[str, Any] | None,
    cached_equity: Any,
) -> dict[str, Any]:
    """统一标准化各交易所（OKX 列表格式 / Binance 字典格式）的可用/冻结余额与币种明细。"""
    entries: list[dict[str, Any]] = []
    if isinstance(raw_balances, list):
        for item in raw_balances:
            if isinstance(item, dict):
                entries.append(item)
    elif isinstance(raw_balances, dict):
        for cur, item in raw_balances.items():
            if isinstance(item, dict):
                entries.append({"currency": item.get("currency") or cur, **item})

    def _to_float(v: Any) -> float:
        try:
            f = float(v or 0)
            return f if f == f else 0.0
        except (TypeError, ValueError):
            return 0.0

    free_usdt: float | None = None
    used_usdt: float | None = None
    total_usdt: float | None = None
    assets: list[dict[str, Any]] = []
    priority = {"USDT": 0, "USDC": 1, "FDUSD": 2, "BTC": 3, "ETH": 4, "SOL": 5, "OKB": 6, "BNB": 7}

    for entry in entries:
        cur = str(entry.get("currency") or entry.get("coin") or "").upper().strip()
        if not cur:
            continue
        free_v = _to_float(entry.get("free") if entry.get("free") is not None else entry.get("available"))
        used_v = _to_float(entry.get("used") if entry.get("used") is not None else entry.get("frozen"))
        tot_v = _to_float(entry.get("total"))
        if tot_v == 0.0 and (free_v > 0.0 or used_v > 0.0):
            tot_v = free_v + used_v
        if cur == "USDT":
            free_usdt = free_v
            used_usdt = used_v
            total_usdt = tot_v
        if tot_v >= 0.0001 or (cur in ("BTC", "ETH") and tot_v > 1e-6):
            assets.append(
                {
                    "currency": cur,
                    "free": f"{free_v:.6f}".rstrip("0").rstrip(".") or "0",
                    "used": f"{used_v:.6f}".rstrip("0").rstrip(".") or "0",
                    "total": f"{tot_v:.6f}".rstrip("0").rstrip(".") or "0",
                }
            )

    assets.sort(key=lambda a: (priority.get(a["currency"], 99), -_to_float(a["total"])))

    eq_val: str | None = None
    upnl_val: str | None = None
    margin_ratio: str | None = None
    if isinstance(pnl_data, dict):
        if pnl_data.get("equity_usdt") is not None:
            eq_val = str(pnl_data["equity_usdt"])
        if pnl_data.get("unrealized_pnl_usdt") is not None:
            upnl_val = str(pnl_data["unrealized_pnl_usdt"])
        if pnl_data.get("margin_ratio_pct") is not None:
            margin_ratio = str(pnl_data["margin_ratio_pct"])

    if eq_val is None or _to_float(eq_val) == 0.0:
        if cached_equity is not None and _to_float(cached_equity) > 0.0:
            eq_val = str(cached_equity)
        elif total_usdt is not None and total_usdt > 0.0:
            eq_val = f"{total_usdt:.6f}".rstrip("0").rstrip(".")

    return {
        "free_usdt": f"{free_usdt:.6f}".rstrip("0").rstrip(".") or "0" if free_usdt is not None else None,
        "used_usdt": f"{used_usdt:.6f}".rstrip("0").rstrip(".") or "0" if used_usdt is not None else None,
        "total_usdt": f"{total_usdt:.6f}".rstrip("0").rstrip(".") or "0" if total_usdt is not None else None,
        "equity_usdt": eq_val,
        "unrealized_pnl_usdt": upnl_val,
        "margin_ratio_pct": margin_ratio,
        "assets": assets[:8],
    }


def _to_account_view(
    record: ExchangeAccount,
    *,
    health_override: dict[str, Any] | None = None,
    balances_data: Any = None,
    pnl_data: dict[str, Any] | None = None,
    all_wallets_override: list[dict[str, Any]] | None = None,
    balances_updated_at_ms: int | None = None,
) -> ExchangeAccountView:
    perm = dict(record.permissions or {})
    cached_eq = perm.get("cached_equity_usdt")
    summary = _parse_balance_summary(balances_data, pnl_data, cached_eq)
    wallets = (
        all_wallets_override
        if all_wallets_override is not None
        else (perm.get("all_wallets") if isinstance(perm.get("all_wallets"), list) else None)
    )
    return ExchangeAccountView(
        id=record.id,
        user_id=record.user_id,
        exchange=record.exchange,
        env=record.env,
        is_simulated=(record.env != AccountEnvironment.LIVE.value),
        label=record.label,
        masked_api_key=record.masked_api_key,
        permissions=perm,
        status=record.status,
        last_checked_at=record.last_checked_at,
        created_at=record.created_at,
        cached_equity_usdt=(str(cached_eq) if cached_eq is not None else None),
        free_usdt=summary["free_usdt"],
        used_usdt=summary["used_usdt"],
        total_usdt=summary["total_usdt"],
        equity_usdt=summary["equity_usdt"],
        unrealized_pnl_usdt=summary["unrealized_pnl_usdt"],
        margin_ratio_pct=summary["margin_ratio_pct"],
        assets=summary["assets"],
        balances_updated_at_ms=balances_updated_at_ms,
        sync_health=health_override or (
            perm.get("sync_health") if isinstance(perm.get("sync_health"), dict) else None
        ),
        all_wallets=wallets,
    )


def get_account_permission_checker(request: Request) -> AccountPermissionChecker:
    checker: AccountPermissionChecker | None = getattr(
        request.app.state, "account_permission_checker", None
    )
    return checker or default_account_permission_checker


@router.post(
    "",
    response_model=ApiResponse[CreateExchangeAccountResponse],
    status_code=status.HTTP_201_CREATED,
)
async def create_exchange_account(
    body: CreateExchangeAccountRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
    checker: AccountPermissionChecker = Depends(get_account_permission_checker),  # noqa: B008
) -> ApiResponse[CreateExchangeAccountResponse]:
    """绑定交易所 API Key：检测权限拒绝提现、分字段信封加密落库并返回 IP 白名单指引。"""
    if body.env == AccountEnvironment.SHADOW:
        raise ValidationError("本地影子盘无需绑定外部交易所 API Key，仅支持 live / demo / testnet")

    raw_key = body.api_key.get_secret_value().strip()
    raw_secret = body.api_secret.get_secret_value().strip()
    if body.exchange == ExchangeId.HYPERLIQUID:
        words = [w for w in raw_secret.split() if w]
        if len(words) >= 12:
            raise ValidationError(
                "安全红线拦截：Hyperliquid 严禁提交主钱包助记词，"
                "请仅使用交易所批准的独立只交易 Agent/API Wallet 私钥"
            )
        if not raw_key.startswith("0x"):
            raise ValidationError("Hyperliquid 请在 api_key 字段填写 0x 开头的主钱包公开地址")
    raw_passphrase = (
        body.passphrase.get_secret_value().strip() if body.passphrase is not None else None
    )
    secret_payload = ExchangeSecretPayload(
        api_key=raw_key,
        api_secret=raw_secret,
        passphrase=raw_passphrase,
    )

    try:
        perm = await checker(body.exchange, body.env, secret_payload)
    except (ValidationError, WithdrawPermissionForbiddenError):
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(_map_exchange_error_to_human(str(exc), body.exchange.value)) from exc
    if perm.withdraw:
        logger.warning(
            "exchange_account_rejected_withdraw",
            user_id=str(ctx.user_id),
            exchange=body.exchange.value,
            env=body.env.value,
        )
        raise WithdrawPermissionForbiddenError(
            "检测到该 API Key 开启了提现权限，请先前往交易所关闭提现权限后再重新绑定"
        )
    if not perm.read or not perm.trade:
        raise ValidationError("API Key 必须同时开启读取(Read)与交易(Trade)权限")

    settings = get_api_settings(request)
    fingerprint = compute_key_fingerprint(
        exchange=body.exchange.value,
        environment=body.env.value,
        api_key=raw_key,
        pepper=settings.key_fingerprint_pepper.get_secret_value(),
    )
    existing = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.tenant_id == ctx.tenant_id,
            ExchangeAccount.exchange == body.exchange.value,
            ExchangeAccount.env == body.env.value,
            ExchangeAccount.key_fingerprint == fingerprint,
        )
    )
    if existing is not None:
        raise ConflictError("该交易所 API Key 已绑定，请勿重复添加")

    account_id = uuid.uuid4()
    aad = build_credential_aad(
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        credential_id=str(account_id),
    )
    encrypted = await cipher.encrypt_account_fields(secret_payload, aad=aad)
    now = utc_now()

    record = ExchangeAccount(
        id=account_id,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        exchange=body.exchange.value,
        env=body.env.value,
        label=body.label.strip(),
        masked_api_key=mask_api_key(raw_key),
        key_id=encrypted.key_id,
        dek_nonce_b64=encrypted.dek_nonce_b64,
        encrypted_dek_b64=encrypted.encrypted_dek_b64,
        encrypted_key=encrypted.encrypted_key.model_dump(),
        encrypted_secret=encrypted.encrypted_secret.model_dump(),
        encrypted_passphrase=(
            encrypted.encrypted_passphrase.model_dump()
            if encrypted.encrypted_passphrase is not None
            else None
        ),
        key_fingerprint=fingerprint,
        permissions={
            "read": perm.read,
            "trade": perm.trade,
            "withdraw": False,
            "ip_restricted": perm.ip_restricted,
        },
        has_withdraw_permission=False,
        status="active",
        last_checked_at=now,
    )
    session.add(record)
    await session.flush()

    egress_ips = list(settings.platform_egress_ips)
    ip_list_text = ", ".join(egress_ips) if egress_ips else "请联系管理员获取出口 IP"
    ex_upper = body.exchange.value.upper()
    guide = (
        f"请确保已在 {ex_upper} API 设置中将平台出口 IP [{ip_list_text}] 加入白名单。"
        if not perm.ip_restricted
        else f"已检测到 IP 白名单开启，请核对已包含平台出口 IP：[{ip_list_text}]。"
    )

    logger.info(
        "exchange_account_bound",
        user_id=str(ctx.user_id),
        account_id=str(record.id),
        exchange=record.exchange,
        env=record.env,
        masked_api_key=record.masked_api_key,
    )
    return success_response(
        CreateExchangeAccountResponse(
            account=_to_account_view(record),
            platform_egress_ips=egress_ips,
            ip_whitelist_configured=perm.ip_restricted,
            ip_whitelist_guide=guide,
        ),
        message="交易所账户绑定成功（凭证已使用 AES-256-GCM 独立 DEK 分字段加密存储）",
    )


async def _read_redis_json(kv: Any, key: str) -> dict[str, Any] | None:
    if kv is None or not hasattr(kv, "get"):
        return None
    try:
        raw = await kv.get(key)
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None
    except Exception:
        return None


@router.get("", response_model=ApiResponse[list[ExchangeAccountView]])
async def list_exchange_accounts(
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[ExchangeAccountView]]:
    """查询当前用户已绑定的交易所账户列表（含真实同步健康状态与脱敏 Key）。"""
    rows = (
        await session.scalars(
            select(ExchangeAccount)
            .where(
                ExchangeAccount.tenant_id == ctx.tenant_id,
                ExchangeAccount.user_id == ctx.user_id,
            )
            .order_by(ExchangeAccount.created_at.desc())
        )
    ).all()
    kv = getattr(request.app.state, "kv_store", None) or getattr(request.app.state, "redis", None)
    views: list[ExchangeAccountView] = []
    for row in rows:
        health_doc = await _read_redis_json(kv, f"account:snapshot:{row.id}:health")
        bal_doc = await _read_redis_json(kv, f"account:snapshot:{row.id}:balances")
        pnl_doc = await _read_redis_json(kv, f"account:snapshot:{row.id}:pnl")
        wal_doc = await _read_redis_json(kv, f"account:snapshot:{row.id}:all_wallets")
        health_data = health_doc.get("data") if isinstance(health_doc, dict) else None
        bal_data = bal_doc.get("data") if isinstance(bal_doc, dict) else None
        pnl_data = pnl_doc.get("data") if isinstance(pnl_doc, dict) else None
        wal_data = wal_doc.get("data") if isinstance(wal_doc, dict) and isinstance(wal_doc.get("data"), list) else None
        bal_ts = (
            (bal_doc.get("updated_at_ms") if isinstance(bal_doc, dict) else None)
            or (pnl_doc.get("updated_at_ms") if isinstance(pnl_doc, dict) else None)
        )
        views.append(
            _to_account_view(
                row,
                health_override=health_data if isinstance(health_data, dict) else None,
                balances_data=bal_data,
                pnl_data=pnl_data if isinstance(pnl_data, dict) else None,
                all_wallets_override=wal_data,
                balances_updated_at_ms=int(bal_ts) if bal_ts is not None else None,
            )
        )
    return success_response(views)


@router.post("/{account_id}/sync", response_model=ApiResponse[dict[str, Any]])
async def trigger_exchange_account_sync(
    account_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """立即同步按钮：向 streams 服务投递即时对账命令，并返回最新交易所账户真相快照。"""
    acc = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == account_id,
            ExchangeAccount.tenant_id == ctx.tenant_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    if acc is None:
        raise NotFoundError("交易所账户不存在")

    kv = (
        getattr(request.app.state, "bot_command_redis", None)
        or getattr(request.app.state, "kv_store", None)
        or getattr(request.app.state, "redis", None)
    )
    command_dispatched = False
    if kv is not None and hasattr(kv, "xadd"):
        cmd = json.dumps(
            {
                "action": "sync_account",
                "account_id": str(acc.id),
                "user_id": str(ctx.user_id),
                "requested_at_ms": int(utc_now().timestamp() * 1000),
            },
            separators=(",", ":"),
        )
        try:
            await kv.xadd("alphalynx:streams:commands", {"command": cmd}, maxlen=10000, approximate=True)
            command_dispatched = True
        except TypeError:
            await kv.xadd("alphalynx:streams:commands", {"command": cmd})
            command_dispatched = True

    snap: dict[str, Any] = {}
    for sec in ("balances", "all_wallets", "positions", "open_orders", "bills", "health", "pnl"):
        doc = await _read_redis_json(kv, f"account:snapshot:{acc.id}:{sec}")
        snap[sec] = doc.get("data") if isinstance(doc, dict) else None
    return success_response(
        {
            "account_id": str(acc.id),
            "exchange": acc.exchange,
            "env": acc.env,
            "command_dispatched": command_dispatched,
            "snapshot": snap,
        },
        message="已触发交易所全钱包/持仓/挂单实时对账同步",
    )


@router.delete("/{account_id}", response_model=ApiResponse[dict[str, str]])
async def delete_exchange_account(
    account_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, str]]:
    """解绑并删除指定交易所账户凭证。"""
    record = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == account_id,
            ExchangeAccount.tenant_id == ctx.tenant_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    if record is None:
        raise NotFoundError("交易所账户不存在")
    await session.delete(record)
    await session.flush()
    return success_response({"deleted_id": str(account_id)}, message="交易所账户已解绑")


@router.get("/funding-diagnosis", response_model=ApiResponse[dict[str, Any]])
async def diagnose_cross_account_funding(
    required_usdt: float = Query(default=50.0, ge=0),
    account_id: str | None = Query(default=None),
    environment: str = Query(default="demo"),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """跨账户资金位置智能诊断：扫描其余账户、资金仓与未平仓挂单占用，给出直接可行建议。"""
    accounts = (
        await session.scalars(
            select(ExchangeAccount).where(ExchangeAccount.user_id == ctx.user_id)
        )
    ).all()
    vaults = (
        await session.scalars(select(Vault).where(Vault.user_id == ctx.user_id))
    ).all()
    open_orders = (
        await session.scalars(
            select(TerminalOrderRecord).where(
                TerminalOrderRecord.user_id == ctx.user_id,
                TerminalOrderRecord.status == "open",
            )
        )
    ).all()
    active_bots = (
        await session.scalars(
            select(Bot).where(Bot.user_id == ctx.user_id, Bot.status == "running")
        )
    ).all()

    locked_orders_usdt = round(
        float(sum((o.estimated_margin_usdt for o in open_orders), Decimal("0"))), 2
    )
    locked_bots_usdt = round(sum(float(b.allocated_equity_usdt or 0) for b in active_bots), 2)
    other_sources: list[dict[str, Any]] = []

    is_shadow = environment == "shadow" or account_id == "00000000-0000-0000-0000-000000000000"
    active_avail = max(0.0, 10000.0 - locked_bots_usdt) if is_shadow else 0.0

    for acc in accounts:
        # 仅读取真实对账同步到的净值；绝不使用假 500U 默认值
        perm = dict(acc.permissions or {})
        bal = float(perm.get("cached_equity_usdt") or 0.0)
        if account_id and str(acc.id) == account_id:
            active_avail = max(0.0, bal - locked_orders_usdt)
        elif bal > 0:
            other_sources.append(
                {
                    "type": "exchange_account",
                    "id": str(acc.id),
                    "label": f"{acc.exchange.upper()} {acc.label} ({acc.env})",
                    "available_usdt": round(bal, 2),
                    "hint": "可切换到该账户或在交易所端将资金划转至交易账户",
                }
            )

    for v in vaults:
        avail_v = float(getattr(v, "available_budget_usdt", 0) or 0)
        if avail_v > 0:
            other_sources.append(
                {
                    "type": "vault",
                    "id": str(v.id),
                    "label": f"资金仓 · {v.name}",
                    "available_usdt": round(avail_v, 2),
                    "hint": "资金仓中仍有可用预算未分配",
                }
            )

    if not is_shadow:
        other_sources.append(
            {
                "type": "shadow",
                "id": "00000000-0000-0000-0000-000000000000",
                "label": "系统内置 10,000 模拟 U（影子盘）",
                "available_usdt": round(max(0.0, 10000.0 - locked_bots_usdt), 2),
                "hint": "可免划转直接先用 10,000 模拟 U 测试策略",
            }
        )

    sufficient = active_avail >= required_usdt
    suggested_max = max(0.0, round(active_avail, 2))
    parts: list[str] = []
    if not sufficient:
        parts.append(
            f"当前所选账户可用约 {suggested_max:.2f} U，低于本次需求 {required_usdt:.2f} U。"
        )
        if locked_orders_usdt > 0:
            parts.append(f"其中有未成交挂单占用 {locked_orders_usdt:.2f} U。")
        if other_sources:
            top = other_sources[0]
            parts.append(f"检测到您的「{top['label']}」还有 {top['available_usdt']:.2f} U 可用。")
    else:
        parts.append(f"资金充足：当前可用 {active_avail:.2f} U，可正常启动 {required_usdt:.2f} U。")

    return success_response(
        {
            "sufficient": sufficient,
            "required_usdt": required_usdt,
            "active_available_usdt": round(active_avail, 2),
            "locked_orders_usdt": locked_orders_usdt,
            "suggested_max_usdt": suggested_max,
            "other_sources": other_sources,
            "human_message": "".join(parts),
        }
    )


@router.get("/equity-curve", response_model=ApiResponse[dict[str, Any]])
async def get_user_equity_curve(
    range_key: str = Query(default="7d", alias="range"),
    environment: str | None = Query(default=None),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """获取当前用户的真实账户净值时间序列曲线（按环境筛选最新 EquitySnapshot 时序快照）。"""
    from datetime import timedelta
    from alphalynx_shared.db.models import EquitySnapshot

    range_days = {"1d": 1, "7d": 7, "30d": 30, "90d": 90}.get(range_key, 7)
    cutoff = utc_now() - timedelta(days=range_days)
    env_filter = environment.strip().lower() if environment else None

    scoped_accounts: list[ExchangeAccount] = []
    if env_filter and env_filter != "shadow":
        scoped_accounts = list(
            (
                await session.scalars(
                    select(ExchangeAccount).where(
                        ExchangeAccount.user_id == ctx.user_id,
                        ExchangeAccount.env == env_filter,
                        ExchangeAccount.status == "active",
                    )
                )
            ).all()
        )
        scoped_ids = [a.id for a in scoped_accounts]
        user_snaps = (
            list(
                reversed(
                    (
                        await session.scalars(
                            select(EquitySnapshot)
                            .where(
                                EquitySnapshot.user_id == ctx.user_id,
                                EquitySnapshot.scope == "account",
                                EquitySnapshot.account_id.in_(scoped_ids),
                                EquitySnapshot.snapshot_at >= cutoff,
                            )
                            .order_by(EquitySnapshot.snapshot_at.desc())
                            .limit(800)
                        )
                    ).all()
                )
            )
            if scoped_ids
            else []
        )
    else:
        user_snaps = list(
            reversed(
                (
                    await session.scalars(
                        select(EquitySnapshot)
                        .where(
                            EquitySnapshot.user_id == ctx.user_id,
                            EquitySnapshot.scope == "user",
                            EquitySnapshot.snapshot_at >= cutoff,
                        )
                        .order_by(EquitySnapshot.snapshot_at.desc())
                        .limit(400)
                    )
                ).all()
            )
        )

        if not user_snaps:
            user_snaps = list(
                reversed(
                    (
                        await session.scalars(
                            select(EquitySnapshot)
                            .where(
                                EquitySnapshot.user_id == ctx.user_id,
                                EquitySnapshot.scope == "account",
                                EquitySnapshot.snapshot_at >= cutoff,
                            )
                            .order_by(EquitySnapshot.snapshot_at.desc())
                            .limit(400)
                        )
                    ).all()
                )
            )

    points: list[dict[str, Any]] = []
    # 当同一分钟存在多个 account 快照时按分钟桶聚合净值
    by_bucket: dict[int, dict[str, float]] = {}
    for snap in user_snaps:
        ts_sec = int(snap.snapshot_at.timestamp())
        bucket = (ts_sec // 60) * 60
        if snap.scope == "user":
            by_bucket[bucket] = {
                "time": float(ts_sec),
                "value": float(snap.equity_usdt),
                "unrealized_pnl": float(snap.unrealized_pnl_usdt),
                "daily_pnl": float(snap.daily_pnl_usdt),
            }
        else:
            existing = by_bucket.get(bucket)
            if existing is None:
                by_bucket[bucket] = {
                    "time": float(ts_sec),
                    "value": float(snap.equity_usdt),
                    "unrealized_pnl": float(snap.unrealized_pnl_usdt),
                    "daily_pnl": float(snap.daily_pnl_usdt),
                }
            else:
                existing["value"] += float(snap.equity_usdt)
                existing["unrealized_pnl"] += float(snap.unrealized_pnl_usdt)
                existing["daily_pnl"] += float(snap.daily_pnl_usdt)

    for b_ts in sorted(by_bucket.keys()):
        row = by_bucket[b_ts]
        points.append(
            {
                "time": int(row["time"]),
                "value": round(row["value"], 2),
                "unrealized_pnl_usdt": round(row["unrealized_pnl"], 2),
                "daily_pnl_usdt": round(row["daily_pnl"], 2),
            }
        )

    # 若库内快照不足 2 点，补充当前账户真实快照起点+最新点以呈现连续实时基线
    if len(points) < 2:
        accounts = (
            scoped_accounts
            if env_filter and env_filter != "shadow"
            else (
                await session.scalars(
                    select(ExchangeAccount).where(
                        ExchangeAccount.user_id == ctx.user_id,
                        ExchangeAccount.status == "active",
                    )
                )
            ).all()
        )
        cur_eq = sum(
            float((acc.permissions or {}).get("cached_equity_usdt") or 0.0) for acc in accounts
        )
        now_sec = int(utc_now().timestamp())
        if len(points) == 1:
            if points[0]["time"] < now_sec - 30:
                points.append(
                    {
                        "time": now_sec,
                        "value": round(cur_eq if cur_eq > 0 else points[0]["value"], 2),
                        "unrealized_pnl_usdt": 0.0,
                        "daily_pnl_usdt": 0.0,
                    }
                )
        elif cur_eq > 0:
            points = [
                {
                    "time": now_sec - 3600,
                    "value": round(cur_eq, 2),
                    "unrealized_pnl_usdt": 0.0,
                    "daily_pnl_usdt": 0.0,
                },
                {
                    "time": now_sec,
                    "value": round(cur_eq, 2),
                    "unrealized_pnl_usdt": 0.0,
                    "daily_pnl_usdt": 0.0,
                },
            ]

    return success_response(
        {
            "range": range_key,
            "points": points,
        }
    )
