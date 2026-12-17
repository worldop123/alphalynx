"""交易模式配置、机器人生命周期管理与 Lynx Lab 回测任务 API 路由。"""

import importlib
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.db.models import (
    AuditLog,
    BacktestJob,
    BacktestResultRecord,
    Bot,
    BotDraft,
    BotFill,
    EquitySnapshot,
    ExchangeAccount,
    ExchangeCredential,
    RiskEvent,
    TradingModeConfig,
    TradingModeProfile,
    Vault,
)
from alphalynx_shared.enums import (
    TRADING_MODE_PRESETS,
    AccountEnvironment,
    BacktestStatus,
    BotStatus,
    CircuitBreakerAction,
    EarnSchemeCode,
    ExchangeId,
    MarketType,
    OrderSide,
    TradingMode,
    VaultStatus,
    is_l4_rocket_scheme,
)
from alphalynx_shared.exceptions import (
    AlphaLynxError,
    ErrorCode,
    NotFoundError,
    ValidationError,
)
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import HUNDRED, ONE, ZERO, ensure_utc, to_decimal, utc_now
from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.billing.entitlements import (
    check_backtest_entitlement,
    check_bot_creation_entitlement,
)
from alphalynx_api.rate_limit import get_client_ip

modes_router = APIRouter(prefix="/api/v1/trading-modes", tags=["trading-modes"])
bots_router = APIRouter(prefix="/api/v1/bots", tags=["bots"])
backtests_router = APIRouter(prefix="/api/v1/backtests", tags=["backtests"])
risk_router = APIRouter(prefix="/api/v1/risk", tags=["risk"])


def _get_engine_registry() -> Any:
    """安全获取策略注册中心（供 trading_modes 与策略校验联动）。"""
    mod = importlib.import_module("alphalynx_engine.core.registry")
    return mod.get_strategy_registry()


def _allowed_strategies_for_mode(mode_value: str) -> list[str]:
    """按交易模式读取策略元数据中允许运行的策略 key 列表。"""
    registry = _get_engine_registry()
    return list(registry.list_for_trading_mode(TradingMode(mode_value)))


def _merge_registry_strategies(current: list[str] | None, allowed: list[str]) -> list[str] | None:
    """将策略注册中心新增的兼容策略合并进已有模式配置（保留历史手工字段）。"""
    cur = list(current or [])
    missing = [s for s in allowed if s not in cur]
    if not missing and cur:
        return None
    return sorted(set(cur) | set(allowed))


