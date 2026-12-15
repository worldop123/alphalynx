"""资金仓（Vaults）、8 大赚U方案、利润保险箱、杠铃再平衡与资金规模适配 API 路由。"""

import uuid
from datetime import UTC, datetime
from typing import Any

from alphalynx_engine.vaults import (
    CapitalSizeAdapter,
    VaultManager,
    VaultRuleError,
    VaultState,
    compute_drawdown_leverage_multiplier,
)
from alphalynx_shared.db.models import (
    AuditLog,
    EarnSchemeConfig,
    ExchangeAccount,
    Vault,
    VaultLedgerEntry,
)
from alphalynx_shared.enums import (
    EARN_SCHEME_PRESETS,
    EarnSchemeCode,
    VaultIsolationMode,
    VaultLedgerType,
    VaultStatus,
    is_l4_rocket_scheme,
)
from alphalynx_shared.exceptions import NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, to_decimal, utc_now
from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_current_user,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.billing.entitlements import (
    check_vault_scheme_entitlement,
    get_plan_feature_snapshot,
    get_tenant_plan,
)
from alphalynx_api.rate_limit import get_client_ip

vaults_router = APIRouter(prefix="/api/v1/vaults", tags=["vaults"])


def _db_utc(dt: datetime) -> datetime:
    """将数据库读出的时间规范为 UTC（兼容 SQLite 剥离 tzinfo 的驱动行为）。"""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def ensure_earn_schemes_seeded(session: AsyncSession) -> list[EarnSchemeConfig]:
    """幂等初始化 8 大赚U方案（含 L4 三子模式共 10 个规范条目）配置表。"""
    existing = {
        row.scheme_code: row for row in (await session.scalars(select(EarnSchemeConfig))).all()
    }
    created_any = False
    for spec in EARN_SCHEME_PRESETS.values():
        if spec.scheme_code.value in existing:
            continue
        row = EarnSchemeConfig(
            scheme_code=spec.scheme_code.value,
            tier_label=spec.tier_label,
            label_zh=spec.label_zh,
            base_trading_mode=spec.base_trading_mode.value,
            max_leverage=spec.max_leverage,
            risk_per_trade_pct=spec.risk_per_trade_pct,
            daily_loss_limit_pct=spec.daily_loss_limit_pct,
            max_drawdown_limit_pct=spec.max_drawdown_limit_pct,
            max_symbol_weight_pct=spec.max_symbol_weight_pct,
            max_net_exposure_deviation_pct=spec.max_net_exposure_deviation_pct,
            min_liquidation_distance_pct=spec.min_liquidation_distance_pct,
            min_equity_usdt=spec.min_equity_usdt,
            max_equity_usdt=spec.max_equity_usdt,
            default_cooldown_days=spec.default_cooldown_days,
            min_cooldown_days=spec.min_cooldown_days,
            monthly_topup_limit=spec.monthly_topup_limit,
            monthly_topup_max_pct=spec.monthly_topup_max_pct,
            default_sweep_multiplier=spec.default_sweep_multiplier,
            default_lockbox_pct=spec.default_lockbox_pct,
            allowed_strategies_json=[],
            is_circuit_breaker_enabled=True,
            enabled_by_default=spec.enabled_by_default,
            requires_risk_disclosure=spec.requires_risk_disclosure,
            risk_sources_zh=spec.risk_sources_zh,
            drawdown_boundary_zh=spec.drawdown_boundary_zh,
        )
        session.add(row)
        existing[row.scheme_code] = row
        created_any = True

    if created_any:
        await session.flush()

    order = [c.value for c in EarnSchemeCode]
    return sorted(
        existing.values(),
        key=lambda item: order.index(item.scheme_code) if item.scheme_code in order else 999,
    )


