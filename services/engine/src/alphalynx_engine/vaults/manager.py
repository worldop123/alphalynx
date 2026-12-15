"""Vaults 资金仓、利润保险箱、盈利抽离、回撤阶梯降杠杆、冷静期与资金规模适配器。

严格遵循 系统安全架构规范：
- 全额采用 Decimal 精确算术与 UTC 时间；
- 支持交易所子账户物理划转（严禁提现权限）与平台严格额度隔离双模式；
- 利润保险箱严格“只进不出”，禁止任何回退或提现式解锁至交易额度；
- L4 火箭仓实施本金隔离、翻倍自动抽离、触限 ≥3 天（默认 7 天）冷静期与月度补仓上限。
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Protocol, runtime_checkable

from alphalynx_shared.enums import (
    EARN_SCHEME_PRESETS,
    EarnSchemeCode,
    VaultIsolationMode,
    VaultStatus,
    is_l4_rocket_scheme,
)
from alphalynx_shared.types import HUNDRED, ONE, ZERO, ensure_utc, utc_now


class VaultRuleError(ValueError):
    """违反资金仓隔离、保险箱单向性、冷静期或月度补仓约束。"""


@runtime_checkable
class SubaccountTransferAdapter(Protocol):
    """支持子账户隔离与账户内划转的交易所适配器协议（严禁包含外部提现方法）。"""

    async def create_subaccount(self, label: str) -> str:
        """创建隔离交易子账户并返回 subaccount_uid。"""

    async def internal_transfer(
        self,
        *,
        asset: str,
        amount: Decimal,
        from_account: str,
        to_account: str,
    ) -> str:
        """在主账户与隔离交易子账户之间执行内部划转并返回流水号。"""


@dataclass(frozen=True, slots=True)
class VaultState:
    """资金仓领域状态快照（全 Decimal 精度）。"""

    vault_id: str
    user_id: str
    tenant_id: str
    name: str
    scheme_code: EarnSchemeCode
    isolation_mode: VaultIsolationMode
    status: VaultStatus
    initial_principal_usdt: Decimal
    current_equity_usdt: Decimal
    peak_equity_usdt: Decimal
    daily_start_equity_usdt: Decimal
    daily_pnl_usdt: Decimal
    available_budget_usdt: Decimal
    realized_profit_usdt: Decimal = ZERO
    lockbox_pct: Decimal = Decimal("25")
    lockbox_locked_usdt: Decimal = ZERO
    sweep_multiplier: Decimal = Decimal("2.0")
    total_swept_usdt: Decimal = ZERO
    barbell_rocket_ratio_pct: Decimal = Decimal("10")
    safety_cushion_enabled: bool = False
    safety_cushion_days: int = 7
    safety_cushion_profit_usdt: Decimal = ZERO
    started_at: datetime | None = None
    cooldown_days: int = 7
    cooldown_until: datetime | None = None
    topup_month: str = ""
    topup_count_month: int = 0
    topup_amount_month_usdt: Decimal = ZERO
    risk_acknowledged: bool = False
    subaccount_uid: str | None = None

    @property
    def drawdown_pct(self) -> Decimal:
        """相对历史最高水位的回撤百分比。"""
        if self.peak_equity_usdt <= ZERO or self.current_equity_usdt >= self.peak_equity_usdt:
            return ZERO
        return ((self.peak_equity_usdt - self.current_equity_usdt) / self.peak_equity_usdt) * (
            HUNDRED
        )

    @property
    def daily_loss_pct(self) -> Decimal:
        """当日亏损百分比（盈利时为 0）。"""
        if self.daily_start_equity_usdt <= ZERO or self.daily_pnl_usdt >= ZERO:
            return ZERO
        return (abs(self.daily_pnl_usdt) / self.daily_start_equity_usdt) * HUNDRED


@dataclass(frozen=True, slots=True)
class LockboxSweepResult:
    """单次已实现盈利锁入保险箱与翻倍盈利抽离的计算结果。"""

    updated_vault: VaultState
    locked_to_lockbox_usdt: Decimal
    swept_to_treasury_usdt: Decimal
    triggered_sweep: bool


@dataclass(frozen=True, slots=True)
class BarbellRebalancePlan:
    """S1 杠铃自动双引擎再平衡方案。"""

    total_equity_usdt: Decimal
    target_vault_usdt: Decimal
    target_rocket_usdt: Decimal
    rocket_delta_usdt: Decimal
    direction: str  # "rocket_to_vault" | "vault_to_rocket" | "balanced"
    transfer_usdt: Decimal


@dataclass(frozen=True, slots=True)
class CapitalAdaptationResult:
    """资金规模适配器评估输出。"""

    available_capital_usdt: Decimal
    capital_tier: str
    scheme_code: EarnSchemeCode
    compatible: bool
    reason: str
    recommended_grid_count: int | None
    compressed_from_grid_count: int | None
    fallback_schemes: tuple[str, ...] = ()


def compute_drawdown_leverage_multiplier(drawdown_pct: Decimal) -> Decimal:
    """回撤阶梯降杠杆系数：10% -> 50%、20% -> 25%、30% -> 0（仅允许平仓）。"""
    if drawdown_pct >= Decimal("30"):
        return ZERO
    if drawdown_pct >= Decimal("20"):
        return Decimal("0.25")
    if drawdown_pct >= Decimal("10"):
        return Decimal("0.50")
    return ONE


class VaultManager:
    """资金仓隔离、保险箱、盈利抽离、冷静期与杠铃再平衡核心引擎。"""

    MIN_COOLDOWN_DAYS = 3
    DEFAULT_COOLDOWN_DAYS = 7

    @staticmethod
    def validate_scheme_creation(
        *,
        scheme_code: EarnSchemeCode,
        initial_principal_usdt: Decimal,
        risk_acknowledged: bool,
        sweep_multiplier: Decimal,
        lockbox_pct: Decimal,
        barbell_rocket_ratio_pct: Decimal,
        cooldown_days: int,
    ) -> None:
        """创建资金仓前的硬性合规与边界校验。"""
        spec = EARN_SCHEME_PRESETS[scheme_code]
        if initial_principal_usdt <= ZERO:
            raise VaultRuleError("资金仓初始本金必须大于 0")
        if initial_principal_usdt < spec.min_equity_usdt:
            raise VaultRuleError(
                f"{spec.label_zh} 最低建议/允许启动资金为 {spec.min_equity_usdt}U"
            )
        if spec.requires_risk_disclosure and not risk_acknowledged:
            raise VaultRuleError(f"{spec.label_zh} 默认关闭，必须先签署高风险告知确认")
        if spec.max_equity_usdt is not None and initial_principal_usdt > spec.max_equity_usdt:
            raise VaultRuleError(
                f"{spec.label_zh} 单仓权益硬上限为 {spec.max_equity_usdt}U（物理封顶隔离）"
            )
        if sweep_multiplier < Decimal("1.5") or sweep_multiplier > Decimal("5"):
            raise VaultRuleError("盈利抽离倍数必须在 1.5x 至 5.0x 之间")
        if lockbox_pct < ZERO or lockbox_pct > Decimal("80"):
            raise VaultRuleError("利润保险箱划转比例必须在 0% 至 80% 之间")
        if barbell_rocket_ratio_pct < Decimal("5") or barbell_rocket_ratio_pct > Decimal("25"):
            raise VaultRuleError("杠铃火箭仓配置比例必须在 5% 至 25% 之间")
        if cooldown_days < VaultManager.MIN_COOLDOWN_DAYS:
            raise VaultRuleError(
                f"冷静期不得低于平台最短下限 {VaultManager.MIN_COOLDOWN_DAYS} 天"
            )

    @staticmethod
    async def resolve_isolation(
        *,
        preferred_mode: VaultIsolationMode,
        vault_name: str,
        initial_principal_usdt: Decimal,
        subaccount_adapter: SubaccountTransferAdapter | None = None,
        has_subaccount_transfer_permission: bool = False,
        has_withdraw_permission: bool = False,
    ) -> tuple[VaultIsolationMode, str | None, str]:
        """初始化资金仓隔离方式：有安全子账户权限时建仓划转，否则降级为平台严格额度隔离。"""
        if has_withdraw_permission:
            raise VaultRuleError("安全红线拦截：严禁使用带外部提现权限的 API Key 创建资金仓")

        if (
            preferred_mode == VaultIsolationMode.EXCHANGE_SUBACCOUNT
            and subaccount_adapter is not None
            and has_subaccount_transfer_permission
        ):
            sub_uid = await subaccount_adapter.create_subaccount(f"lynx-{vault_name[:24]}")
            tx_id = await subaccount_adapter.internal_transfer(
                asset="USDT",
                amount=initial_principal_usdt,
                from_account="MAIN",
                to_account=sub_uid,
            )
            return (
                VaultIsolationMode.EXCHANGE_SUBACCOUNT,
                sub_uid,
                f"交易所子账户物理隔离已激活 (subaccount={sub_uid}, transfer={tx_id})",
            )

        return (
            VaultIsolationMode.PLATFORM_QUOTA,
            None,
            "已切换为平台严格额度隔离模式（不依赖交易所子账户权限）",
        )

    @staticmethod
    def safety_cushion_ratio(vault: VaultState, *, now: datetime | None = None) -> Decimal:
        """安全垫渐进放量系数：新仓未过安全垫前仅允许 50% 预算试跑。"""
        if not vault.safety_cushion_enabled:
            return ONE
        ref_now = ensure_utc(now) if now is not None else utc_now()
        started = ensure_utc(vault.started_at) if vault.started_at is not None else ref_now
        elapsed_days = max(0, (ref_now - started).days)
        if elapsed_days >= vault.safety_cushion_days:
            return ONE
        if (
            vault.safety_cushion_profit_usdt > ZERO
            and vault.realized_profit_usdt >= vault.safety_cushion_profit_usdt
        ):
            return ONE
        return Decimal("0.5")

    @staticmethod
    def apply_realized_profit_and_sweep(
        vault: VaultState,
        *,
        realized_pnl_usdt: Decimal,
    ) -> LockboxSweepResult:
        """结算已实现盈亏：盈利按比例只进不出锁入保险箱，达 N 倍本金自动抽离本金与 50% 利润。"""
        new_equity = max(ZERO, vault.current_equity_usdt + realized_pnl_usdt)
        new_peak = max(vault.peak_equity_usdt, new_equity)
        new_daily_pnl = vault.daily_pnl_usdt + realized_pnl_usdt
        new_realized = vault.realized_profit_usdt + realized_pnl_usdt
        new_budget = max(ZERO, vault.available_budget_usdt + realized_pnl_usdt)

        locked_delta = ZERO
        if realized_pnl_usdt > ZERO and vault.lockbox_pct > ZERO:
            raw_lock = (realized_pnl_usdt * vault.lockbox_pct) / HUNDRED
            locked_delta = min(new_budget, raw_lock).quantize(
                Decimal("0.00000001"), rounding=ROUND_DOWN
            )
            new_budget = max(ZERO, new_budget - locked_delta)

        new_lockbox = vault.lockbox_locked_usdt + locked_delta
        swept_delta = ZERO
        triggered_sweep = False

        sweep_trigger_equity = vault.initial_principal_usdt * vault.sweep_multiplier
        if vault.initial_principal_usdt > ZERO and new_budget >= sweep_trigger_equity:
            profit_above_principal = max(ZERO, new_budget - vault.initial_principal_usdt)
            candidate_sweep = (
                vault.initial_principal_usdt + profit_above_principal * Decimal("0.5")
            ).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
            swept_delta = min(new_budget, candidate_sweep)
            if swept_delta > ZERO:
                triggered_sweep = True
                new_budget = max(ZERO, new_budget - swept_delta)
                new_equity = max(ZERO, new_equity - swept_delta)

        updated = replace(
            vault,
            current_equity_usdt=new_equity,
            peak_equity_usdt=new_peak,
            daily_pnl_usdt=new_daily_pnl,
            realized_profit_usdt=new_realized,
            available_budget_usdt=new_budget,
            lockbox_locked_usdt=new_lockbox,
            total_swept_usdt=vault.total_swept_usdt + swept_delta,
        )
        return LockboxSweepResult(
            updated_vault=updated,
            locked_to_lockbox_usdt=locked_delta,
            swept_to_treasury_usdt=swept_delta,
            triggered_sweep=triggered_sweep,
        )

    @staticmethod
    def withdraw_from_lockbox(*_args: Any, **_kwargs: Any) -> Decimal:
        """利润保险箱硬性“只进不出”保护：任何调用都直接拒绝解锁回流至交易仓。"""
        raise VaultRuleError("利润保险箱采用只进不出刚性隔离，禁止将锁定额度转回机器人交易预算")

    @staticmethod
    def trigger_cooldown(
        vault: VaultState,
        *,
        now: datetime | None = None,
    ) -> VaultState:
        """触发 L4/资金仓冷静期（强制至少 3 天，默认 7 天）。"""
        ref_now = now or utc_now()
        eff_days = max(VaultManager.MIN_COOLDOWN_DAYS, vault.cooldown_days)
        return replace(
            vault,
            status=VaultStatus.COOLING_DOWN,
            cooldown_days=eff_days,
            cooldown_until=ref_now + timedelta(days=eff_days),
        )

    @staticmethod
    def validate_and_apply_topup(
        vault: VaultState,
        *,
        amount_usdt: Decimal,
        total_user_equity_usdt: Decimal,
        now: datetime | None = None,
    ) -> VaultState:
        """校验冷静期与每月补仓上限后执行资金仓补仓。"""
        if amount_usdt <= ZERO:
            raise VaultRuleError("补仓金额必须大于 0")
        if total_user_equity_usdt <= ZERO:
            raise VaultRuleError("账户总权益必须大于 0")

        ref_now = ensure_utc(now) if now is not None else utc_now()
        cooldown_until = (
            ensure_utc(vault.cooldown_until) if vault.cooldown_until is not None else None
        )
        if vault.status == VaultStatus.COOLING_DOWN or (
            cooldown_until is not None and ref_now < cooldown_until
        ):
            until_str = cooldown_until.isoformat() if cooldown_until else "冷静期结束前"
            raise VaultRuleError(
                f"资金仓处于冷静期锁定状态（解除时间 {until_str}），禁止追加资金"
            )

        spec = EARN_SCHEME_PRESETS[vault.scheme_code]
        cur_month = ref_now.strftime("%Y-%m")
        count_this_month = vault.topup_count_month if vault.topup_month == cur_month else 0
        amount_this_month = (
            vault.topup_amount_month_usdt if vault.topup_month == cur_month else ZERO
        )

        if is_l4_rocket_scheme(vault.scheme_code) or spec.monthly_topup_limit > 0:
            if count_this_month >= spec.monthly_topup_limit:
                raise VaultRuleError(
                    f"该方案每月最多补仓 {spec.monthly_topup_limit} 次（本月已用尽）"
                )
            max_month_amount = (total_user_equity_usdt * spec.monthly_topup_max_pct) / HUNDRED
            if amount_this_month + amount_usdt > max_month_amount:
                raise VaultRuleError(
                    f"本月累计补仓 {amount_this_month + amount_usdt}U "
                    f"超过账户总资金 {spec.monthly_topup_max_pct}% 上限 ({max_month_amount}U)"
                )

        if spec.max_equity_usdt is not None and (
            vault.current_equity_usdt + amount_usdt > spec.max_equity_usdt
        ):
            raise VaultRuleError(
                f"补仓后权益将超过 {spec.label_zh} 硬上限 {spec.max_equity_usdt}U"
            )

        return replace(
            vault,
            current_equity_usdt=vault.current_equity_usdt + amount_usdt,
            peak_equity_usdt=max(vault.peak_equity_usdt, vault.current_equity_usdt + amount_usdt),
            available_budget_usdt=vault.available_budget_usdt + amount_usdt,
            topup_month=cur_month,
            topup_count_month=count_this_month + 1,
            topup_amount_month_usdt=amount_this_month + amount_usdt,
        )

    @staticmethod
    def compute_barbell_rebalance(
        *,
        vault_equity_usdt: Decimal,
        rocket_equity_usdt: Decimal,
        rocket_ratio_pct: Decimal = Decimal("10"),
    ) -> BarbellRebalancePlan:
        """计算 S1 杠铃双引擎（默认 90% 金库 + 10% 火箭，5%–25% 可调）的再平衡划转计划。"""
        if rocket_ratio_pct < Decimal("5") or rocket_ratio_pct > Decimal("25"):
            raise VaultRuleError("杠铃火箭比例必须在 5% 至 25% 之间")
        total = max(ZERO, vault_equity_usdt + rocket_equity_usdt)
        target_rocket = ((total * rocket_ratio_pct) / HUNDRED).quantize(
            Decimal("0.00000001"), rounding=ROUND_DOWN
        )
        target_vault = total - target_rocket
        delta = rocket_equity_usdt - target_rocket
        if delta > Decimal("0.01"):
            return BarbellRebalancePlan(
                total_equity_usdt=total,
                target_vault_usdt=target_vault,
                target_rocket_usdt=target_rocket,
                rocket_delta_usdt=-delta,
                direction="rocket_to_vault",
                transfer_usdt=delta,
            )
        if delta < Decimal("-0.01"):
            return BarbellRebalancePlan(
                total_equity_usdt=total,
                target_vault_usdt=target_vault,
                target_rocket_usdt=target_rocket,
                rocket_delta_usdt=-delta,
                direction="vault_to_rocket",
                transfer_usdt=abs(delta),
            )
        return BarbellRebalancePlan(
            total_equity_usdt=total,
            target_vault_usdt=target_vault,
            target_rocket_usdt=target_rocket,
            rocket_delta_usdt=ZERO,
            direction="balanced",
            transfer_usdt=ZERO,
        )


class CapitalSizeAdapter:
    """资金规模适配器：按四档可用资金过滤不可运行方案，并为小资金网格自动压缩格数。"""

    @staticmethod
    def classify_tier(capital_usdt: Decimal) -> str:
        """划分 20–100U / 100–1000U / 1000–10000U / 10000U+ 资金分档。"""
        if capital_usdt < Decimal("100"):
            return "micro_20_100"
        if capital_usdt < Decimal("1000"):
            return "starter_100_1000"
        if capital_usdt < Decimal("10000"):
            return "growth_1000_10000"
        return "institutional_10000_plus"

    @staticmethod
    def evaluate(
        *,
        available_capital_usdt: Decimal,
        scheme_code: EarnSchemeCode,
        min_notional_usdt: Decimal = Decimal("5"),
        requested_grid_count: int | None = None,
    ) -> CapitalAdaptationResult:
        """检查方案与当前资金/交易所最小下单额兼容性，必要时压缩网格格数并推荐替代方案。"""
        tier = CapitalSizeAdapter.classify_tier(available_capital_usdt)
        spec = EARN_SCHEME_PRESETS[scheme_code]
        min_req = max(spec.min_equity_usdt, min_notional_usdt)

        if available_capital_usdt < min_req:
            fallbacks = tuple(
                s.scheme_code.value
                for s in EARN_SCHEME_PRESETS.values()
                if s.min_equity_usdt <= available_capital_usdt
                and (s.max_equity_usdt is None or available_capital_usdt <= s.max_equity_usdt)
            )
            return CapitalAdaptationResult(
                available_capital_usdt=available_capital_usdt,
                capital_tier=tier,
                scheme_code=scheme_code,
                compatible=False,
                reason=(
                    f"当前资金 {available_capital_usdt}U 低于 {spec.label_zh} 最小启动要求 "
                    f"{min_req}U（含交易所最小下单额 {min_notional_usdt}U）"
                ),
                recommended_grid_count=None,
                compressed_from_grid_count=requested_grid_count,
                fallback_schemes=fallbacks,
            )

        if spec.max_equity_usdt is not None and available_capital_usdt > spec.max_equity_usdt:
            fallbacks = tuple(
                s.scheme_code.value
                for s in EARN_SCHEME_PRESETS.values()
                if s.max_equity_usdt is None or available_capital_usdt <= s.max_equity_usdt
            )
            return CapitalAdaptationResult(
                available_capital_usdt=available_capital_usdt,
                capital_tier=tier,
                scheme_code=scheme_code,
                compatible=False,
                reason=(
                    f"当前资金 {available_capital_usdt}U 超出 {spec.label_zh} 单仓物理隔离上限 "
                    f"{spec.max_equity_usdt}U，建议拆分为 S1 杠铃双引擎方案"
                ),
                recommended_grid_count=None,
                compressed_from_grid_count=requested_grid_count,
                fallback_schemes=fallbacks,
            )

        if requested_grid_count is not None and requested_grid_count > 0:
            eff_min = max(min_notional_usdt, Decimal("5"))
            max_viable_grids = int((available_capital_usdt / eff_min).to_integral_value(
                rounding=ROUND_DOWN
            ))
            if max_viable_grids < 2:
                return CapitalAdaptationResult(
                    available_capital_usdt=available_capital_usdt,
                    capital_tier=tier,
                    scheme_code=scheme_code,
                    compatible=False,
                    reason=(
                        f"资金 {available_capital_usdt}U 仅能覆盖 {max_viable_grids} 格"
                        f"（每格最小名义额 {eff_min}U），不足以运行网格策略（至少 2 格）"
                    ),
                    recommended_grid_count=None,
                    compressed_from_grid_count=requested_grid_count,
                    fallback_schemes=("l0_fixed_yield", "l4_rocket_profit_snowball"),
                )
            if requested_grid_count > max_viable_grids:
                return CapitalAdaptationResult(
                    available_capital_usdt=available_capital_usdt,
                    capital_tier=tier,
                    scheme_code=scheme_code,
                    compatible=True,
                    reason=(
                        f"小资金自动保护：原 {requested_grid_count} 格每格资金不足 {eff_min}U，"
                        f"已自动压缩为 {max_viable_grids} 格确保每格可成交"
                    ),
                    recommended_grid_count=max_viable_grids,
                    compressed_from_grid_count=requested_grid_count,
                    fallback_schemes=(),
                )
            return CapitalAdaptationResult(
                available_capital_usdt=available_capital_usdt,
                capital_tier=tier,
                scheme_code=scheme_code,
                compatible=True,
                reason="资金规模与网格格数匹配通过",
                recommended_grid_count=requested_grid_count,
                compressed_from_grid_count=None,
                fallback_schemes=(),
            )

        return CapitalAdaptationResult(
            available_capital_usdt=available_capital_usdt,
            capital_tier=tier,
            scheme_code=scheme_code,
            compatible=True,
            reason="资金规模校验通过",
            recommended_grid_count=None,
            compressed_from_grid_count=None,
            fallback_schemes=(),
        )