_VALID_TIMEFRAMES = frozenset(
    {"smart", "auto", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
)
_ACTIVE_BOT_STATUSES = frozenset({BotStatus.RUNNING.value, BotStatus.PAPER.value})
_AUTOPILOT_POOL_SPOT = [
    "BTC/USDT",
    "ETH/USDT",
    "SOL/USDT",
    "BNB/USDT",
    "XRP/USDT",
    "DOGE/USDT",
    "AVAX/USDT",
    "LINK/USDT",
]
_AUTOPILOT_POOL_DERIV = [
    "BTC/USDT:USDT",
    "ETH/USDT:USDT",
    "SOL/USDT:USDT",
    "BNB/USDT:USDT",
    "XRP/USDT:USDT",
    "DOGE/USDT:USDT",
    "AVAX/USDT:USDT",
    "LINK/USDT:USDT",
]


def _normalize_symbol_key(symbol: str) -> str:
    """将 BTC/USDT:USDT、BTC-USDT-SWAP、BTCUSDT 归一化为可比较标的键。"""
    s = (symbol or "").strip().upper()
    if "/" in s:
        base, rest = s.split("/", 1)
        quote = rest.split(":", 1)[0]
        return f"{base}{quote}".replace("-", "").replace("_", "")
    cleaned = s.replace("-", "").replace("_", "")
    for suffix in ("SWAP", "PERP"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
    return cleaned


def _validate_timeframe_param(strategy_params: dict[str, Any] | None) -> None:
    """校验可选 K 线周期参数（支持 smart/auto 智能自适应周期及标准 1m-1d 周期）。"""
    if not isinstance(strategy_params, dict):
        return
    raw_tf = strategy_params.get("timeframe")
    if raw_tf is None or str(raw_tf).strip() == "":
        return
    tf = str(raw_tf).strip().lower()
    if tf not in _VALID_TIMEFRAMES:
        raise ValidationError(
            f"不支持的 K 线周期 {raw_tf!r}，可选值：{', '.join(sorted(_VALID_TIMEFRAMES))}"
        )


async def _ensure_unique_bot_name(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    desired_name: str,
    exclude_bot_id: uuid.UUID | None = None,
) -> str:
    """确保同一用户的机器人名称互不重复，自动追加序号后缀。"""
    base = (desired_name or "AlphaLynx Bot").strip()[:112] or "AlphaLynx Bot"
    rows = (
        await session.scalars(select(Bot.id, Bot.name).where(Bot.user_id == user_id))
    ).all()
    stmt = select(Bot).where(Bot.user_id == user_id)
    if exclude_bot_id is not None:
        stmt = stmt.where(Bot.id != exclude_bot_id)
    existing_names = {(b.name or "").strip().lower() for b in (await session.scalars(stmt)).all()}
    _ = rows
    if base.lower() not in existing_names:
        return base
    for idx in range(2, 200):
        candidate = f"{base[:110]} #{idx}"
        if candidate.lower() not in existing_names:
            return candidate
    return f"{base[:104]}-{uuid.uuid4().hex[:6]}"


async def _collect_active_account_symbols(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    credential_id: uuid.UUID | None,
    exchange_account_id: uuid.UUID | None,
    exchange: str,
    environment: str,
    exclude_bot_id: uuid.UUID | None = None,
) -> dict[str, Bot]:
    """收集同一交易所账户下已处于运行/模拟运行中的全部占坑交易对映射。"""
    if str(environment or "").strip().lower() == AccountEnvironment.SHADOW.value:
        return {}
    stmt = select(Bot).where(
        Bot.user_id == user_id,
        Bot.exchange == exchange,
        Bot.environment == environment,
        Bot.status.in_(list(_ACTIVE_BOT_STATUSES)),
    )
    if exclude_bot_id is not None:
        stmt = stmt.where(Bot.id != exclude_bot_id)
    rows = (await session.scalars(stmt)).all()
    taken: dict[str, Bot] = {}
    for other in rows:
        same_scope = False
        if exchange_account_id is not None and other.exchange_account_id is not None:
            same_scope = other.exchange_account_id == exchange_account_id
        elif credential_id is not None:
            same_scope = other.credential_id == credential_id
        if not same_scope:
            continue
        other_syms = list(other.symbols_json or ([other.symbol] if other.symbol else []))
        for sym in other_syms:
            key = _normalize_symbol_key(sym)
            if key and key not in taken:
                taken[key] = other
    return taken


async def ensure_trading_modes_seeded(session: AsyncSession) -> list[TradingModeConfig]:
    """幂等初始化 PROJECT_SPEC 全部 7 种平台级交易模式配置表行。"""
    existing = {row.mode: row for row in (await session.scalars(select(TradingModeConfig))).all()}
    steady = TRADING_MODE_PRESETS[TradingMode.STEADY]
    created_any = False

    for spec in TRADING_MODE_PRESETS.values():
        allowed = _allowed_strategies_for_mode(spec.mode.value)
        if spec.mode.value in existing:
            row = existing[spec.mode.value]
            merged = _merge_registry_strategies(row.allowed_strategies, allowed)
            if merged is not None:
                row.allowed_strategies = merged
                created_any = True
            continue
        row = TradingModeConfig(
            mode=spec.mode.value,
            label_zh=spec.label_zh,
            max_leverage=spec.max_leverage,
            risk_per_trade_pct=spec.risk_per_trade_pct,
            daily_loss_limit_pct=spec.daily_loss_limit_pct,
            max_drawdown_limit_pct=spec.max_drawdown_limit_pct,
            allowed_strategies=allowed,
            circuit_breaker_action=CircuitBreakerAction.STOP_NEW_ORDERS.value,
            is_circuit_breaker_enabled=True,
            enabled_by_default=spec.enabled_by_default,
            max_equity_usdt=spec.max_equity_usdt,
            requires_risk_disclosure=spec.requires_risk_disclosure,
            description=f"{spec.label_zh}模式（系统默认风控参数）",
        )
        session.add(row)
        existing[row.mode] = row
        created_any = True

    for extra_mode, label in (
        (TradingMode.AI_MANAGED.value, "AI 托管"),
        (TradingMode.CUSTOM.value, "自定义"),
    ):
        allowed = _allowed_strategies_for_mode(extra_mode)
        if extra_mode in existing:
            row = existing[extra_mode]
            merged = _merge_registry_strategies(row.allowed_strategies, allowed)
            if merged is not None:
                row.allowed_strategies = merged
                created_any = True
            continue
        row = TradingModeConfig(
            mode=extra_mode,
            label_zh=label,
            max_leverage=steady.max_leverage,
            risk_per_trade_pct=steady.risk_per_trade_pct,
            daily_loss_limit_pct=steady.daily_loss_limit_pct,
            max_drawdown_limit_pct=steady.max_drawdown_limit_pct,
            allowed_strategies=allowed,
            circuit_breaker_action=CircuitBreakerAction.STOP_NEW_ORDERS.value,
            is_circuit_breaker_enabled=True,
            enabled_by_default=True,
            max_equity_usdt=None,
            requires_risk_disclosure=False,
            description=f"{label}模式（日亏损与总回撤熔断不可关闭）",
        )
        session.add(row)
        existing[row.mode] = row
        created_any = True

    if created_any:
        await session.flush()

    order = [m.value for m in TradingMode]
    return sorted(
        existing.values(),
        key=lambda item: order.index(item.mode) if item.mode in order else 999,
    )


def trading_mode_config_to_dict(row: TradingModeConfig) -> dict[str, Any]:
    """序列化平台级 trading_modes 表配置记录。"""
    return {
        "id": str(row.id),
        "mode": row.mode,
        "label_zh": row.label_zh,
        "max_leverage": format(row.max_leverage, "f"),
        "risk_per_trade_pct": format(row.risk_per_trade_pct, "f"),
        "daily_loss_limit_pct": format(row.daily_loss_limit_pct, "f"),
        "max_drawdown_limit_pct": format(row.max_drawdown_limit_pct, "f"),
        "allowed_strategies": list(row.allowed_strategies or []),
        "circuit_breaker_action": row.circuit_breaker_action,
        "is_circuit_breaker_enabled": row.is_circuit_breaker_enabled,
        "enabled_by_default": row.enabled_by_default,
        "max_equity_usdt": (
            format(row.max_equity_usdt, "f") if row.max_equity_usdt is not None else None
        ),
        "requires_risk_disclosure": row.requires_risk_disclosure,
        "description": row.description,
    }


# --- 交易模式风控配置 ---


class CreateTradingModeProfileRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    mode: TradingMode = TradingMode.STEADY
    max_leverage: str | None = None
    risk_per_trade_pct: str | None = None
    daily_loss_limit_pct: str | None = None
    max_drawdown_limit_pct: str | None = None
    allowed_strategies: list[str] = Field(default_factory=list)
    is_circuit_breaker_enabled: bool = True
    # 极限模式专属前置条件
    extreme_mode_enabled: bool = False
    extreme_risk_acknowledged: bool = False
    declared_equity_usdt: str | None = None
    is_default: bool = False


def _profile_to_dict(p: TradingModeProfile) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "name": p.name,
        "mode": p.mode,
        "max_leverage": format(p.max_leverage, "f"),
        "risk_per_trade_pct": format(p.risk_per_trade_pct, "f"),
        "daily_loss_limit_pct": format(p.daily_loss_limit_pct, "f"),
        "max_drawdown_limit_pct": format(p.max_drawdown_limit_pct, "f"),
        "allowed_strategies": p.allowed_strategies,
        "is_circuit_breaker_enabled": p.is_circuit_breaker_enabled,
        "is_default": p.is_default,
    }


@modes_router.post(
    "/profiles",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def create_trading_mode_profile(
    body: CreateTradingModeProfileRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """创建或自定义交易模式风控配置（任何模式下均不可关闭熔断）。"""
    if not body.is_circuit_breaker_enabled:
        raise ValidationError("日亏损熔断和总回撤熔断在任何模式下都不可关闭")

    preset = TRADING_MODE_PRESETS.get(body.mode)
    extreme_ack_at: datetime | None = None

    if body.mode == TradingMode.EXTREME:
        if not body.extreme_mode_enabled or not body.extreme_risk_acknowledged:
            raise AlphaLynxError(
                "极限模式默认关闭，必须显式启用并签署风险告知书",
                code=ErrorCode.EXTREME_MODE_NOT_ELIGIBLE,
                http_status=400,
            )
        if body.declared_equity_usdt is None:
            raise AlphaLynxError(
                "启用极限模式必须提供账户权益校验（限 ≤ 200U）",
                code=ErrorCode.EXTREME_MODE_NOT_ELIGIBLE,
                http_status=400,
            )
        equity = to_decimal(body.declared_equity_usdt)
        if equity > Decimal("200"):
            raise AlphaLynxError(
                "极限模式仅限账户权益 ≤ 200U",
                code=ErrorCode.EXTREME_MODE_NOT_ELIGIBLE,
                http_status=400,
            )
        extreme_ack_at = utc_now()

    if preset is not None:
        max_lev = preset.max_leverage
        risk_pct = preset.risk_per_trade_pct
        daily_lim = preset.daily_loss_limit_pct
        dd_lim = preset.max_drawdown_limit_pct
    else:
        steady = TRADING_MODE_PRESETS[TradingMode.STEADY]
        max_lev = to_decimal(body.max_leverage) if body.max_leverage else steady.max_leverage
        risk_pct = (
            to_decimal(body.risk_per_trade_pct)
            if body.risk_per_trade_pct
            else steady.risk_per_trade_pct
        )
        daily_lim = (
            to_decimal(body.daily_loss_limit_pct)
            if body.daily_loss_limit_pct
            else steady.daily_loss_limit_pct
        )
        dd_lim = (
            to_decimal(body.max_drawdown_limit_pct)
            if body.max_drawdown_limit_pct
            else steady.max_drawdown_limit_pct
        )
        if daily_lim <= ZERO or dd_lim <= ZERO:
            raise ValidationError("日亏损熔断%和总回撤熔断%必须大于 0")
        if max_lev < ONE or max_lev > Decimal("20"):
            raise ValidationError("最大杠杆必须在 1x 到 20x 之间")

    allowed_list = (
        list(body.allowed_strategies)
        if body.allowed_strategies
        else _allowed_strategies_for_mode(body.mode.value)
    )
    if body.allowed_strategies and body.mode != TradingMode.CUSTOM:
        registry_keys = {s["key"] for s in _get_engine_registry().list_strategies()}
        mode_allowed = set(_allowed_strategies_for_mode(body.mode.value))
        disallowed = [
            key
            for key in body.allowed_strategies
            if key in registry_keys and key not in mode_allowed
        ]
        if disallowed:
            raise ValidationError(
                f"交易模式 {body.mode.value} 不允许配置策略: {', '.join(disallowed)}"
            )

    profile = TradingModeProfile(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        name=body.name.strip(),
        mode=body.mode.value,
        max_leverage=max_lev,
        risk_per_trade_pct=risk_pct,
        daily_loss_limit_pct=daily_lim,
        max_drawdown_limit_pct=dd_lim,
        allowed_strategies=allowed_list,
        is_circuit_breaker_enabled=True,
        extreme_risk_acknowledged_at=extreme_ack_at,
        is_default=body.is_default,
    )
    session.add(profile)
    await session.flush()
    return success_response(_profile_to_dict(profile))


@modes_router.get("/profiles", response_model=ApiResponse[list[dict[str, Any]]])
async def list_trading_mode_profiles(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(TradingModeProfile)
            .where(TradingModeProfile.user_id == ctx.user_id)
            .order_by(TradingModeProfile.created_at.desc())
        )
    ).all()
    return success_response([_profile_to_dict(p) for p in rows])


# --- 交易机器人管理 ---


class CreateBotRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    credential_id: uuid.UUID
    profile_id: uuid.UUID
    exchange: ExchangeId
    environment: AccountEnvironment = AccountEnvironment.DEMO
    market_type: MarketType = MarketType.LINEAR_PERP
    symbol: str = Field(min_length=3, max_length=64)
    strategy_code: str = Field(min_length=2, max_length=64)
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    allocated_equity_usdt: str = "1000"
    vault_id: uuid.UUID | None = None
    earn_scheme: EarnSchemeCode | None = None
    universe_config_json: dict[str, Any] | None = None
    dynamic_position_config: dict[str, Any] | None = None
    symbols_json: list[str] = Field(default_factory=list)
    tags_json: list[str] = Field(default_factory=list)
    notification_mode: Literal["smart_summary", "realtime"] = "smart_summary"


def _normalize_dynamic_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    from alphalynx_engine.execution.dynamic_harvest import DynamicPositionConfig

    cfg = DynamicPositionConfig.model_validate(raw or {})
    return cfg.model_dump(mode="json")


def _compute_bot_net_pnl_summary(b: Bot) -> dict[str, Any]:
    dyn = dict(getattr(b, "dynamic_position_config_json", None) or {})
    entry_bps = Decimal(str(dyn.get("entry_fee_bps", "5.0")))
    exit_bps = Decimal(str(dyn.get("exit_fee_bps", "5.0")))
    slip_bps = Decimal(str(dyn.get("estimated_slippage_bps", "3.0")))
    buf_pct = Decimal(str(dyn.get("breakeven_buffer_pct", "0.05")))
    basis = abs(b.current_equity_usdt) if b.current_equity_usdt > ZERO else abs(b.allocated_equity_usdt)
    has_exposure = (b.status == BotStatus.RUNNING.value) or (b.unrealized_pnl_usdt != ZERO)
    est_exit_fee = (basis * exit_bps / Decimal("10000")) if has_exposure else ZERO
    est_slip = (basis * slip_bps / Decimal("10000")) if has_exposure else ZERO
    realized_u = b.realized_pnl_usdt
    gross_u = b.unrealized_pnl_usdt
    actual_fees_u = abs(b.total_fees_usdt)
    # BotPnlTracker 中 total_funding_usdt 正数为支付资金费成本，负数为收取资金费收益
    funding_cost_u = b.total_funding_usdt
    total_net_u = realized_u + gross_u - actual_fees_u - funding_cost_u
    open_close_net_u = gross_u - est_exit_fee - est_slip
    est_close_net_u = total_net_u - est_exit_fee - est_slip
    roundtrip_drag_pct = ((entry_bps + exit_bps + slip_bps) / Decimal("100")) + buf_pct
    return {
        "realized_pnl_usdt": format(realized_u.quantize(Decimal("0.0001")), "f"),
        "gross_unrealized_pnl_usdt": format(gross_u, "f"),
        "actual_fees_usdt": format(actual_fees_u, "f"),
        "est_exit_fee_usdt": format(est_exit_fee.quantize(Decimal("0.0001")), "f"),
        "est_slippage_usdt": format(est_slip.quantize(Decimal("0.0001")), "f"),
        "total_funding_usdt": format(funding_cost_u, "f"),
        "total_net_pnl_usdt": format(total_net_u.quantize(Decimal("0.0001")), "f"),
        "open_close_net_usdt": format(open_close_net_u.quantize(Decimal("0.0001")), "f"),
        "net_pnl_usdt": format(total_net_u.quantize(Decimal("0.0001")), "f"),
        "est_close_net_usdt": format(est_close_net_u.quantize(Decimal("0.0001")), "f"),
        "breakeven_threshold_pct": format(roundtrip_drag_pct.quantize(Decimal("0.01")), "f"),
    }


def _bot_to_dict(
    b: Bot,
    *,
    sync_health: dict[str, Any] | None = None,
    open_orders: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    dyn_raw = getattr(b, "dynamic_position_config_json", None)
    is_shadow = b.environment == AccountEnvironment.SHADOW.value
    data_source = "local_shadow" if is_shadow else f"{b.exchange}_{b.environment}_exchange"
    return {
        "id": str(b.id),
        "name": b.name,
        "exchange": b.exchange,
        "environment": b.environment,
        "mode": b.mode,
        "exchange_account_id": str(b.exchange_account_id) if b.exchange_account_id else None,
        "credential_id": str(b.credential_id) if b.credential_id else None,
        "is_simulated": (b.environment != AccountEnvironment.LIVE.value),
        "is_shadow": is_shadow,
        "data_source": data_source,
        "exchange_ws_status": (
            "shadow" if is_shadow else str((sync_health or {}).get("ws_status") or "unknown")
        ),
        "last_sync_at_ms": (sync_health or {}).get("last_reconcile_ts_ms")
        or (sync_health or {}).get("last_msg_ts_ms"),
        "open_orders": open_orders if open_orders is not None else [],
        "market_type": b.market_type,
        "symbol": b.symbol,
        "symbols": list(b.symbols_json or ([b.symbol] if b.symbol else [])),
        "strategy_code": b.strategy_code,
        "strategy_params": dict(b.strategy_params or {}),
        "trading_mode": b.trading_mode,
        "status": b.status,
        "allocated_equity_usdt": format(b.allocated_equity_usdt, "f"),
        "current_equity_usdt": format(b.current_equity_usdt, "f"),
        "daily_pnl_usdt": format(b.daily_pnl_usdt, "f"),
        "realized_pnl_usdt": format(b.realized_pnl_usdt, "f"),
        "unrealized_pnl_usdt": format(b.unrealized_pnl_usdt, "f"),
        "total_fees_usdt": format(b.total_fees_usdt, "f"),
        "total_funding_usdt": format(b.total_funding_usdt, "f"),
        "net_pnl_summary": _compute_bot_net_pnl_summary(b),
        "total_return_pct": format(b.total_return_pct, "f"),
        "max_drawdown_pct": format(b.max_drawdown_pct, "f"),
        "vault_id": str(b.vault_id) if b.vault_id else None,
        "earn_scheme": b.earn_scheme,
        "tags": list(getattr(b, "tags_json", None) or []),
        "is_pinned": bool(getattr(b, "is_pinned", False)),
        "source_bot_id": str(b.source_bot_id) if getattr(b, "source_bot_id", None) else None,
        "notification_mode": getattr(b, "notification_mode", "smart_summary"),
        "universe_config": getattr(b, "universe_config_json", None),
        "dynamic_position_config": _normalize_dynamic_config(dyn_raw),
        "created_at": b.created_at.isoformat() if b.created_at else None,
    }


@bots_router.post(
    "", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def create_bot(
    body: CreateBotRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """创建量化交易机器人（绑定风控模式与交易所账户环境）。"""
    linked_acc = await session.scalar(
        select(ExchangeAccount).where(
            ExchangeAccount.id == body.credential_id,
            ExchangeAccount.user_id == ctx.user_id,
        )
    )
    cred = await session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.id == body.credential_id,
            ExchangeCredential.user_id == ctx.user_id,
        )
    )
    if linked_acc is None and cred is not None and cred.key_fingerprint.startswith("acct:"):
        raw_acc_id = cred.key_fingerprint.split("acct:", 1)[1].strip()
        try:
            linked_acc = await session.scalar(
                select(ExchangeAccount).where(
                    ExchangeAccount.id == uuid.UUID(raw_acc_id),
                    ExchangeAccount.user_id == ctx.user_id,
                )
            )
        except Exception:
            linked_acc = None
    if linked_acc is None and body.environment != AccountEnvironment.SHADOW:
        linked_acc = await session.scalar(
            select(ExchangeAccount).where(
                ExchangeAccount.user_id == ctx.user_id,
                ExchangeAccount.exchange == body.exchange.value,
                ExchangeAccount.env == body.environment.value,
                ExchangeAccount.status == "active",
            )
        )

    if cred is None:
        # 兼容前端选择 ExchangeAccount 或影子盘零门槛体验模式
        acc = linked_acc
        cred_ex = acc.exchange if acc is not None else body.exchange.value
        cred_env = acc.env if acc is not None else body.environment.value
        cred_label = acc.label if acc is not None else f"{cred_ex.upper()} 模拟体验账户"
        cred_fp = (
            f"shadow:{ctx.user_id}:{cred_ex}:{cred_env}"
            if acc is None
            else f"acct:{acc.id}"
        )
        cred = await session.scalar(
            select(ExchangeCredential).where(
                ExchangeCredential.tenant_id == ctx.tenant_id,
                ExchangeCredential.exchange == cred_ex,
                ExchangeCredential.environment == cred_env,
                ExchangeCredential.key_fingerprint == cred_fp,
            )
        )
        if cred is None and (acc is not None or body.environment == AccountEnvironment.SHADOW):
            cred = ExchangeCredential(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                exchange=cred_ex,
                environment=cred_env,
                label=cred_label,
                masked_api_key=acc.masked_api_key if acc is not None else "shdw****demo",
                key_fingerprint=cred_fp,
                encrypted_envelope={"provider": "acct_link" if acc is not None else "shadow_link"},
                permissions={"read": True, "trade": True, "withdraw": False},
                has_withdraw_permission=False,
                ws_status="connected",
            )
            session.add(cred)
            await session.flush()
    if cred is None:
        raise NotFoundError("未找到绑定的交易所凭证")

    profile = await session.scalar(
        select(TradingModeProfile).where(
            TradingModeProfile.id == body.profile_id,
            TradingModeProfile.user_id == ctx.user_id,
        )
    )
    if profile is None:
        raise NotFoundError("未找到交易模式风控配置")

    strategy_code = body.strategy_code.strip()
    if profile.allowed_strategies and strategy_code not in profile.allowed_strategies:
        raise ValidationError(f"当前交易模式不允许策略 {strategy_code}")

    registry = _get_engine_registry()
    registry_keys = {s["key"] for s in registry.list_strategies()}
    _validate_timeframe_param(body.strategy_params)
    if strategy_code in registry_keys:
        strategy_cls = registry.get_strategy_class(strategy_code)
        mode_enum = TradingMode(profile.mode)
        if (
            mode_enum != TradingMode.CUSTOM
            and mode_enum not in strategy_cls.metadata.allowed_trading_modes
        ):
            raise ValidationError(f"策略 {strategy_code} 不支持在 {profile.mode} 交易模式下运行")
        if body.strategy_params:
            try:
                strategy_cls.params_model.model_validate(body.strategy_params)
            except PydanticValidationError as exc:
                raise ValidationError(f"策略参数校验失败: {exc.errors()}") from exc

    if strategy_code == "cross_exchange_arbitrage":
        bound_exchanges = (
            await session.scalars(
                select(ExchangeCredential.exchange).where(
                    ExchangeCredential.user_id == ctx.user_id,
                    ExchangeCredential.is_active.is_(True),
                )
            )
        ).all()
        if len(set(bound_exchanges)) < 2:
            raise ValidationError("跨交易所价差套利需至少绑定两个不同交易所的启用 API Key")

    alloc = to_decimal(body.allocated_equity_usdt)
    if alloc <= ZERO:
        raise ValidationError("机器人分配资金必须大于 0")
    if profile.mode == TradingMode.EXTREME.value and alloc > Decimal("200"):
        raise ValidationError("极限模式下机器人分配权益不得超过 200U")

    eff_scheme = body.earn_scheme.value if body.earn_scheme is not None else None
    if body.vault_id is not None:
        vault = await session.scalar(
            select(Vault).where(Vault.id == body.vault_id, Vault.user_id == ctx.user_id)
        )
        if vault is None:
            raise NotFoundError("未找到绑定的资金仓")
        if vault.status == VaultStatus.COOLING_DOWN.value:
            raise ValidationError("所选资金仓正处于冷静期锁定中，禁止挂接新机器人")
        if eff_scheme is None:
            eff_scheme = vault.scheme_code
        if alloc > vault.available_budget_usdt:
            raise ValidationError("机器人分配资金超过资金仓当前可用预算（不含利润保险箱锁定额度）")
        if is_l4_rocket_scheme(vault.scheme_code) and vault.risk_acknowledged_at is None:
            raise ValidationError("L4 火箭仓尚未签署高风险告知确认")

    await check_bot_creation_entitlement(
        session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        environment=body.environment.value,
        market_type=body.market_type.value,
        strategy_code=strategy_code,
    )

    unique_name = await _ensure_unique_bot_name(
        session, user_id=ctx.user_id, desired_name=body.name
    )
    bot = Bot(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        credential_id=cred.id,
        exchange_account_id=linked_acc.id if linked_acc is not None else None,
        profile_id=profile.id,
        name=unique_name,
        exchange=body.exchange.value,
        environment=body.environment.value,
        market_type=body.market_type.value,
        symbol=body.symbol.strip(),
        strategy_code=body.strategy_code.strip(),
        trading_mode=profile.mode,
        status=BotStatus.DRAFT.value,
        strategy_params=body.strategy_params,
        allocated_equity_usdt=alloc,
        current_equity_usdt=alloc,
        peak_equity_usdt=alloc,
        daily_pnl_usdt=ZERO,
        vault_id=body.vault_id,
        earn_scheme=eff_scheme,
        symbols_json=body.symbols_json or [body.symbol.strip()],
        universe_config_json=body.universe_config_json,
        dynamic_position_config_json=_normalize_dynamic_config(body.dynamic_position_config)
        if body.dynamic_position_config is not None
        else None,
        tags_json=body.tags_json,
        notification_mode=body.notification_mode,
    )
    session.add(bot)
    await session.flush()
    return success_response(_bot_to_dict(bot))


@bots_router.get("", response_model=ApiResponse[list[dict[str, Any]]])
async def list_bots(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(Bot)
            .where(Bot.user_id == ctx.user_id)
            .order_by(Bot.is_pinned.desc(), Bot.created_at.desc())
        )
    ).all()
    return success_response([_bot_to_dict(b) for b in rows])


def _market_bucket(raw: str | None) -> str:
    s = str(raw or "linear_perp").strip().lower()
    if s == "spot":
        return "spot"
    if "option" in s:
        return "options"
    return "perp"


def _resolve_date_window(
    preset: str,
    start_date: str | None,
    end_date: str | None,
    tz_offset_minutes: int,
) -> tuple[datetime, datetime, str, str, str]:
    """按用户本地时区解析 今天/昨天/7d/30d/all/custom 的精确 UTC 时间窗。"""
    now_utc = utc_now()
    tz_delta = timedelta(minutes=max(-720, min(840, tz_offset_minutes)))
    now_local = now_utc + tz_delta
    today_local_start = datetime(now_local.year, now_local.month, now_local.day, tzinfo=UTC)

    p = str(preset or "today").strip().lower()
    if p == "yesterday":
        s_loc = today_local_start - timedelta(days=1)
        e_loc = today_local_start - timedelta(microseconds=1)
    elif p == "7d":
        s_loc = today_local_start - timedelta(days=6)
        e_loc = now_local
    elif p == "30d":
        s_loc = today_local_start - timedelta(days=29)
        e_loc = now_local
    elif p == "all":
        s_loc = datetime(2020, 1, 1, tzinfo=UTC)
        e_loc = now_local
    elif p == "custom" and start_date and end_date:
        try:
            sd = datetime.strptime(start_date.strip(), "%Y-%m-%d").replace(tzinfo=UTC)
            ed = datetime.strptime(end_date.strip(), "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, microsecond=999000, tzinfo=UTC
            )
            if ed < sd:
                sd, ed = ed.replace(hour=0, minute=0, second=0, microsecond=0), sd.replace(
                    hour=23, minute=59, second=59, microsecond=999000
                )
            s_loc, e_loc = sd, ed
        except ValueError:
            p = "today"
            s_loc = today_local_start
            e_loc = now_local
    else:
        p = "today"
        s_loc = today_local_start
        e_loc = now_local

    return (
        s_loc - tz_delta,
        e_loc - tz_delta,
        p,
        s_loc.strftime("%Y-%m-%d"),
        e_loc.strftime("%Y-%m-%d"),
    )


@bots_router.get("/overview-analytics", response_model=ApiResponse[dict[str, Any]])
async def get_bots_overview_analytics(
    preset: str = Query(default="today"),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    environment: str | None = Query(default=None),
    market_type: str = Query(default="all"),
    bot_id: str | None = Query(default=None),
    tz_offset_minutes: int = Query(default=480),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """总览按今天/昨天/近7天/近30天/自定义日期、分市场（现货/合约/期权）及单机器人精确统计。"""
    start_utc, end_utc, norm_preset, eff_start_date, eff_end_date = _resolve_date_window(
        preset, start_date, end_date, tz_offset_minutes
    )

    stmt = select(Bot).where(Bot.user_id == ctx.user_id)
    env_norm = environment.strip().lower() if environment else None
    if env_norm:
        stmt = stmt.where(Bot.environment == env_norm)
    all_env_bots = list((await session.scalars(stmt.order_by(Bot.created_at.desc()))).all())

    mkt_filter = str(market_type or "all").strip().lower()
    if bot_id and bot_id != "all":
        try:
            bid_uuid = uuid.UUID(bot_id)
            scoped_bots = [b for b in all_env_bots if b.id == bid_uuid]
        except ValueError:
            scoped_bots = []
    elif mkt_filter in {"spot", "perp", "options"}:
        scoped_bots = [b for b in all_env_bots if _market_bucket(b.market_type) == mkt_filter]
    else:
        scoped_bots = all_env_bots

    scoped_ids = [b.id for b in scoped_bots]
    fills_in_window: list[BotFill] = []
    if scoped_ids:
        fills_in_window = list(
            (
                await session.scalars(
                    select(BotFill)
                    .where(
                        BotFill.user_id == ctx.user_id,
                        BotFill.bot_id.in_(scoped_ids),
                        BotFill.executed_at >= start_utc,
                        BotFill.executed_at <= end_utc,
                    )
                    .order_by(BotFill.executed_at.asc())
                )
            ).all()
        )

    fills_by_bot: dict[uuid.UUID, list[BotFill]] = {}
    for fl in fills_in_window:
        if fl.bot_id is not None:
            fills_by_bot.setdefault(fl.bot_id, []).append(fl)

    def _fee_to_usdt(fl: BotFill) -> Decimal:
        ccy = str(fl.fee_currency or "USDT").strip().upper()
        amt = abs(fl.fee or ZERO)
        if ccy in {"USDT", "USDC", "USD", "USDG"}:
            return amt
        return amt * (fl.price or ZERO)

    def _empty_bucket() -> dict[str, Any]:
        return {
            "bots_count": 0,
            "running_count": 0,
            "allocated_usdt": ZERO,
            "current_equity_usdt": ZERO,
            "period_fills": 0,
            "period_buy_fills": 0,
            "period_sell_fills": 0,
            "period_closed_fills": 0,
            "period_win_fills": 0,
            "period_turnover_usdt": ZERO,
            "period_realized_pnl_usdt": ZERO,
            "period_gross_profit_usdt": ZERO,
            "period_gross_loss_usdt": ZERO,
            "period_fees_usdt": ZERO,
            "period_net_pnl_usdt": ZERO,
            "cumulative_realized_usdt": ZERO,
            "cumulative_unrealized_usdt": ZERO,
            "cumulative_fees_usdt": ZERO,
            "cumulative_funding_usdt": ZERO,
            "cumulative_net_pnl_usdt": ZERO,
        }

    # 按市场全量统计（保留在同环境下的现货/合约/期权分市场对照）
    by_market_acc: dict[str, dict[str, Any]] = {
        "spot": _empty_bucket(),
        "perp": _empty_bucket(),
        "options": _empty_bucket(),
    }
    all_env_ids = [b.id for b in all_env_bots]
    all_env_fills: list[BotFill] = []
    if all_env_ids:
        all_env_fills = fills_in_window if len(scoped_ids) == len(all_env_ids) else list(
            (
                await session.scalars(
                    select(BotFill).where(
                        BotFill.user_id == ctx.user_id,
                        BotFill.bot_id.in_(all_env_ids),
                        BotFill.executed_at >= start_utc,
                        BotFill.executed_at <= end_utc,
                    )
                )
            ).all()
        )
    all_fills_by_bot: dict[uuid.UUID, list[BotFill]] = {}
    for fl in all_env_fills:
        if fl.bot_id is not None:
            all_fills_by_bot.setdefault(fl.bot_id, []).append(fl)

    def _agg_fills(fls: list[BotFill]) -> dict[str, Any]:
        p_fills = len(fls)
        p_buys = 0
        p_sells = 0
        p_closed = 0
        p_wins = 0
        p_turn = ZERO
        p_rpnl = ZERO
        p_gp = ZERO
        p_gl = ZERO
        p_fees = ZERO
        for fl in fls:
            if str(fl.side).lower() == "buy":
                p_buys += 1
            else:
                p_sells += 1
            p_turn += (fl.price or ZERO) * (fl.amount or ZERO)
            fee_u = _fee_to_usdt(fl)
            p_fees += fee_u
            rp = fl.realized_pnl or ZERO
            p_rpnl += rp
            if rp != ZERO:
                p_closed += 1
                if rp > ZERO:
                    p_wins += 1
                    p_gp += rp
                else:
                    p_gl += abs(rp)
        p_net = p_rpnl - p_fees
        win_rate = (Decimal(p_wins) / Decimal(p_closed) * HUNDRED) if p_closed > 0 else ZERO
        return {
            "fills": p_fills,
            "buys": p_buys,
            "sells": p_sells,
            "closed": p_closed,
            "wins": p_wins,
            "win_rate_pct": win_rate,
            "turnover": p_turn,
            "realized": p_rpnl,
            "gross_profit": p_gp,
            "gross_loss": p_gl,
            "fees": p_fees,
            "net": p_net,
        }

    for b in all_env_bots:
        mk = _market_bucket(b.market_type)
        bk = by_market_acc[mk]
        bk["bots_count"] += 1
        if b.status == BotStatus.RUNNING.value:
            bk["running_count"] += 1
        bk["allocated_usdt"] += b.allocated_equity_usdt
        bk["current_equity_usdt"] += b.current_equity_usdt
        bk["cumulative_realized_usdt"] += b.realized_pnl_usdt
        bk["cumulative_unrealized_usdt"] += b.unrealized_pnl_usdt
        bk["cumulative_fees_usdt"] += abs(b.total_fees_usdt)
        bk["cumulative_funding_usdt"] += b.total_funding_usdt
        bk["cumulative_net_pnl_usdt"] += (
            b.realized_pnl_usdt + b.unrealized_pnl_usdt - abs(b.total_fees_usdt) - b.total_funding_usdt
        )
        fa = _agg_fills(all_fills_by_bot.get(b.id, []))
        bk["period_fills"] += fa["fills"]
        bk["period_buy_fills"] += fa["buys"]
        bk["period_sell_fills"] += fa["sells"]
        bk["period_closed_fills"] += fa["closed"]
        bk["period_win_fills"] += fa["wins"]
        bk["period_turnover_usdt"] += fa["turnover"]
        bk["period_realized_pnl_usdt"] += fa["realized"]
        bk["period_gross_profit_usdt"] += fa["gross_profit"]
        bk["period_gross_loss_usdt"] += fa["gross_loss"]
        bk["period_fees_usdt"] += fa["fees"]
        bk["period_net_pnl_usdt"] += fa["net"]

    summary = _empty_bucket()
    per_bot_rows: list[dict[str, Any]] = []
    for b in scoped_bots:
        fa = _agg_fills(fills_by_bot.get(b.id, []))
        cum_net = b.realized_pnl_usdt + b.unrealized_pnl_usdt - abs(b.total_fees_usdt) - b.total_funding_usdt
        cum_roi = (cum_net / b.allocated_equity_usdt * HUNDRED) if b.allocated_equity_usdt > ZERO else ZERO
        summary["bots_count"] += 1
        if b.status == BotStatus.RUNNING.value:
            summary["running_count"] += 1
        summary["allocated_usdt"] += b.allocated_equity_usdt
        summary["current_equity_usdt"] += b.current_equity_usdt
        summary["period_fills"] += fa["fills"]
        summary["period_buy_fills"] += fa["buys"]
        summary["period_sell_fills"] += fa["sells"]
        summary["period_closed_fills"] += fa["closed"]
        summary["period_win_fills"] += fa["wins"]
        summary["period_turnover_usdt"] += fa["turnover"]
        summary["period_realized_pnl_usdt"] += fa["realized"]
        summary["period_gross_profit_usdt"] += fa["gross_profit"]
        summary["period_gross_loss_usdt"] += fa["gross_loss"]
        summary["period_fees_usdt"] += fa["fees"]
        summary["period_net_pnl_usdt"] += fa["net"]
        summary["cumulative_realized_usdt"] += b.realized_pnl_usdt
        summary["cumulative_unrealized_usdt"] += b.unrealized_pnl_usdt
        summary["cumulative_fees_usdt"] += abs(b.total_fees_usdt)
        summary["cumulative_funding_usdt"] += b.total_funding_usdt
        summary["cumulative_net_pnl_usdt"] += cum_net

        per_bot_rows.append(
            {
                "bot_id": str(b.id),
                "name": b.name,
                "exchange": b.exchange,
                "environment": b.environment,
                "market_type": b.market_type,
                "market_bucket": _market_bucket(b.market_type),
                "symbol": b.symbol,
                "strategy_code": b.strategy_code,
                "trading_mode": b.trading_mode,
                "status": b.status,
                "allocated_equity_usdt": round(float(b.allocated_equity_usdt), 2),
                "current_equity_usdt": round(float(b.current_equity_usdt), 4),
                "period_fills": fa["fills"],
                "period_win_rate_pct": round(float(fa["win_rate_pct"]), 2),
                "period_turnover_usdt": round(float(fa["turnover"]), 2),
                "period_realized_pnl_usdt": round(float(fa["realized"]), 4),
                "period_fees_usdt": round(float(fa["fees"]), 4),
                "period_net_pnl_usdt": round(float(fa["net"]), 4),
                "cumulative_realized_usdt": round(float(b.realized_pnl_usdt), 4),
                "cumulative_unrealized_usdt": round(float(b.unrealized_pnl_usdt), 4),
                "cumulative_fees_usdt": round(float(abs(b.total_fees_usdt)), 4),
                "cumulative_funding_usdt": round(float(b.total_funding_usdt), 4),
                "cumulative_net_pnl_usdt": round(float(cum_net), 4),
                "roi_pct": round(float(cum_roi), 2),
            }
        )

    def _serialize_bucket(bk: dict[str, Any]) -> dict[str, Any]:
        wr = (
            float(Decimal(bk["period_win_fills"]) / Decimal(bk["period_closed_fills"]) * HUNDRED)
            if bk["period_closed_fills"] > 0
            else 0.0
        )
        return {
            "bots_count": bk["bots_count"],
            "running_count": bk["running_count"],
            "allocated_usdt": round(float(bk["allocated_usdt"]), 2),
            "current_equity_usdt": round(float(bk["current_equity_usdt"]), 4),
            "period_fills": bk["period_fills"],
            "period_buy_fills": bk["period_buy_fills"],
            "period_sell_fills": bk["period_sell_fills"],
            "period_closed_fills": bk["period_closed_fills"],
            "period_win_fills": bk["period_win_fills"],
            "period_win_rate_pct": round(wr, 2),
            "period_turnover_usdt": round(float(bk["period_turnover_usdt"]), 2),
            "period_realized_pnl_usdt": round(float(bk["period_realized_pnl_usdt"]), 4),
            "period_gross_profit_usdt": round(float(bk["period_gross_profit_usdt"]), 4),
            "period_gross_loss_usdt": round(float(bk["period_gross_loss_usdt"]), 4),
            "period_fees_usdt": round(float(bk["period_fees_usdt"]), 4),
            "period_net_pnl_usdt": round(float(bk["period_net_pnl_usdt"]), 4),
            "cumulative_realized_usdt": round(float(bk["cumulative_realized_usdt"]), 4),
            "cumulative_unrealized_usdt": round(float(bk["cumulative_unrealized_usdt"]), 4),
            "cumulative_fees_usdt": round(float(bk["cumulative_fees_usdt"]), 4),
            "cumulative_funding_usdt": round(float(bk["cumulative_funding_usdt"]), 4),
            "cumulative_net_pnl_usdt": round(float(bk["cumulative_net_pnl_usdt"]), 4),
        }

    # 该时间窗的权益走势点（支持今天/昨天/自定义日期看曲线）
    eq_points: list[dict[str, Any]] = []
    if bot_id and bot_id != "all":
        try:
            bid_u = uuid.UUID(bot_id)
            from alphalynx_shared.db.models import PositionsSnapshot

            snaps = (
                await session.scalars(
                    select(PositionsSnapshot)
                    .where(
                        PositionsSnapshot.user_id == ctx.user_id,
                        PositionsSnapshot.bot_id == bid_u,
                        PositionsSnapshot.snapshot_at >= start_utc,
                        PositionsSnapshot.snapshot_at <= end_utc,
                    )
                    .order_by(PositionsSnapshot.snapshot_at.asc())
                    .limit(400)
                )
            ).all()
            eq_points = [
                {
                    "time": int(s.snapshot_at.timestamp()),
                    "value": round(float(s.equity_usdt), 2),
                }
                for s in snaps
            ]
        except ValueError:
            eq_points = []
    else:
        acct_ids: list[uuid.UUID] = []
        if env_norm and env_norm != "shadow":
            acct_ids = list(
                (
                    await session.scalars(
                        select(ExchangeAccount.id).where(
                            ExchangeAccount.user_id == ctx.user_id,
                            ExchangeAccount.env == env_norm,
                            ExchangeAccount.status == "active",
                        )
                    )
                ).all()
            )
        eq_stmt = select(EquitySnapshot).where(
            EquitySnapshot.user_id == ctx.user_id,
            EquitySnapshot.snapshot_at >= start_utc,
            EquitySnapshot.snapshot_at <= end_utc,
            EquitySnapshot.equity_usdt > ZERO,
        )
        if acct_ids:
            eq_stmt = eq_stmt.where(
                EquitySnapshot.scope == "account",
                EquitySnapshot.account_id.in_(acct_ids),
            )
        else:
            eq_stmt = eq_stmt.where(EquitySnapshot.scope == "user")
        eq_snaps = (await session.scalars(eq_stmt.order_by(EquitySnapshot.snapshot_at.asc()).limit(600))).all()
        bucket_by_ts: dict[int, float] = {}
        for es in eq_snaps:
            t = int(es.snapshot_at.timestamp())
            bucket_by_ts[t] = bucket_by_ts.get(t, 0.0) + float(es.equity_usdt)
        eq_points = [{"time": t, "value": round(v, 2)} for t, v in sorted(bucket_by_ts.items())]
        if not eq_points and scoped_bots:
            fallback_eq = round(sum(float(b.current_equity_usdt or b.allocated_equity_usdt or 0) for b in scoped_bots), 2)
            now_s = int(utc_now().timestamp())
            eq_points = [
                {"time": now_s - 3600, "value": fallback_eq},
                {"time": now_s, "value": fallback_eq},
            ]

    return success_response(
        {
            "preset": norm_preset,
            "start_date": eff_start_date,
            "end_date": eff_end_date,
            "start_utc": start_utc.isoformat(),
            "end_utc": end_utc.isoformat(),
            "summary": _serialize_bucket(summary),
            "by_market": {k: _serialize_bucket(v) for k, v in by_market_acc.items()},
            "per_bot": sorted(per_bot_rows, key=lambda x: x["period_net_pnl_usdt"], reverse=True),
            "equity_points": eq_points,
        }
    )


class SaveDraftRequest(BaseModel):
    draft_key: str = Field(default="create_wizard", min_length=1, max_length=64)
    payload_json: dict[str, Any] = Field(default_factory=dict)


@bots_router.get("/drafts", response_model=ApiResponse[dict[str, Any] | None])
async def get_bot_draft(
    draft_key: str = "create_wizard",
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any] | None]:
    """获取未完成的机器人创建向导草稿（断网/刷新防丢失）。"""
    draft = await session.scalar(
        select(BotDraft).where(BotDraft.user_id == ctx.user_id, BotDraft.draft_key == draft_key)
    )
    if draft is None:
        return success_response(None)
    return success_response(
        {
            "id": str(draft.id),
            "draft_key": draft.draft_key,
            "payload_json": draft.payload_json,
            "updated_at": draft.updated_at.isoformat() if draft.updated_at else None,
        }
    )


@bots_router.put("/drafts", response_model=ApiResponse[dict[str, Any]])
async def upsert_bot_draft(
    body: SaveDraftRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """自动保存机器人向导草稿至服务端。"""
    draft = await session.scalar(
        select(BotDraft).where(
            BotDraft.user_id == ctx.user_id, BotDraft.draft_key == body.draft_key
        )
    )
    if draft is None:
        draft = BotDraft(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            draft_key=body.draft_key,
            payload_json=body.payload_json,
        )
        session.add(draft)
    else:
        draft.payload_json = dict(body.payload_json)
    await session.flush()
    return success_response(
        {"id": str(draft.id), "draft_key": draft.draft_key, "payload_json": draft.payload_json}
    )


@bots_router.delete("/drafts", response_model=ApiResponse[dict[str, Any]])
async def delete_bot_draft(
    draft_key: str = "create_wizard",
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    draft = await session.scalar(
        select(BotDraft).where(BotDraft.user_id == ctx.user_id, BotDraft.draft_key == draft_key)
    )
    if draft is not None:
        await session.delete(draft)
        await session.flush()
    return success_response({"deleted": True, "draft_key": draft_key})


class BatchBotsRequest(BaseModel):
    bot_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    action: Literal[
        "start", "pause", "stop", "emergency_close", "set_mode", "set_tags", "set_pin"
    ]
    trading_mode: TradingMode | None = None
    tags: list[str] | None = None
    is_pinned: bool | None = None
    confirmed: bool = False


@bots_router.post("/batch-action", response_model=ApiResponse[dict[str, Any]])
async def batch_manage_bots(
    body: BatchBotsRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """批量管理多个机器人：批量启停/暂停/平仓/切换风险档位/分组标签/置顶收藏。"""
    if body.action == "emergency_close" and not body.confirmed:
        raise ValidationError("批量紧急平仓属于高危操作，请确认 confirmed=true")
    rows = (
        await session.scalars(
            select(Bot).where(Bot.user_id == ctx.user_id, Bot.id.in_(body.bot_ids))
        )
    ).all()
    updated = 0
    for bot in rows:
        if body.action == "start":
            if bot.status != BotStatus.CIRCUIT_BROKEN.value:
                bot.status = BotStatus.RUNNING.value
                updated += 1
        elif body.action == "pause":
            bot.status = BotStatus.PAUSED.value
            updated += 1
        elif body.action in {"stop", "emergency_close"}:
            bot.status = BotStatus.STOPPED.value
            updated += 1
        elif body.action == "set_mode" and body.trading_mode is not None:
            bot.trading_mode = body.trading_mode.value
            updated += 1
        elif body.action == "set_tags" and body.tags is not None:
            bot.tags_json = list(dict.fromkeys([t.strip() for t in body.tags if t.strip()]))
            updated += 1
        elif body.action == "set_pin" and body.is_pinned is not None:
            bot.is_pinned = bool(body.is_pinned)
            updated += 1
    await session.flush()
    return success_response(
        {"action": body.action, "updated_count": updated, "bots": [_bot_to_dict(b) for b in rows]},
        message=f"已完成对 {updated} 台机器人的批量操作（{body.action}）",
    )


class QuickShadowDemoRequest(BaseModel):
    symbol: str = "BTC/USDT:USDT"
    strategy_code: str = "spot_grid"
    trading_mode: TradingMode = TradingMode.STEADY
    allocated_equity_usdt: str = "1000"
    market_type: MarketType = MarketType.LINEAR_PERP


@bots_router.post(
    "/quick-shadow-demo",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def quick_shadow_demo_bot(
    body: QuickShadowDemoRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """零门槛一键试跑：无需绑定交易所 API Key，直接分配系统自带 10,000 模拟 U（影子盘）创建并启动机器人。"""
    cred_fp = f"shadow_10k:{ctx.user_id}"
    cred = await session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.tenant_id == ctx.tenant_id,
            ExchangeCredential.key_fingerprint == cred_fp,
        )
    )
    if cred is None:
        cred = ExchangeCredential(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            exchange=ExchangeId.OKX.value,
            environment=AccountEnvironment.SHADOW.value,
            label="系统自带 10,000 模拟 U（影子盘）",
            masked_api_key="10K_****DEMO",
            key_fingerprint=cred_fp,
            encrypted_envelope={"provider": "local_shadow_10000"},
            permissions={"read": True, "trade": True, "withdraw": False},
            has_withdraw_permission=False,
            ws_status="connected",
        )
        session.add(cred)
        await session.flush()

    mode_val = body.trading_mode.value
    profile = await session.scalar(
        select(TradingModeProfile).where(
            TradingModeProfile.user_id == ctx.user_id,
            TradingModeProfile.mode == mode_val,
        )
    )
    if profile is None:
        spec = TRADING_MODE_PRESETS.get(body.trading_mode, TRADING_MODE_PRESETS[TradingMode.STEADY])
        profile = TradingModeProfile(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            name=f"{spec.label_zh}（系统自动配置）",
            mode=mode_val,
            max_leverage=spec.max_leverage,
            risk_per_trade_pct=spec.risk_per_trade_pct,
            daily_loss_limit_pct=spec.daily_loss_limit_pct,
            max_drawdown_limit_pct=spec.max_drawdown_limit_pct,
            allowed_strategies=_allowed_strategies_for_mode(mode_val),
            is_circuit_breaker_enabled=True,
            is_default=True,
        )
        session.add(profile)
        await session.flush()

    alloc = max(Decimal("20"), min(Decimal("10000"), to_decimal(body.allocated_equity_usdt)))
    shadow_name = await _ensure_unique_bot_name(
        session,
        user_id=ctx.user_id,
        desired_name=f"影子盘体验 · {body.symbol.replace(':USDT', '')}",
    )
    bot = Bot(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        credential_id=cred.id,
        exchange_account_id=None,
        profile_id=profile.id,
        name=shadow_name,
        exchange=ExchangeId.OKX.value,
        environment=AccountEnvironment.SHADOW.value,
        market_type=body.market_type.value,
        symbol=body.symbol.strip(),
        strategy_code=body.strategy_code.strip(),
        trading_mode=profile.mode,
        status=BotStatus.RUNNING.value,
        strategy_params={"auto_configured": True, "shadow_pool_usdt": "10000"},
        allocated_equity_usdt=alloc,
        current_equity_usdt=alloc,
        peak_equity_usdt=alloc,
        daily_pnl_usdt=ZERO,
    )
    session.add(bot)
    await session.flush()
    return success_response(
        _bot_to_dict(bot),
        message="已使用系统 10,000 模拟 U（影子盘）为您启动机器人，全程对接真实实时行情，零本金风险。",
    )


class AutopilotLaunchRequest(BaseModel):
    """一键 AI 全自动智能托管请求（仅需提供账户 + USDT 额度，自动选币/选策略/挂接新闻避险与动态止盈）。"""

    credential_id: uuid.UUID | None = None
    allocated_equity_usdt: str = "200"
    trading_mode: TradingMode = TradingMode.AI_MANAGED
    market_type: MarketType = MarketType.LINEAR_PERP
    auto_start: bool = True


@bots_router.post("/autopilot", response_model=ApiResponse[dict[str, Any]])
async def launch_autopilot_bot(
    body: AutopilotLaunchRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """一站式创建并启动「灵犀 AI 全自动智能托管机器人」：自动选币、自动策略切换与新闻动荡保护。"""
    cred: ExchangeCredential | None = None
    linked_acc: ExchangeAccount | None = None
    eff_exchange = ExchangeId.OKX.value
    eff_env = AccountEnvironment.SHADOW.value

    if body.credential_id is not None:
        linked_acc = await session.scalar(
            select(ExchangeAccount).where(
                ExchangeAccount.id == body.credential_id,
                ExchangeAccount.user_id == ctx.user_id,
            )
        )
        cred = await session.scalar(
            select(ExchangeCredential).where(
                ExchangeCredential.id == body.credential_id,
                ExchangeCredential.user_id == ctx.user_id,
            )
        )
        if linked_acc is None and cred is not None and cred.key_fingerprint.startswith("acct:"):
            raw_aid = cred.key_fingerprint.split("acct:", 1)[1].strip()
            try:
                linked_acc = await session.scalar(
                    select(ExchangeAccount).where(
                        ExchangeAccount.id == uuid.UUID(raw_aid),
                        ExchangeAccount.user_id == ctx.user_id,
                    )
                )
            except Exception:
                linked_acc = None
        if cred is None and linked_acc is not None:
            acc = linked_acc
            eff_exchange = acc.exchange
            eff_env = acc.env
            cred_fp = f"acct:{acc.id}"
            cred = await session.scalar(
                select(ExchangeCredential).where(
                    ExchangeCredential.tenant_id == ctx.tenant_id,
                    ExchangeCredential.key_fingerprint == cred_fp,
                )
            )
            if cred is None:
                cred = ExchangeCredential(
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    exchange=acc.exchange,
                    environment=acc.env,
                    label=acc.label,
                    masked_api_key=acc.masked_api_key,
                    key_fingerprint=cred_fp,
                    encrypted_envelope={"provider": "acct_link"},
                    permissions={"read": True, "trade": True, "withdraw": False},
                    has_withdraw_permission=False,
                    ws_status="connected",
                )
                session.add(cred)
                await session.flush()

    if cred is None:
        cred_fp = f"shadow_10k:{ctx.user_id}"
        cred = await session.scalar(
            select(ExchangeCredential).where(
                ExchangeCredential.tenant_id == ctx.tenant_id,
                ExchangeCredential.key_fingerprint == cred_fp,
            )
        )
        if cred is None:
            cred = ExchangeCredential(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                exchange=ExchangeId.OKX.value,
                environment=AccountEnvironment.SHADOW.value,
                label="系统自带 10,000 模拟 U（影子盘）",
                masked_api_key="10K_****DEMO",
                key_fingerprint=cred_fp,
                encrypted_envelope={"provider": "local_shadow_10000"},
                permissions={"read": True, "trade": True, "withdraw": False},
                has_withdraw_permission=False,
                ws_status="connected",
            )
            session.add(cred)
            await session.flush()
    else:
        eff_exchange = cred.exchange
        eff_env = cred.environment

    mode_val = body.trading_mode.value
    profile = await session.scalar(
        select(TradingModeProfile).where(
            TradingModeProfile.user_id == ctx.user_id,
            TradingModeProfile.mode == mode_val,
        )
    )
    if profile is None:
        spec = TRADING_MODE_PRESETS.get(body.trading_mode, TRADING_MODE_PRESETS[TradingMode.STEADY])
        profile = TradingModeProfile(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            name=f"{spec.label_zh}（AI 全自动预设）",
            mode=mode_val,
            max_leverage=spec.max_leverage,
            risk_per_trade_pct=spec.risk_per_trade_pct,
            daily_loss_limit_pct=spec.daily_loss_limit_pct,
            max_drawdown_limit_pct=spec.max_drawdown_limit_pct,
            allowed_strategies=_allowed_strategies_for_mode(mode_val),
            is_circuit_breaker_enabled=True,
            is_default=True,
        )
        session.add(profile)
        await session.flush()

    alloc = max(Decimal("50"), to_decimal(body.allocated_equity_usdt))
    pool = (
        list(_AUTOPILOT_POOL_SPOT)
        if body.market_type == MarketType.SPOT
        else list(_AUTOPILOT_POOL_DERIV)
    )
    taken_map = await _collect_active_account_symbols(
        session,
        user_id=ctx.user_id,
        credential_id=cred.id,
        exchange_account_id=linked_acc.id if linked_acc is not None else None,
        exchange=eff_exchange,
        environment=eff_env,
    )
    unclaimed = [s for s in pool if _normalize_symbol_key(s) not in taken_map]
    top_symbols = unclaimed[:3] if unclaimed else pool[:3]
    primary_symbol = top_symbols[0]
    unique_autopilot_name = await _ensure_unique_bot_name(
        session,
        user_id=ctx.user_id,
        desired_name=f"灵犀 AI 全自动托管 ({eff_exchange.upper()}/{eff_env})",
    )
    bot = Bot(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        credential_id=cred.id,
        exchange_account_id=linked_acc.id if linked_acc is not None else None,
        profile_id=profile.id,
        name=unique_autopilot_name,
        exchange=eff_exchange,
        environment=eff_env,
        market_type=body.market_type.value,
        symbol=primary_symbol,
        strategy_code="ai_autopilot_trader",
        trading_mode=profile.mode,
        status=BotStatus.RUNNING.value if body.auto_start else BotStatus.DRAFT.value,
        strategy_params={
            "timeframe": "smart",
            "auto_rotate_universe": True,
            "online_learning": True,
            "news_turbulence_guard": True,
        },
        allocated_equity_usdt=alloc,
        current_equity_usdt=alloc,
        peak_equity_usdt=alloc,
        daily_pnl_usdt=ZERO,
        symbols_json=top_symbols,
        universe_config_json={
            "mode": "auto",
            "preset": "momentum_breakout",
            "max_symbols": 3,
            "rotation_interval_minutes": 60,
        },
        dynamic_position_config_json=_normalize_dynamic_config(
            {
                "enabled": True,
                "floating_harvest_pct": "8.0",
                "trailing_drawdown_pct": "2.5",
                "reinvest_profit": True,
            }
        ),
    )
    session.add(bot)
    await session.flush()
    return success_response(
        _bot_to_dict(bot),
        message="已创建并启动 AI 全自动智能托管机器人：自动选币、本地 MoE 模型决策、新闻宏观避险与止盈再投资均已就绪。",
    )


@bots_router.post("/{bot_id}/start", response_model=ApiResponse[dict[str, Any]])
async def start_bot(
    bot_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    if bot.status == BotStatus.CIRCUIT_BROKEN.value:
        raise ValidationError("机器人已触发风控熔断，需重置风控后方可重新启动")
    bot.status = BotStatus.RUNNING.value
    kv = getattr(request.app.state, "redis", None)
    if kv is not None and hasattr(kv, "xadd"):
        import json

        cmd = json.dumps(
            {"bot_id": str(bot.id), "action": "start", "reason": "api_start_bot"},
            separators=(",", ":"),
        )
        try:
            await kv.xadd("alphalynx:bot:commands", {"command": cmd}, maxlen=20000, approximate=True)
        except Exception:
            pass
    return success_response(_bot_to_dict(bot))


@bots_router.post("/{bot_id}/stop", response_model=ApiResponse[dict[str, Any]])
async def stop_bot(
    bot_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    bot.status = BotStatus.STOPPED.value
    return success_response(_bot_to_dict(bot))


@bots_router.post("/{bot_id}/pause", response_model=ApiResponse[dict[str, Any]])
async def pause_bot(
    bot_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    bot.status = BotStatus.PAUSED.value
    return success_response(_bot_to_dict(bot))


class HarvestPreviewRequest(BaseModel):
    entry_price: str = "65000"
    mark_price: str | None = None
    allocated_usdt: str = "500"
    side: Literal["buy", "sell"] = "buy"
    leverage: str = "2"
    trading_mode: TradingMode = TradingMode.STEADY
    dynamic_position_config: dict[str, Any] = Field(default_factory=dict)


@bots_router.post("/harvest-preview", response_model=ApiResponse[dict[str, Any]])
async def preview_dynamic_harvest(
    body: HarvestPreviewRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """实时测算智能收割真实保本价、扣费净利与分批落袋阶梯（全 Decimal 核算）。"""
    from alphalynx_engine.execution.dynamic_harvest import (
        DynamicPositionConfig,
        FeeAwareNetPnlCalculator,
    )

    _ = ctx
    cfg = DynamicPositionConfig.model_validate(body.dynamic_position_config or {})
    entry_px = max(Decimal("0.0001"), to_decimal(body.entry_price))
    mark_px = max(Decimal("0.0001"), to_decimal(body.mark_price)) if body.mark_price else entry_px * Decimal("1.02")
    alloc = max(Decimal("1"), to_decimal(body.allocated_usdt))
    lev = max(ONE, to_decimal(body.leverage))
    qty = (alloc * lev) / entry_px
    side_enum = OrderSide.BUY if body.side == "buy" else OrderSide.SELL

    val = FeeAwareNetPnlCalculator.evaluate_position(
        side=side_enum,
        quantity=qty,
        entry_price=entry_px,
        mark_price=mark_px,
        leverage=lev,
        entry_fee_bps=cfg.entry_fee_bps,
        exit_fee_bps=cfg.exit_fee_bps,
        estimated_slippage_bps=cfg.estimated_slippage_bps,
        breakeven_buffer_pct=cfg.breakeven_buffer_pct,
    )
    be_pct = ((val.protected_breakeven_price - entry_px) / entry_px) * HUNDRED
    if side_enum == OrderSide.SELL:
        be_pct = ((entry_px - val.protected_breakeven_price) / entry_px) * HUNDRED

    preset = TRADING_MODE_PRESETS.get(body.trading_mode)
    mode_cap = preset.max_leverage if preset is not None else Decimal("3")
    ladder_preview = []
    for idx, rung in enumerate(cfg.harvest_ladder):
        raw_move_pct = (rung.trigger_net_pct / lev) + be_pct
        trig_px = (
            entry_px * (ONE + raw_move_pct / HUNDRED)
            if side_enum == OrderSide.BUY
            else entry_px * (ONE - raw_move_pct / HUNDRED)
        )
        est_net_usdt = alloc * (rung.trigger_net_pct / HUNDRED) * (rung.close_ratio_pct / HUNDRED)
        ladder_preview.append(
            {
                "step": idx + 1,
                "trigger_net_pct": format(rung.trigger_net_pct, "f"),
                "close_ratio_pct": format(rung.close_ratio_pct, "f"),
                "trigger_price": format(trig_px.quantize(Decimal("0.01")), "f"),
                "est_locked_net_usdt": format(est_net_usdt.quantize(Decimal("0.01")), "f"),
                "move_sl_to_breakeven": rung.move_sl_to_breakeven,
            }
        )

    return success_response(
        {
            "harvest_mode": cfg.harvest_mode.value,
            "enabled": cfg.enabled,
            "true_breakeven_price": format(val.true_breakeven_price, "f"),
            "protected_breakeven_price": format(val.protected_breakeven_price, "f"),
            "breakeven_threshold_pct": format(be_pct.quantize(Decimal("0.001")), "f"),
            "gross_pnl_at_mark_usdt": format(val.gross_unrealized_pnl_usdt, "f"),
            "net_pnl_at_mark_usdt": format(val.net_pnl_usdt, "f"),
            "cost_drag_usdt": format(val.cost_drag_usdt, "f"),
            "trailing_drawdown_pct": format(cfg.trailing_drawdown_pct, "f"),
            "mode_max_leverage": format(mode_cap, "f"),
            "effective_leverage_cap": format(min(mode_cap, cfg.max_custom_leverage), "f"),
            "ladder_preview": ladder_preview,
        }
    )


async def _load_bot_sync_meta(
    request: Request, session: AsyncSession, bot: Bot
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    import json

    if bot.environment == AccountEnvironment.SHADOW.value:
        return None, []
    kv = getattr(request.app.state, "kv_store", None) or getattr(request.app.state, "redis", None)
    if kv is None or not hasattr(kv, "get"):
        return None, []
    accs = (
        await session.scalars(
            select(ExchangeAccount).where(
                ExchangeAccount.user_id == bot.user_id,
                ExchangeAccount.exchange == bot.exchange,
                ExchangeAccount.env == bot.environment,
            )
        )
    ).all()
    if not accs:
        return None, []
    acc = accs[0]
    health_data: dict[str, Any] | None = None
    open_orders: list[dict[str, Any]] = []
    try:
        raw_h = await kv.get(f"account:snapshot:{acc.id}:health")
        if raw_h is not None:
            parsed_h = json.loads(raw_h.decode() if isinstance(raw_h, bytes) else str(raw_h))
            if isinstance(parsed_h, dict) and isinstance(parsed_h.get("data"), dict):
                health_data = parsed_h["data"]
        raw_o = await kv.get(f"account:snapshot:{acc.id}:open_orders")
        if raw_o is not None:
            parsed_o = json.loads(raw_o.decode() if isinstance(raw_o, bytes) else str(raw_o))
            rows = parsed_o.get("data") if isinstance(parsed_o, dict) else []
            if isinstance(rows, list):
                bid_str = str(bot.id)
                open_orders = [
                    o
                    for o in rows
                    if isinstance(o, dict)
                    and (
                        o.get("bot_id") == bid_str
                        or (
                            not o.get("bot_id")
                            and o.get("source_kind") != "bot"
                            and o.get("symbol") == bot.symbol
                        )
                    )
                ]
    except Exception:
        pass
    return health_data, open_orders


@bots_router.get("/{bot_id}", response_model=ApiResponse[dict[str, Any]])
async def get_bot_detail(
    bot_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    health_data, open_orders = await _load_bot_sync_meta(request, session, bot)
    return success_response(_bot_to_dict(bot, sync_health=health_data, open_orders=open_orders))


class UpdateBotRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    strategy_params: dict[str, Any] | None = None
    allocated_equity_usdt: str | None = None
    tags: list[str] | None = None
    is_pinned: bool | None = None
    notification_mode: Literal["smart_summary", "realtime"] | None = None
    universe_config_json: dict[str, Any] | None = None
    dynamic_position_config: dict[str, Any] | None = None
    symbols: list[str] | None = None


_IMMEDIATE_PARAM_KEYS = {
    "stop_loss_pct",
    "take_profit_pct",
    "trailing_stop_pct",
    "atr_multiplier",
    "atr_stop_mult",
}
_NEXT_ORDER_PARAM_KEYS = {"grid_count", "grid_range_pct", "daily_max_trades", "order_usdt"}


@bots_router.patch("/{bot_id}", response_model=ApiResponse[dict[str, Any]])
async def update_bot(
    bot_id: uuid.UUID,
    body: UpdateBotRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """无痛热更新机器人安全参数/标签/通知模式，明确区分为「立即生效」与「下一笔开仓生效」。"""
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    immediate_effects: list[str] = []
    next_order_effects: list[str] = []

    if body.name is not None:
        bot.name = await _ensure_unique_bot_name(
            session,
            user_id=ctx.user_id,
            desired_name=body.name,
            exclude_bot_id=bot.id,
        )
    if body.tags is not None:
        bot.tags_json = list(dict.fromkeys([t.strip() for t in body.tags if t.strip()]))
        immediate_effects.append("分组标签（立即生效）")
    if body.is_pinned is not None:
        bot.is_pinned = bool(body.is_pinned)
        immediate_effects.append("置顶收藏状态（立即生效）")
    if body.notification_mode is not None:
        bot.notification_mode = body.notification_mode
        immediate_effects.append(
            f"通知模式切换为 {'智能汇总' if body.notification_mode == 'smart_summary' else '全量实时'}（立即生效）"
        )
    if body.strategy_params is not None:
        _validate_timeframe_param(body.strategy_params)
        old_params = dict(bot.strategy_params or {})
        merged = {**old_params, **body.strategy_params}
        for k, v in body.strategy_params.items():
            if old_params.get(k) != v:
                if k in _IMMEDIATE_PARAM_KEYS:
                    immediate_effects.append(f"{k}={v}（立即更新监控保护线）")
                elif k in _NEXT_ORDER_PARAM_KEYS:
                    next_order_effects.append(f"{k}={v}（下一笔开仓/重铺网格生效）")
                else:
                    next_order_effects.append(f"{k}={v}（下一周期生效）")
        bot.strategy_params = merged
    if body.allocated_equity_usdt is not None:
        prev_alloc = to_decimal(bot.allocated_equity_usdt)
        alloc = to_decimal(body.allocated_equity_usdt)
        if alloc <= ZERO:
            raise ValidationError("分配资金必须大于 0 USDT")
        if bot.trading_mode == TradingMode.EXTREME.value and alloc > Decimal("200"):
            raise ValidationError("极限模式单账户权益上限 200 USDT")
        bot.allocated_equity_usdt = alloc
        # 无未实现持仓浮亏时，同步调整 current/peak equity 避免缩减资金后触发虚假高水位回撤熔断
        if alloc != prev_alloc and to_decimal(bot.unrealized_pnl_usdt) == ZERO:
            if alloc < prev_alloc and to_decimal(bot.peak_equity_usdt) > alloc:
                bot.current_equity_usdt = alloc
                bot.peak_equity_usdt = alloc
            elif alloc > prev_alloc:
                delta = alloc - prev_alloc
                bot.current_equity_usdt = to_decimal(bot.current_equity_usdt) + delta
                bot.peak_equity_usdt = max(
                    to_decimal(bot.peak_equity_usdt) + delta,
                    bot.current_equity_usdt,
                )
        next_order_effects.append(f"投入上限调整为 {format(alloc, 'f')} USDT（下一笔开仓生效）")
    if body.universe_config_json is not None:
        bot.universe_config_json = body.universe_config_json
        next_order_effects.append("动态选币规则已更新（下一轮换币周期生效）")
    if body.dynamic_position_config is not None:
        normalized_dyn = _normalize_dynamic_config(body.dynamic_position_config)
        bot.dynamic_position_config_json = normalized_dyn
        mode_lbl = normalized_dyn.get("harvest_mode", "steady_harvest")
        immediate_effects.append(
            f"智能收割与动态仓位（{mode_lbl}，{'开启' if normalized_dyn.get('enabled', True) else '关闭'}，立即生效）"
        )
    if body.symbols is not None:
        bot.symbols_json = body.symbols
        if body.symbols:
            bot.symbol = body.symbols[0]
        next_order_effects.append("目标交易对列表已更新（下一周期生效）")

    await session.flush()
    out = _bot_to_dict(bot)
    out["hot_update_effects"] = {
        "immediate_effects": immediate_effects,
        "next_order_effects": next_order_effects,
    }
    return success_response(out, message="参数热更新已保存，无需平仓或重建机器人")


class CloneBotRequest(BaseModel):
    name: str | None = None
    symbol: str | None = None
    allocated_equity_usdt: str | None = None
    environment: AccountEnvironment | None = None
    start_immediately: bool = True


@bots_router.post(
    "/{bot_id}/clone",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def clone_bot(
    bot_id: uuid.UUID,
    body: CloneBotRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """一键复制已有机器人的策略/风控/选币配置再开一台，仅需微调币种或资金即可启动。"""
    src = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if src is None:
        raise NotFoundError("源机器人不存在")
    alloc = (
        to_decimal(body.allocated_equity_usdt)
        if body.allocated_equity_usdt is not None
        else src.allocated_equity_usdt
    )
    new_sym = (body.symbol or src.symbol).strip()
    new_env = body.environment.value if body.environment is not None else src.environment
    clone_symbols = [new_sym] if body.symbol else list(src.symbols_json or [new_sym])
    clone_name = await _ensure_unique_bot_name(
        session,
        user_id=ctx.user_id,
        desired_name=(body.name or f"{src.name} (副本)"),
    )
    cloned = Bot(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        credential_id=src.credential_id,
        exchange_account_id=src.exchange_account_id,
        profile_id=src.profile_id,
        name=clone_name,
        exchange=src.exchange,
        environment=new_env,
        market_type=src.market_type,
        symbol=new_sym,
        symbols_json=clone_symbols,
        strategy_code=src.strategy_code,
        trading_mode=src.trading_mode,
        status=BotStatus.RUNNING.value if body.start_immediately else BotStatus.DRAFT.value,
        strategy_params=dict(src.strategy_params or {}),
        allocated_equity_usdt=alloc,
        current_equity_usdt=alloc,
        peak_equity_usdt=alloc,
        daily_pnl_usdt=ZERO,
        universe_config_json=dict(src.universe_config_json) if src.universe_config_json else None,
        dynamic_position_config_json=dict(src.dynamic_position_config_json)
        if getattr(src, "dynamic_position_config_json", None)
        else None,
        tags_json=list(src.tags_json or []),
        notification_mode=src.notification_mode,
        source_bot_id=src.id,
    )
    session.add(cloned)
    await session.flush()
    return success_response(_bot_to_dict(cloned), message="已复制原策略与风控参数并生成新机器人")


class GraduateToLiveRequest(BaseModel):
    credential_id: uuid.UUID
    allocated_equity_usdt: str = "100"
    trading_mode: TradingMode | None = None
    risk_acknowledged: bool = False
    start_immediately: bool = True


@bots_router.post(
    "/{bot_id}/graduate-live",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def graduate_bot_to_live(
    bot_id: uuid.UUID,
    body: GraduateToLiveRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """模拟盘无缝转实盘：自动复用全部策略参数与选币规则，关联保留原模拟盘历史曲线供对照。"""
    if not body.risk_acknowledged:
        raise ValidationError("转入实盘前请先勾选确认实盘交易风险告知")
    src = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if src is None:
        raise NotFoundError("源模拟盘机器人不存在")

    cred = await session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.id == body.credential_id,
            ExchangeCredential.user_id == ctx.user_id,
        )
    )
    target_ex = src.exchange
    if cred is None:
        acc = await session.scalar(
            select(ExchangeAccount).where(
                ExchangeAccount.id == body.credential_id,
                ExchangeAccount.user_id == ctx.user_id,
            )
        )
        if acc is None:
            raise NotFoundError("未找到所选实盘交易所账户，请先在「交易所账户」页面完成实盘 API 绑定")
        target_ex = acc.exchange
        cred_fp = f"acct:{acc.id}"
        cred = await session.scalar(
            select(ExchangeCredential).where(
                ExchangeCredential.tenant_id == ctx.tenant_id,
                ExchangeCredential.key_fingerprint == cred_fp,
            )
        )
        if cred is None:
            cred = ExchangeCredential(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                exchange=acc.exchange,
                environment=AccountEnvironment.LIVE.value,
                label=acc.label,
                masked_api_key=acc.masked_api_key,
                key_fingerprint=cred_fp,
                encrypted_envelope={"provider": "exchange_account_link"},
                permissions=dict(acc.permissions or {"read": True, "trade": True, "withdraw": False}),
                has_withdraw_permission=False,
                ws_status="connected",
            )
            session.add(cred)
            await session.flush()

    alloc = to_decimal(body.allocated_equity_usdt)
    if alloc <= ZERO:
        raise ValidationError("实盘投入资金必须大于 0 USDT")

    live_bot = Bot(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        credential_id=cred.id,
        profile_id=src.profile_id,
        name=f"[实盘] {src.name.replace('影子盘体验 · ', '')}"[:120],
        exchange=target_ex,
        environment=AccountEnvironment.LIVE.value,
        mode="live",
        market_type=src.market_type,
        symbol=src.symbol,
        symbols_json=list(src.symbols_json or [src.symbol]),
        strategy_code=src.strategy_code,
        trading_mode=body.trading_mode.value if body.trading_mode else src.trading_mode,
        status=BotStatus.RUNNING.value if body.start_immediately else BotStatus.DRAFT.value,
        strategy_params=dict(src.strategy_params or {}),
        allocated_equity_usdt=alloc,
        current_equity_usdt=alloc,
        peak_equity_usdt=alloc,
        daily_pnl_usdt=ZERO,
        universe_config_json=dict(src.universe_config_json) if src.universe_config_json else None,
        tags_json=list(dict.fromkeys([*(src.tags_json or []), "实盘进阶"])),
        notification_mode=src.notification_mode,
        source_bot_id=src.id,
    )
    session.add(live_bot)
    await session.flush()
    return success_response(
        {"bot": _bot_to_dict(live_bot), "source_paper_bot_id": str(src.id)},
        message="已平滑转入实盘配置，原模拟盘历史表现继续保留可供对比。",
    )


class AutoHealRequest(BaseModel):
    issue_code: str = "min_notional"


@bots_router.post("/{bot_id}/auto-heal", response_model=ApiResponse[dict[str, Any]])
async def auto_heal_bot(
    bot_id: uuid.UUID,
    body: AutoHealRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """异常原地一键自愈：自动调整最小下单额/杠杆/精度的不合规参数并恢复机器人运行。"""
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    params = dict(bot.strategy_params or {})
    code = body.issue_code.strip().lower()
    if code == "leverage_exceeded":
        params["leverage"] = 3
        fix_desc = "已自动将杠杆安全下调至 3x，满足当前账户风控限制并恢复运行。"
    elif code == "insufficient_margin":
        new_alloc = max(Decimal("20"), (bot.allocated_equity_usdt * Decimal("0.5")).quantize(Decimal("0.01")))
        bot.allocated_equity_usdt = new_alloc
        params["grid_count"] = min(int(params.get("grid_count") or 6), 5)
        fix_desc = f"已自动将单台投入缩减为 {format(new_alloc, 'f')} U 并精简挂单格数，适配当前可用保证金。"
    else:
        params["order_usdt"] = 10
        if int(params.get("grid_count") or 8) > 5 and bot.allocated_equity_usdt < Decimal("100"):
            params["grid_count"] = max(2, int(bot.allocated_equity_usdt // Decimal("12")))
        fix_desc = f"已根据交易所最新门槛，将每格最低挂单额调整为 10 U（网格数 {params.get('grid_count', 5)} 格）并恢复运行。"
    params.pop("last_error", None)
    bot.strategy_params = params
    bot.status = BotStatus.RUNNING.value
    await session.flush()
    return success_response(
        {"bot": _bot_to_dict(bot), "applied_fix": code, "human_message": fix_desc},
        message=fix_desc,
    )


class PromoteBotRequest(BaseModel):
    target_stage: Literal["paper", "live"]
    backtest_id: uuid.UUID | None = None
    skip_gate_with_risk_ack: bool = False
    paper_trades_count: int | None = None


@bots_router.post("/{bot_id}/promote", response_model=ApiResponse[dict[str, Any]])
async def promote_bot(
    bot_id: uuid.UUID,
    body: PromoteBotRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """机器人上线门槛校验与晋级（回测 -> 模拟盘 -> 实盘，激进/自定义可确认风险跳过）。"""
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")

    promo_mod = importlib.import_module("alphalynx_engine.backtest.promotion")
    evaluator = promo_mod.PromotionGateEvaluator()

    if body.target_stage == "paper":
        bt_job: BacktestJob | None = None
        if body.backtest_id is not None:
            bt_job = await session.scalar(
                select(BacktestJob).where(
                    BacktestJob.id == body.backtest_id,
                    BacktestJob.user_id == ctx.user_id,
                    BacktestJob.status == BacktestStatus.COMPLETED.value,
                )
            )
        else:
            bt_job = await session.scalar(
                select(BacktestJob)
                .where(
                    BacktestJob.user_id == ctx.user_id,
                    BacktestJob.strategy_code == bot.strategy_code,
                    BacktestJob.status == BacktestStatus.COMPLETED.value,
                )
                .order_by(BacktestJob.created_at.desc())
                .limit(1)
            )
        bt_rep = (
            await session.scalar(
                select(BacktestResultRecord).where(BacktestResultRecord.job_id == bt_job.id)
            )
            if bt_job is not None
            else None
        )
        metrics_data = (
            bt_rep.metrics_json
            if bt_rep is not None and bt_rep.metrics_json
            else (bt_job.metrics_json if bt_job is not None else None)
        )
        rob_score = bt_rep.robustness_score if bt_rep is not None else None
        gate_res = evaluator.evaluate_backtest_to_paper(
            trading_mode=bot.trading_mode,
            backtest_metrics=metrics_data,
            robustness_score=rob_score,
            skip_with_risk_ack=body.skip_gate_with_risk_ack,
        )
        if not gate_res.passed:
            raise AlphaLynxError(
                gate_res.summary,
                code=ErrorCode.VALIDATION_ERROR,
                http_status=422,
                details=gate_res.to_dict(),
            )
        if bt_job is not None:
            bot.latest_backtest_id = bt_job.id
        bot.mode = "paper"
        bot.status = BotStatus.PAPER.value
        bot.paper_started_at = bot.paper_started_at or utc_now()
    else:
        paper_days = ZERO
        if bot.paper_started_at is not None:
            started_dt = (
                bot.paper_started_at.replace(tzinfo=UTC)
                if bot.paper_started_at.tzinfo is None
                else ensure_utc(bot.paper_started_at)
            )
            delta_sec = max(0.0, (utc_now() - started_dt).total_seconds())
            paper_days = Decimal(str(round(delta_sec / 86_400.0, 2)))
        fills_cnt = body.paper_trades_count
        if fills_cnt is None:
            fills_cnt = int(
                (
                    await session.scalar(
                        select(func.count(BotFill.id)).where(BotFill.bot_id == bot.id)
                    )
                )
                or 0
            )
        gate_res = evaluator.evaluate_paper_to_live(
            trading_mode=bot.trading_mode,
            paper_running_days=paper_days,
            paper_trades_count=fills_cnt,
            paper_max_drawdown_pct=bot.max_drawdown_pct,
            skip_with_risk_ack=body.skip_gate_with_risk_ack,
        )
        if not gate_res.passed:
            raise AlphaLynxError(
                gate_res.summary,
                code=ErrorCode.VALIDATION_ERROR,
                http_status=422,
                details=gate_res.to_dict(),
            )
        bot.mode = "live"
        bot.environment = AccountEnvironment.LIVE.value
        bot.status = BotStatus.RUNNING.value

    if gate_res.bypassed:
        bot.promotion_risk_acknowledged_at = utc_now()
        session.add(
            AuditLog(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                actor_role=ctx.primary_role,
                action="bot_promotion_gate_bypassed",
                resource_type="bot",
                resource_id=str(bot.id),
                ip_address=get_client_ip(request),
                trace_id=getattr(request.state, "trace_id", None),
                details_json=gate_res.to_dict(),
            )
        )
    await session.flush()
    return success_response({"bot": _bot_to_dict(bot), "promotion_gate": gate_res.to_dict()})


# --- Lynx Lab 回测任务 ---


class CreateBacktestRequest(BaseModel):
    strategy_code: str = Field(min_length=2, max_length=64)
    exchange: ExchangeId = ExchangeId.OKX
    market_type: MarketType = MarketType.LINEAR_PERP
    symbol: str = Field(min_length=3, max_length=64)
    timeframe: str = Field(default="1h", max_length=16)
    days: int = Field(default=180, ge=1, le=1825)
    start_at: datetime | None = None
    end_at: datetime | None = None
    initial_capital_usdt: str = "10000"
    params_json: dict[str, Any] = Field(default_factory=dict)


@backtests_router.post(
    "", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def create_backtest_job(
    body: CreateBacktestRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """创建 Lynx Lab 异步回测任务（按用户套餐限制并发数与回测区间跨度）。"""
    end_utc = ensure_utc(body.end_at) if body.end_at is not None else utc_now()
    start_utc = (
        ensure_utc(body.start_at)
        if body.start_at is not None
        else end_utc - timedelta(days=body.days)
    )
    if end_utc <= start_utc:
        raise ValidationError("回测结束时间必须晚于开始时间")
    init_cap = to_decimal(body.initial_capital_usdt)
    if init_cap <= ZERO:
        raise ValidationError("初始资金必须大于 0")

    lookback_days = max(1, (end_utc - start_utc).days)
    plan = await check_backtest_entitlement(
        session,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        lookback_days=lookback_days,
    )

    job = BacktestJob(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        strategy_code=body.strategy_code.strip(),
        exchange=body.exchange.value,
        market_type=body.market_type.value,
        symbol=body.symbol.strip(),
        timeframe=body.timeframe,
        start_at=start_utc,
        end_at=end_utc,
        initial_capital_usdt=init_cap,
        status=BacktestStatus.QUEUED.value,
        progress_pct=0,
        params_json=body.params_json,
        metrics_json={},
    )
    session.add(job)
    await session.flush()
    return success_response(
        {
            "id": str(job.id),
            "status": job.status,
            "is_simulated": True,
            "progress_pct": job.progress_pct,
            "plan_tier": plan.code,
            "initial_capital_usdt": format(job.initial_capital_usdt, "f"),
        }
    )


@modes_router.get("/catalog", response_model=ApiResponse[list[dict[str, Any]]])
async def get_trading_modes_catalog(
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """读取平台级 trading_modes 配置表全部交易模式参数。"""
    rows = await ensure_trading_modes_seeded(session)
    return success_response([trading_mode_config_to_dict(r) for r in rows])


@risk_router.get("/events", response_model=ApiResponse[list[dict[str, Any]]])
async def list_user_risk_events(
    bot_id: uuid.UUID | None = None,
    decision: str | None = None,
    limit: int = 50,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询当前用户的 Lynx Shield 风控决策与告警审计日志。"""
    stmt = (
        select(RiskEvent)
        .where(RiskEvent.user_id == ctx.user_id)
        .order_by(RiskEvent.occurred_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    if bot_id is not None:
        stmt = stmt.where(RiskEvent.bot_id == bot_id)
    if decision is not None:
        stmt = stmt.where(RiskEvent.decision == decision)
    rows = (await session.scalars(stmt)).all()
    return success_response(
        [
            {
                "id": str(ev.id),
                "bot_id": str(ev.bot_id) if ev.bot_id else None,
                "symbol": ev.symbol,
                "rule_code": ev.rule_code,
                "decision": ev.decision,
                "action": ev.action,
                "severity": ev.severity,
                "reason": ev.reason,
                "original_quantity": (
                    format(ev.original_quantity, "f") if ev.original_quantity is not None else None
                ),
                "adjusted_quantity": (
                    format(ev.adjusted_quantity, "f") if ev.adjusted_quantity is not None else None
                ),
                "notified": ev.notified,
                "context": ev.context_json,
                "occurred_at": ev.occurred_at.isoformat(),
            }
            for ev in rows
        ]
    )


@backtests_router.get("/{job_id}", response_model=ApiResponse[dict[str, Any]])
async def get_backtest_job(
    job_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    job = await session.scalar(
        select(BacktestJob).where(BacktestJob.id == job_id, BacktestJob.user_id == ctx.user_id)
    )
    if job is None:
        raise NotFoundError("回测任务不存在")
    report = await session.scalar(
        select(BacktestResultRecord).where(BacktestResultRecord.job_id == job.id)
    )
    return success_response(
        {
            "id": str(job.id),
            "strategy_code": job.strategy_code,
            "symbol": job.symbol,
            "timeframe": job.timeframe,
            "status": job.status,
            "is_simulated": True,
            "progress_pct": job.progress_pct,
            "metrics": report.metrics_json if report is not None else job.metrics_json,
            "equity_curve": report.equity_curve_json if report is not None else [],
            "drawdown_curve": report.drawdown_curve_json if report is not None else [],
            "monthly_returns": report.monthly_returns_json if report is not None else [],
            "trades": report.trades_json if report is not None else [],
            "robustness": report.robustness_json if report is not None else {},
            "error_message": job.error_message,
        }
    )