def _scheme_to_dict(row: EarnSchemeConfig) -> dict[str, Any]:
    return {
        "scheme_code": row.scheme_code,
        "tier_label": row.tier_label,
        "label_zh": row.label_zh,
        "base_trading_mode": row.base_trading_mode,
        "max_leverage": format(row.max_leverage, "f"),
        "risk_per_trade_pct": format(row.risk_per_trade_pct, "f"),
        "daily_loss_limit_pct": format(row.daily_loss_limit_pct, "f"),
        "max_drawdown_limit_pct": format(row.max_drawdown_limit_pct, "f"),
        "max_symbol_weight_pct": (
            format(row.max_symbol_weight_pct, "f")
            if row.max_symbol_weight_pct is not None
            else None
        ),
        "max_net_exposure_deviation_pct": (
            format(row.max_net_exposure_deviation_pct, "f")
            if row.max_net_exposure_deviation_pct is not None
            else None
        ),
        "min_liquidation_distance_pct": (
            format(row.min_liquidation_distance_pct, "f")
            if row.min_liquidation_distance_pct is not None
            else None
        ),
        "min_equity_usdt": format(row.min_equity_usdt, "f"),
        "max_equity_usdt": (
            format(row.max_equity_usdt, "f") if row.max_equity_usdt is not None else None
        ),
        "default_cooldown_days": row.default_cooldown_days,
        "min_cooldown_days": row.min_cooldown_days,
        "monthly_topup_limit": row.monthly_topup_limit,
        "monthly_topup_max_pct": format(row.monthly_topup_max_pct, "f"),
        "default_sweep_multiplier": format(row.default_sweep_multiplier, "f"),
        "default_lockbox_pct": format(row.default_lockbox_pct, "f"),
        "is_circuit_breaker_enabled": row.is_circuit_breaker_enabled,
        "enabled_by_default": row.enabled_by_default,
        "requires_risk_disclosure": row.requires_risk_disclosure,
        "risk_sources_zh": row.risk_sources_zh,
        "drawdown_boundary_zh": row.drawdown_boundary_zh,
    }


def _vault_to_state(row: Vault) -> VaultState:
    return VaultState(
        vault_id=str(row.id),
        user_id=str(row.user_id),
        tenant_id=str(row.tenant_id),
        name=row.name,
        scheme_code=EarnSchemeCode(row.scheme_code),
        isolation_mode=VaultIsolationMode(row.isolation_mode),
        status=VaultStatus(row.status),
        initial_principal_usdt=row.initial_principal_usdt,
        current_equity_usdt=row.current_equity_usdt,
        peak_equity_usdt=row.peak_equity_usdt,
        daily_start_equity_usdt=row.daily_start_equity_usdt,
        daily_pnl_usdt=row.daily_pnl_usdt,
        available_budget_usdt=row.available_budget_usdt,
        realized_profit_usdt=row.realized_profit_usdt,
        lockbox_pct=row.lockbox_pct,
        lockbox_locked_usdt=row.lockbox_locked_usdt,
        sweep_multiplier=row.sweep_multiplier,
        total_swept_usdt=row.total_swept_usdt,
        barbell_rocket_ratio_pct=row.barbell_rocket_ratio_pct,
        safety_cushion_enabled=row.safety_cushion_enabled,
        safety_cushion_days=row.safety_cushion_days,
        safety_cushion_profit_usdt=row.safety_cushion_profit_usdt,
        started_at=_db_utc(row.started_at),
        cooldown_days=row.cooldown_days,
        cooldown_until=_db_utc(row.cooldown_until) if row.cooldown_until else None,
        topup_month=row.topup_month,
        topup_count_month=row.topup_count_month,
        topup_amount_month_usdt=row.topup_amount_month_usdt,
        risk_acknowledged=row.risk_acknowledged_at is not None,
        subaccount_uid=row.subaccount_uid,
    )


def _vault_to_dict(row: Vault) -> dict[str, Any]:
    st = _vault_to_state(row)
    dd_pct = st.drawdown_pct
    return {
        "id": str(row.id),
        "name": row.name,
        "exchange_account_id": str(row.exchange_account_id) if row.exchange_account_id else None,
        "parent_vault_id": str(row.parent_vault_id) if row.parent_vault_id else None,
        "scheme_code": row.scheme_code,
        "isolation_mode": row.isolation_mode,
        "subaccount_uid": row.subaccount_uid,
        "status": row.status,
        "initial_principal_usdt": format(row.initial_principal_usdt, "f"),
        "current_equity_usdt": format(row.current_equity_usdt, "f"),
        "peak_equity_usdt": format(row.peak_equity_usdt, "f"),
        "daily_pnl_usdt": format(row.daily_pnl_usdt, "f"),
        "available_budget_usdt": format(row.available_budget_usdt, "f"),
        "realized_profit_usdt": format(row.realized_profit_usdt, "f"),
        "lockbox_pct": format(row.lockbox_pct, "f"),
        "lockbox_locked_usdt": format(row.lockbox_locked_usdt, "f"),
        "sweep_multiplier": format(row.sweep_multiplier, "f"),
        "total_swept_usdt": format(row.total_swept_usdt, "f"),
        "barbell_rocket_ratio_pct": format(row.barbell_rocket_ratio_pct, "f"),
        "safety_cushion_enabled": row.safety_cushion_enabled,
        "safety_cushion_days": row.safety_cushion_days,
        "safety_cushion_profit_usdt": format(row.safety_cushion_profit_usdt, "f"),
        "safety_cushion_ratio": format(VaultManager.safety_cushion_ratio(st), "f"),
        "drawdown_pct": format(dd_pct, "f"),
        "drawdown_leverage_multiplier": format(
            compute_drawdown_leverage_multiplier(dd_pct), "f"
        ),
        "cooldown_days": row.cooldown_days,
        "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None,
        "topup_month": row.topup_month,
        "topup_count_month": row.topup_count_month,
        "topup_amount_month_usdt": format(row.topup_amount_month_usdt, "f"),
        "risk_acknowledged_at": (
            row.risk_acknowledged_at.isoformat() if row.risk_acknowledged_at else None
        ),
        "ai_persona": row.ai_persona,
        "autopilot_max_dd_pct": (
            format(row.autopilot_max_dd_pct, "f")
            if row.autopilot_max_dd_pct is not None
            else None
        ),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _ledger_to_dict(row: VaultLedgerEntry) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "vault_id": str(row.vault_id),
        "entry_type": row.entry_type,
        "amount_usdt": format(row.amount_usdt, "f"),
        "balance_after_usdt": format(row.balance_after_usdt, "f"),
        "lockbox_after_usdt": format(row.lockbox_after_usdt, "f"),
        "idempotency_key": row.idempotency_key,
        "description": row.description,
        "details": dict(row.details_json or {}),
        "created_at": row.created_at.isoformat(),
    }


class SizeCheckRequest(BaseModel):
    available_capital_usdt: str
    scheme_code: EarnSchemeCode
    min_notional_usdt: str = "5"
    requested_grid_count: int | None = None


class CreateVaultRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scheme_code: EarnSchemeCode
    exchange_account_id: uuid.UUID | None = None
    preferred_isolation_mode: VaultIsolationMode = VaultIsolationMode.PLATFORM_QUOTA
    initial_principal_usdt: str
    lockbox_pct: str = "25"
    sweep_multiplier: str = "2.0"
    barbell_rocket_ratio_pct: str = "10"
    safety_cushion_enabled: bool = False
    safety_cushion_days: int = Field(default=7, ge=1, le=90)
    safety_cushion_profit_usdt: str = "0"
    cooldown_days: int = Field(default=7, ge=3, le=90)
    risk_acknowledged: bool = False
    ai_persona: str | None = Field(default=None, max_length=48)
    autopilot_max_dd_pct: str | None = None


class SettleProfitRequest(BaseModel):
    realized_pnl_usdt: str
    idempotency_key: str = Field(min_length=4, max_length=128)
    note: str = Field(default="", max_length=256)


class TopupVaultRequest(BaseModel):
    amount_usdt: str
    total_user_equity_usdt: str
    idempotency_key: str = Field(min_length=4, max_length=128)


class LockboxWithdrawRequest(BaseModel):
    amount_usdt: str


class BarbellRebalanceRequest(BaseModel):
    rocket_vault_id: uuid.UUID | None = None
    rocket_equity_usdt: str | None = None
    idempotency_key: str = Field(min_length=4, max_length=128)


@vaults_router.get("/schemes", response_model=ApiResponse[list[dict[str, Any]]])
async def list_earn_schemes(
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """获取 8 大全谱系赚U方案矩阵（含真实风险来源、历史回撤边界与保护机制）。"""
    rows = await ensure_earn_schemes_seeded(session)
    return success_response([_scheme_to_dict(r) for r in rows])


@vaults_router.post("/size-check", response_model=ApiResponse[dict[str, Any]])
async def check_capital_size_compatibility(
    body: SizeCheckRequest,
) -> ApiResponse[dict[str, Any]]:
    """资金规模适配器预检：过滤不兼容方案并对小资金自动压缩网格格数。"""
    cap = to_decimal(body.available_capital_usdt)
    min_notional = to_decimal(body.min_notional_usdt)
    if cap <= ZERO or min_notional <= ZERO:
        raise ValidationError("可用资金与最小下单额必须大于 0")
    res = CapitalSizeAdapter.evaluate(
        available_capital_usdt=cap,
        scheme_code=body.scheme_code,
        min_notional_usdt=min_notional,
        requested_grid_count=body.requested_grid_count,
    )
    return success_response(
        {
            "available_capital_usdt": format(res.available_capital_usdt, "f"),
            "capital_tier": res.capital_tier,
            "scheme_code": res.scheme_code.value,
            "compatible": res.compatible,
            "reason": res.reason,
            "recommended_grid_count": res.recommended_grid_count,
            "compressed_from_grid_count": res.compressed_from_grid_count,
            "fallback_schemes": list(res.fallback_schemes),
        }
    )


@vaults_router.get("", response_model=ApiResponse[dict[str, Any]])
async def list_vaults(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """列出当前用户全部资金仓及利润保险箱汇总指标。"""
    rows = (
        await session.scalars(
            select(Vault).where(Vault.user_id == ctx.user_id).order_by(Vault.created_at.desc())
        )
    ).all()
    items = [_vault_to_dict(r) for r in rows]
    total_locked = sum((r.lockbox_locked_usdt for r in rows), ZERO)
    total_equity = sum((r.current_equity_usdt for r in rows), ZERO)
    cooling_count = sum(1 for r in rows if r.status == VaultStatus.COOLING_DOWN.value)
    return success_response(
        {
            "items": items,
            "summary": {
                "vaults_count": len(items),
                "total_equity_usdt": format(total_equity, "f"),
                "total_lockbox_locked_usdt": format(total_locked, "f"),
                "cooling_down_count": cooling_count,
            },
        }
    )


@vaults_router.get("/entitlements", response_model=ApiResponse[dict[str, Any]])
async def get_vault_entitlements(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """查询当前租户套餐解锁的 8 大方案与扩展能力配额快照。"""
    plan = await get_tenant_plan(session, ctx.tenant_id)
    return success_response({"plan_code": plan.code, **get_plan_feature_snapshot(plan.code)})


@vaults_router.post(
    "", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def create_vault(
    body: CreateVaultRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """创建隔离资金仓（强制套餐校验、冷静期校验、L4 ≤200U 隔离及风险确认检查）。"""
    await check_vault_scheme_entitlement(
        session,
        tenant_id=ctx.tenant_id,
        scheme_code=body.scheme_code.value,
        isolation_mode=body.preferred_isolation_mode.value,
    )
    principal = to_decimal(body.initial_principal_usdt)
    lockbox_pct = to_decimal(body.lockbox_pct)
    sweep_mult = to_decimal(body.sweep_multiplier)
    barbell_ratio = to_decimal(body.barbell_rocket_ratio_pct)
    cushion_profit = to_decimal(body.safety_cushion_profit_usdt)
    autopilot_dd = (
        to_decimal(body.autopilot_max_dd_pct) if body.autopilot_max_dd_pct is not None else None
    )

    if is_l4_rocket_scheme(body.scheme_code):
        active_cooldown = await session.scalar(
            select(Vault).where(
                Vault.user_id == ctx.user_id,
                Vault.status == VaultStatus.COOLING_DOWN.value,
            )
        )
        if active_cooldown is not None and (
            active_cooldown.cooldown_until is None
            or utc_now() < _db_utc(active_cooldown.cooldown_until)
        ):
            raise ValidationError("已有 L4 火箭仓处于冷静期锁定中，冷静期结束前禁止新建火箭仓")

    try:
        VaultManager.validate_scheme_creation(
            scheme_code=body.scheme_code,
            initial_principal_usdt=principal,
            risk_acknowledged=body.risk_acknowledged,
            sweep_multiplier=sweep_mult,
            lockbox_pct=lockbox_pct,
            barbell_rocket_ratio_pct=barbell_ratio,
            cooldown_days=body.cooldown_days,
        )
    except VaultRuleError as exc:
        raise ValidationError(str(exc)) from exc

    has_sub_perm = False
    has_withdraw_perm = False
    if body.exchange_account_id is not None:
        acct = await session.scalar(
            select(ExchangeAccount).where(
                ExchangeAccount.id == body.exchange_account_id,
                ExchangeAccount.user_id == ctx.user_id,
            )
        )
        if acct is None:
            raise NotFoundError("未找到关联的交易所账户")
        perms = dict(acct.permissions or {})
        has_withdraw_perm = bool(acct.has_withdraw_permission or perms.get("withdraw", False))
        has_sub_perm = bool(perms.get("subaccount", False) or perms.get("internal_transfer", False))

    try:
        eff_mode, sub_uid, iso_reason = await VaultManager.resolve_isolation(
            preferred_mode=body.preferred_isolation_mode,
            vault_name=body.name.strip(),
            initial_principal_usdt=principal,
            has_subaccount_transfer_permission=has_sub_perm,
            has_withdraw_permission=has_withdraw_perm,
        )
    except VaultRuleError as exc:
        raise ValidationError(str(exc)) from exc

    now_dt = utc_now()
    vault = Vault(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        name=body.name.strip(),
        exchange_account_id=body.exchange_account_id,
        scheme_code=body.scheme_code.value,
        isolation_mode=eff_mode.value,
        subaccount_uid=sub_uid,
        status=VaultStatus.ACTIVE.value,
        initial_principal_usdt=principal,
        current_equity_usdt=principal,
        peak_equity_usdt=principal,
        daily_start_equity_usdt=principal,
        daily_pnl_usdt=ZERO,
        available_budget_usdt=principal,
        realized_profit_usdt=ZERO,
        lockbox_pct=lockbox_pct,
        lockbox_locked_usdt=ZERO,
        sweep_multiplier=sweep_mult,
        total_swept_usdt=ZERO,
        barbell_rocket_ratio_pct=barbell_ratio,
        safety_cushion_enabled=body.safety_cushion_enabled,
        safety_cushion_days=body.safety_cushion_days,
        safety_cushion_profit_usdt=cushion_profit,
        started_at=now_dt,
        cooldown_days=max(VaultManager.MIN_COOLDOWN_DAYS, body.cooldown_days),
        topup_month=now_dt.strftime("%Y-%m"),
        topup_count_month=0,
        topup_amount_month_usdt=ZERO,
        risk_acknowledged_at=now_dt if body.risk_acknowledged else None,
        ai_persona=body.ai_persona,
        autopilot_max_dd_pct=autopilot_dd,
        metadata_json={"isolation_note": iso_reason},
    )
    session.add(vault)
    await session.flush()

    ledger = VaultLedgerEntry(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        vault_id=vault.id,
        entry_type=VaultLedgerType.DEPOSIT.value,
        amount_usdt=principal,
        balance_after_usdt=principal,
        lockbox_after_usdt=ZERO,
        idempotency_key=f"init-{vault.id}",
        description=f"创建资金仓初始入金 ({iso_reason})",
        details_json={"scheme_code": body.scheme_code.value, "isolation_mode": eff_mode.value},
    )
    session.add(ledger)
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="vault.create",
            resource_type="vault",
            resource_id=str(vault.id),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={
                "scheme_code": body.scheme_code.value,
                "principal_usdt": format(principal, "f"),
            },
        )
    )
    await session.flush()
    return success_response(_vault_to_dict(vault))


async def _get_owned_vault(
    session: AsyncSession, *, vault_id: uuid.UUID, user_id: uuid.UUID
) -> Vault:
    row = await session.scalar(
        select(Vault).where(Vault.id == vault_id, Vault.user_id == user_id)
    )
    if row is None:
        raise NotFoundError("资金仓不存在")
    return row


@vaults_router.get("/{vault_id}", response_model=ApiResponse[dict[str, Any]])
async def get_vault_detail(
    vault_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    row = await _get_owned_vault(session, vault_id=vault_id, user_id=ctx.user_id)
    return success_response(_vault_to_dict(row))


@vaults_router.get("/{vault_id}/ledger", response_model=ApiResponse[list[dict[str, Any]]])
async def list_vault_ledger(
    vault_id: uuid.UUID,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    await _get_owned_vault(session, vault_id=vault_id, user_id=ctx.user_id)
    entries = (
        await session.scalars(
            select(VaultLedgerEntry)
            .where(VaultLedgerEntry.vault_id == vault_id, VaultLedgerEntry.user_id == ctx.user_id)
            .order_by(VaultLedgerEntry.created_at.desc())
        )
    ).all()
    return success_response([_ledger_to_dict(e) for e in entries])


@vaults_router.post("/{vault_id}/settle-profit", response_model=ApiResponse[dict[str, Any]])
async def settle_vault_profit(
    vault_id: uuid.UUID,
    body: SettleProfitRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """结算已实现盈亏：盈利按比例只进不出锁入保险箱，翻倍自动抽离，触限触发冷静期。"""
    row = await _get_owned_vault(session, vault_id=vault_id, user_id=ctx.user_id)
    existing_entry = await session.scalar(
        select(VaultLedgerEntry).where(
            VaultLedgerEntry.vault_id == row.id,
            VaultLedgerEntry.idempotency_key == body.idempotency_key,
        )
    )
    if existing_entry is not None:
        return success_response(
            {
                "vault": _vault_to_dict(row),
                "idempotent_hit": True,
                "locked_to_lockbox_usdt": format(existing_entry.amount_usdt, "f"),
                "swept_to_treasury_usdt": "0",
            }
        )

    pnl = to_decimal(body.realized_pnl_usdt)
    st = _vault_to_state(row)
    res = VaultManager.apply_realized_profit_and_sweep(st, realized_pnl_usdt=pnl)
    up = res.updated_vault

    row.current_equity_usdt = up.current_equity_usdt
    row.peak_equity_usdt = up.peak_equity_usdt
    row.daily_pnl_usdt = up.daily_pnl_usdt
    row.realized_profit_usdt = up.realized_profit_usdt
    row.available_budget_usdt = up.available_budget_usdt
    row.lockbox_locked_usdt = up.lockbox_locked_usdt
    row.total_swept_usdt = up.total_swept_usdt

    spec = EARN_SCHEME_PRESETS[EarnSchemeCode(row.scheme_code)]
    if up.current_equity_usdt <= ZERO or up.drawdown_pct >= spec.max_drawdown_limit_pct or (
        up.daily_loss_pct >= spec.daily_loss_limit_pct
    ):
        cooled = VaultManager.trigger_cooldown(up)
        row.status = cooled.status.value
        row.cooldown_until = cooled.cooldown_until
        session.add(
            VaultLedgerEntry(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                vault_id=row.id,
                entry_type=VaultLedgerType.COOLDOWN_TRIGGERED.value,
                amount_usdt=ZERO,
                balance_after_usdt=row.current_equity_usdt,
                lockbox_after_usdt=row.lockbox_locked_usdt,
                idempotency_key=f"{body.idempotency_key}:cooldown",
                description="触及亏损/回撤上限，强制进入冷静期锁定",
            )
        )

    session.add(
        VaultLedgerEntry(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            vault_id=row.id,
            entry_type=VaultLedgerType.LOCKBOX_LOCK.value,
            amount_usdt=res.locked_to_lockbox_usdt,
            balance_after_usdt=row.available_budget_usdt,
            lockbox_after_usdt=row.lockbox_locked_usdt,
            idempotency_key=body.idempotency_key,
            description=body.note or "已实现盈亏结算与保险箱锁定",
            details_json={
                "realized_pnl_usdt": format(pnl, "f"),
                "locked_to_lockbox_usdt": format(res.locked_to_lockbox_usdt, "f"),
                "swept_to_treasury_usdt": format(res.swept_to_treasury_usdt, "f"),
            },
        )
    )
    if res.triggered_sweep:
        session.add(
            VaultLedgerEntry(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                vault_id=row.id,
                entry_type=VaultLedgerType.PROFIT_SWEEP.value,
                amount_usdt=res.swept_to_treasury_usdt,
                balance_after_usdt=row.available_budget_usdt,
                lockbox_after_usdt=row.lockbox_locked_usdt,
                idempotency_key=f"{body.idempotency_key}:sweep",
                description="达到翻倍/N倍抽离阈值，自动抽回本金与 50% 利润至金库",
            )
        )
    await session.flush()
    return success_response(
        {
            "vault": _vault_to_dict(row),
            "idempotent_hit": False,
            "locked_to_lockbox_usdt": format(res.locked_to_lockbox_usdt, "f"),
            "swept_to_treasury_usdt": format(res.swept_to_treasury_usdt, "f"),
        }
    )


@vaults_router.post("/{vault_id}/lockbox-withdraw", response_model=ApiResponse[dict[str, Any]])
async def forbid_lockbox_withdraw(
    vault_id: uuid.UUID,
    body: LockboxWithdrawRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """利润保险箱严格“只进不出”：任何转出请求均强制拦截返回 400。"""
    await _get_owned_vault(session, vault_id=vault_id, user_id=ctx.user_id)
    _ = body.amount_usdt
    try:
        VaultManager.withdraw_from_lockbox()
    except VaultRuleError as exc:
        raise ValidationError(str(exc)) from exc
    return success_response({"locked": True})


@vaults_router.post("/{vault_id}/topup", response_model=ApiResponse[dict[str, Any]])
async def topup_vault(
    vault_id: uuid.UUID,
    body: TopupVaultRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """向资金仓补充资金（强制校验冷静期锁死、每月补仓次数与占总资金比例上限）。"""
    row = await _get_owned_vault(session, vault_id=vault_id, user_id=ctx.user_id)
    amount = to_decimal(body.amount_usdt)
    total_user_eq = to_decimal(body.total_user_equity_usdt)

    try:
        updated = VaultManager.validate_and_apply_topup(
            _vault_to_state(row),
            amount_usdt=amount,
            total_user_equity_usdt=total_user_eq,
        )
    except VaultRuleError as exc:
        raise ValidationError(str(exc)) from exc

    row.current_equity_usdt = updated.current_equity_usdt
    row.peak_equity_usdt = updated.peak_equity_usdt
    row.available_budget_usdt = updated.available_budget_usdt
    row.topup_month = updated.topup_month
    row.topup_count_month = updated.topup_count_month
    row.topup_amount_month_usdt = updated.topup_amount_month_usdt

    session.add(
        VaultLedgerEntry(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            vault_id=row.id,
            entry_type=VaultLedgerType.TOPUP.value,
            amount_usdt=amount,
            balance_after_usdt=row.available_budget_usdt,
            lockbox_after_usdt=row.lockbox_locked_usdt,
            idempotency_key=body.idempotency_key,
            description=f"资金仓补仓 {amount}U（本月第 {row.topup_count_month} 次）",
        )
    )
    await session.flush()
    return success_response(_vault_to_dict(row))


@vaults_router.post("/{vault_id}/barbell-rebalance", response_model=ApiResponse[dict[str, Any]])
async def rebalance_barbell_vault(
    vault_id: uuid.UUID,
    body: BarbellRebalanceRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """S1 杠铃自动双引擎再平衡：回流火箭仓多余利润至金库或校准目标比例（5%–25%）。"""
    treasury_vault = await _get_owned_vault(session, vault_id=vault_id, user_id=ctx.user_id)
    rocket_eq = (
        to_decimal(body.rocket_equity_usdt) if body.rocket_equity_usdt is not None else None
    )
    rocket_row: Vault | None = None
    if body.rocket_vault_id is not None:
        rocket_row = await _get_owned_vault(
            session, vault_id=body.rocket_vault_id, user_id=ctx.user_id
        )
        rocket_eq = rocket_row.current_equity_usdt
    if rocket_eq is None:
        rocket_eq = ZERO

    try:
        plan = VaultManager.compute_barbell_rebalance(
            vault_equity_usdt=treasury_vault.current_equity_usdt,
            rocket_equity_usdt=rocket_eq,
            rocket_ratio_pct=treasury_vault.barbell_rocket_ratio_pct,
        )
    except VaultRuleError as exc:
        raise ValidationError(str(exc)) from exc

    if plan.direction == "rocket_to_vault" and plan.transfer_usdt > ZERO:
        move_back = (
            min(rocket_row.available_budget_usdt, plan.transfer_usdt)
            if rocket_row is not None
            else plan.transfer_usdt
        )
        treasury_vault.current_equity_usdt += move_back
        treasury_vault.available_budget_usdt += move_back
        treasury_vault.peak_equity_usdt = max(
            treasury_vault.peak_equity_usdt, treasury_vault.current_equity_usdt
        )
        if rocket_row is not None:
            rocket_row.current_equity_usdt = max(
                ZERO, rocket_row.current_equity_usdt - move_back
            )
            rocket_row.available_budget_usdt = max(
                ZERO, rocket_row.available_budget_usdt - move_back
            )
    elif plan.direction == "vault_to_rocket" and plan.transfer_usdt > ZERO:
        move = min(treasury_vault.available_budget_usdt, plan.transfer_usdt)
        treasury_vault.current_equity_usdt = max(ZERO, treasury_vault.current_equity_usdt - move)
        treasury_vault.available_budget_usdt = max(
            ZERO, treasury_vault.available_budget_usdt - move
        )
        if rocket_row is not None:
            rocket_row.current_equity_usdt += move
            rocket_row.available_budget_usdt += move

    session.add(
        VaultLedgerEntry(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            vault_id=treasury_vault.id,
            entry_type=VaultLedgerType.BARBELL_REBALANCE.value,
            amount_usdt=plan.transfer_usdt,
            balance_after_usdt=treasury_vault.available_budget_usdt,
            lockbox_after_usdt=treasury_vault.lockbox_locked_usdt,
            idempotency_key=body.idempotency_key,
            description=f"S1 杠铃再平衡 ({plan.direction}): {plan.transfer_usdt}U",
            details_json={
                "direction": plan.direction,
                "target_vault_usdt": format(plan.target_vault_usdt, "f"),
                "target_rocket_usdt": format(plan.target_rocket_usdt, "f"),
            },
        )
    )
    await session.flush()
    return success_response(
        {
            "plan": {
                "total_equity_usdt": format(plan.total_equity_usdt, "f"),
                "target_vault_usdt": format(plan.target_vault_usdt, "f"),
                "target_rocket_usdt": format(plan.target_rocket_usdt, "f"),
                "direction": plan.direction,
                "transfer_usdt": format(plan.transfer_usdt, "f"),
            },
            "vault": _vault_to_dict(treasury_vault),
        }
    )
