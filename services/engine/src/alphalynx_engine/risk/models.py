"""Lynx Shield 风控领域模型、责任链上下文与 7 种交易模式参数校验器。"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import (
    EARN_SCHEME_PRESETS,
    TRADING_MODE_PRESETS,
    AccountEnvironment,
    CircuitBreakerAction,
    EarnSchemeCode,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    RiskEventSeverity,
    RiskRuleAction,
    TradingMode,
    VaultStatus,
)
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_decimal


@dataclass(frozen=True, slots=True)
class RiskPolicy:
    """交易模式对应的硬性风控策略参数（熔断阈值在任何模式下均不可关闭）。"""

    mode: TradingMode
    max_leverage: Decimal
    risk_per_trade_pct: Decimal
    daily_loss_limit_pct: Decimal
    max_drawdown_limit_pct: Decimal
    allowed_strategies: tuple[str, ...] = ()
    is_circuit_breaker_enabled: bool = True
    extreme_mode_enabled: bool = False
    extreme_risk_acknowledged: bool = False
    max_extreme_equity_usdt: Decimal = Decimal("200")
    circuit_breaker_action: CircuitBreakerAction = CircuitBreakerAction.STOP_NEW_ORDERS
    require_stop_loss: bool | None = None
    earn_scheme: EarnSchemeCode | None = None

    def __post_init__(self) -> None:
        if not self.is_circuit_breaker_enabled:
            raise ValueError("日亏损熔断和总回撤熔断在任何模式下都不可关闭")
        if self.daily_loss_limit_pct <= ZERO or self.max_drawdown_limit_pct <= ZERO:
            raise ValueError("日亏损熔断%与总回撤熔断%必须大于 0")
        if self.max_leverage < ONE or self.max_leverage > Decimal("20"):
            raise ValueError("最大杠杆必须在 1x 到 20x 安全上限之间")
        if self.risk_per_trade_pct <= ZERO or self.risk_per_trade_pct > Decimal("10"):
            raise ValueError("单笔风险比例必须在 (0, 10%] 之间")

    @classmethod
    def from_mode(
        cls,
        mode: TradingMode,
        *,
        allowed_strategies: tuple[str, ...] = (),
        max_leverage: Decimal | None = None,
        risk_per_trade_pct: Decimal | None = None,
        daily_loss_limit_pct: Decimal | None = None,
        max_drawdown_limit_pct: Decimal | None = None,
        extreme_mode_enabled: bool = False,
        extreme_risk_acknowledged: bool = False,
        circuit_breaker_action: CircuitBreakerAction = CircuitBreakerAction.STOP_NEW_ORDERS,
        require_stop_loss: bool | None = None,
    ) -> "RiskPolicy":
        """根据交易模式构造并校验不可绕过的硬风控规格。"""
        preset = TRADING_MODE_PRESETS.get(mode)
        if preset is not None:
            return cls(
                mode=mode,
                max_leverage=preset.max_leverage,
                risk_per_trade_pct=preset.risk_per_trade_pct,
                daily_loss_limit_pct=preset.daily_loss_limit_pct,
                max_drawdown_limit_pct=preset.max_drawdown_limit_pct,
                allowed_strategies=allowed_strategies,
                is_circuit_breaker_enabled=True,
                extreme_mode_enabled=(
                    extreme_mode_enabled if mode == TradingMode.EXTREME else False
                ),
                extreme_risk_acknowledged=(
                    extreme_risk_acknowledged if mode == TradingMode.EXTREME else False
                ),
                circuit_breaker_action=circuit_breaker_action,
                require_stop_loss=require_stop_loss,
            )

        # AI 托管与自定义模式同样必须强制配置日亏损与总回撤熔断上限
        steady = TRADING_MODE_PRESETS[TradingMode.STEADY]
        return cls(
            mode=mode,
            max_leverage=(
                to_decimal(max_leverage) if max_leverage is not None else steady.max_leverage
            ),
            risk_per_trade_pct=(
                to_decimal(risk_per_trade_pct)
                if risk_per_trade_pct is not None
                else steady.risk_per_trade_pct
            ),
            daily_loss_limit_pct=(
                to_decimal(daily_loss_limit_pct)
                if daily_loss_limit_pct is not None
                else steady.daily_loss_limit_pct
            ),
            max_drawdown_limit_pct=(
                to_decimal(max_drawdown_limit_pct)
                if max_drawdown_limit_pct is not None
                else steady.max_drawdown_limit_pct
            ),
            allowed_strategies=allowed_strategies,
            is_circuit_breaker_enabled=True,
            circuit_breaker_action=circuit_breaker_action,
            require_stop_loss=require_stop_loss,
        )

    @classmethod
    def from_earn_scheme(
        cls,
        scheme: EarnSchemeCode,
        *,
        allowed_strategies: tuple[str, ...] = (),
        risk_acknowledged: bool = False,
        circuit_breaker_action: CircuitBreakerAction = CircuitBreakerAction.STOP_NEW_ORDERS,
        require_stop_loss: bool | None = None,
    ) -> "RiskPolicy":
        """根据 8 大赚U方案构造并校验不可绕过的硬风控规格。"""
        spec = EARN_SCHEME_PRESETS[scheme]
        return cls(
            mode=spec.base_trading_mode,
            max_leverage=spec.max_leverage,
            risk_per_trade_pct=spec.risk_per_trade_pct,
            daily_loss_limit_pct=spec.daily_loss_limit_pct,
            max_drawdown_limit_pct=spec.max_drawdown_limit_pct,
            allowed_strategies=allowed_strategies,
            is_circuit_breaker_enabled=True,
            extreme_mode_enabled=(not spec.requires_risk_disclosure) or risk_acknowledged,
            extreme_risk_acknowledged=risk_acknowledged,
            max_extreme_equity_usdt=spec.max_equity_usdt or Decimal("200"),
            circuit_breaker_action=circuit_breaker_action,
            require_stop_loss=require_stop_loss,
            earn_scheme=scheme,
        )


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """策略或 AI 辅助层生成的标准化下单意图（必须经 Lynx Shield 审核）。"""

    intent_id: str
    tenant_id: str
    user_id: str
    bot_id: str
    credential_id: str
    exchange: ExchangeId
    environment: AccountEnvironment
    market_type: MarketType
    symbol: str
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None
    reference_price: Decimal
    leverage: Decimal = ONE
    stop_loss_price: Decimal | None = None
    reduce_only: bool = False
    position_side: str | None = None
    strategy_code: str = ""
    ai_assisted: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RestingOrderRef:
    """当前挂单摘要，用于跨账户/跨机器人反自成交（对敲）检测。"""

    order_id: str
    credential_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    price: Decimal | None
    user_id: str | None = None
    exchange: ExchangeId | None = None
    bot_id: str | None = None


@dataclass(frozen=True, slots=True)
class AccountRiskSnapshot:
    """账户或机器人的实时资金与回撤风控快照。"""

    current_equity_usdt: Decimal
    peak_equity_usdt: Decimal
    daily_start_equity_usdt: Decimal
    daily_pnl_usdt: Decimal

    @property
    def daily_loss_pct(self) -> Decimal:
        """当日亏损占日初权益百分比（盈利时返回 0）。"""
        if self.daily_start_equity_usdt <= ZERO or self.daily_pnl_usdt >= ZERO:
            return ZERO
        return (abs(self.daily_pnl_usdt) / self.daily_start_equity_usdt) * HUNDRED

    @property
    def total_drawdown_pct(self) -> Decimal:
        """总权益相对历史峰值的回撤百分比。"""
        if self.peak_equity_usdt <= ZERO or self.current_equity_usdt >= self.peak_equity_usdt:
            return ZERO
        return (
            (self.peak_equity_usdt - self.current_equity_usdt) / self.peak_equity_usdt
        ) * HUNDRED


@dataclass(frozen=True, slots=True)
class MarketSpecContext:
    """交易所交易对精度、实时盘口与 ATR 市场上下文（用于订单级与仓位级规则）。"""

    last_price: Decimal | None = None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    tick_size: Decimal | None = None
    step_size: Decimal | None = None
    min_amount: Decimal = ZERO
    min_notional: Decimal = ZERO
    atr: Decimal | None = None
    maint_margin_rate: Decimal = Decimal("0.005")
    estimated_liquidation_price: Decimal | None = None
    expected_slippage_pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class BotRiskState:
    """机器人级实时风控状态（仓位数、加仓层数、连亏次数、单日成交次数、净盈亏与保本保护）。"""

    open_positions_count: int = 0
    open_position_symbols: dict[str, Decimal] = field(default_factory=dict)
    add_layers_by_symbol: dict[str, int] = field(default_factory=dict)
    consecutive_losses: int = 0
    daily_trades_count: int = 0
    open_position_net_pnl_by_symbol: dict[str, Decimal] = field(default_factory=dict)
    breakeven_protected_symbols: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class AccountExposureState:
    """账户级跨机器人合并敞口上下文。"""

    total_exposure_usdt: Decimal = ZERO
    symbol_exposures_by_bot: dict[str, Decimal] = field(default_factory=dict)
    fallback_symbol_exposure_usdt: Decimal = ZERO

    @property
    def merged_symbol_exposure_usdt(self) -> Decimal:
        """同一账户下多个机器人在同一币种上的合并净敞口/名义敞口。"""
        if self.symbol_exposures_by_bot:
            return sum((abs(v) for v in self.symbol_exposures_by_bot.values()), ZERO)
        return abs(self.fallback_symbol_exposure_usdt)


@dataclass(frozen=True, slots=True)
class PlatformRiskState:
    """平台级全局风控开关与极端行情状态（后台实时可操作）。"""

    global_emergency_stop: bool = False
    paused_exchanges: frozenset[str] = field(default_factory=frozenset)
    forbidden_symbols: frozenset[str] = field(default_factory=frozenset)
    btc_5m_change_pct: Decimal = ZERO
    extreme_market_threshold_pct: Decimal = Decimal("5")
    emergency_stop_reason: str = "平台全局紧急停止已触发"


@dataclass(frozen=True, slots=True)
class RiskRuleConfig:
    """六层风控规则链的精细参数配置。"""

    # 订单级
    max_price_deviation_pct: Decimal = Decimal("5")
    max_single_notional_usdt: Decimal | None = None
    max_slippage_pct: Decimal = Decimal("1")
    allow_quantity_reduction: bool = True

    # 仓位级
    require_stop_loss: bool = True
    atr_stop_multiplier: Decimal = Decimal("2")
    min_liquidation_distance_pct: Decimal = Decimal("4")

    # 机器人级
    max_open_positions: int | None = None
    max_add_layers: int | None = None
    max_consecutive_losses: int | None = None
    max_daily_trades: int | None = None

    # 账户级
    allow_risk_reduction: bool = False
    max_total_exposure_usdt: Decimal | None = None
    max_symbol_exposure_usdt: Decimal | None = None

    # 合规级
    stp_mode: str = "cancel_maker"
    check_cross_account_self_trade: bool = True


@dataclass(frozen=True, slots=True)
class VaultRiskSnapshot:
    """资金仓与 8 大赚U方案风控快照（可选注入 RiskEvaluationContext，向后兼容）。"""

    vault_id: str
    scheme_code: EarnSchemeCode
    status: VaultStatus = VaultStatus.ACTIVE
    initial_principal_usdt: Decimal = ZERO
    current_equity_usdt: Decimal = ZERO
    peak_equity_usdt: Decimal = ZERO
    daily_start_equity_usdt: Decimal = ZERO
    daily_pnl_usdt: Decimal = ZERO
    available_budget_usdt: Decimal = ZERO
    lockbox_locked_usdt: Decimal = ZERO
    safety_cushion_ratio: Decimal = ONE
    cooldown_until: datetime | None = None
    risk_acknowledged: bool = False
    current_net_exposure_pct: Decimal = ZERO
    current_symbol_weight_pct: Decimal = ZERO
    option_delta: Decimal | None = None
    existing_symbol_unrealized_pnl_usdt: Decimal = ZERO
    liquidation_distance_pct: Decimal | None = None
    is_whitelist_symbol: bool = True

    @property
    def drawdown_pct(self) -> Decimal:
        """资金仓相对历史峰值的回撤百分比。"""
        if self.peak_equity_usdt <= ZERO or self.current_equity_usdt >= self.peak_equity_usdt:
            return ZERO
        return (
            (self.peak_equity_usdt - self.current_equity_usdt) / self.peak_equity_usdt
        ) * HUNDRED

    @property
    def daily_loss_pct(self) -> Decimal:
        """资金仓当日亏损百分比。"""
        if self.daily_start_equity_usdt <= ZERO or self.daily_pnl_usdt >= ZERO:
            return ZERO
        return (abs(self.daily_pnl_usdt) / self.daily_start_equity_usdt) * HUNDRED


@dataclass(frozen=True, slots=True)
class RiskEvaluationContext:
    """传给 LynxShield.evaluate 的完整六层上下文（不传时向后兼容基础模式）。"""

    market: MarketSpecContext = field(default_factory=MarketSpecContext)
    bot: BotRiskState = field(default_factory=BotRiskState)
    exposure: AccountExposureState = field(default_factory=AccountExposureState)
    platform: PlatformRiskState = field(default_factory=PlatformRiskState)
    config: RiskRuleConfig = field(default_factory=RiskRuleConfig)
    cross_account_orders: tuple[RestingOrderRef, ...] = ()
    vault: VaultRiskSnapshot | None = None


@dataclass(frozen=True, slots=True)
class RuleVerdict:
    """责任链单条规则裁决结论：ALLOW / REDUCE(新数量/止损) / REJECT(原因)。"""

    action: RiskRuleAction
    rule_code: str
    severity: RiskEventSeverity = RiskEventSeverity.INFO
    reason: str = "规则通过"
    new_quantity: Decimal | None = None
    new_price: Decimal | None = None
    new_stop_loss_price: Decimal | None = None
    circuit_break: bool = False
    auto_pause_bot: bool = False
    stp_params: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RuleTraceEntry:
    """责任链单条规则执行轨迹记录。"""

    rule_name: str
    action: RiskRuleAction
    rule_code: str
    reason: str
    before_quantity: Decimal
    after_quantity: Decimal


@dataclass(slots=True)
class RiskChainState:
    """责任链上下文可变工作状态（携带当前修正后的下单意图）。"""

    original_intent: OrderIntent
    working_intent: OrderIntent
    policy: RiskPolicy
    account: AccountRiskSnapshot
    resting_orders: tuple[RestingOrderRef, ...]
    context: RiskEvaluationContext | None
    enforce_stop_loss: bool
    traces: list[RuleTraceEntry] = field(default_factory=list)
    stp_params: dict[str, str] = field(default_factory=dict)
    auto_pause_bot: bool = False

    def apply_verdict(self, rule_name: str, verdict: RuleVerdict) -> None:
        """应用规则裁决结果（若 REDUCE 则更新数量/价格/止损），并记录执行轨迹。"""
        before_qty = self.working_intent.quantity
        if verdict.stp_params:
            self.stp_params.update(verdict.stp_params)
        if verdict.auto_pause_bot:
            self.auto_pause_bot = True

        if verdict.action == RiskRuleAction.REDUCE:
            new_qty = (
                verdict.new_quantity
                if verdict.new_quantity is not None
                else self.working_intent.quantity
            )
            new_price = (
                verdict.new_price if verdict.new_price is not None else self.working_intent.price
            )
            new_sl = (
                verdict.new_stop_loss_price
                if verdict.new_stop_loss_price is not None
                else self.working_intent.stop_loss_price
            )
            self.working_intent = replace(
                self.working_intent,
                quantity=new_qty,
                price=new_price,
                stop_loss_price=new_sl,
            )

        self.traces.append(
            RuleTraceEntry(
                rule_name=rule_name,
                action=verdict.action,
                rule_code=verdict.rule_code,
                reason=verdict.reason,
                before_quantity=before_qty,
                after_quantity=self.working_intent.quantity,
            )
        )


@dataclass(frozen=True, slots=True)
class RiskApprovalToken:
    """Lynx Shield 签发的加密防伪下单放行令牌（绑定最终修改后数量）。"""

    token_id: str
    intent_id: str
    bot_id: str
    symbol: str
    side: OrderSide
    quantity: Decimal
    price: Decimal | None
    issued_at_ms: int
    expires_at_ms: int
    signature: str


@dataclass(frozen=True, slots=True)
class RiskEvaluationResult:
    """风控评估完整输出（含修正后意图、Rule 轨迹、熔断动作与防自成交参数）。"""

    decision: RiskDecision
    rule_code: str
    severity: RiskEventSeverity
    reason: str
    token: RiskApprovalToken | None = None
    metrics: dict[str, str] = field(default_factory=dict)
    adjusted_intent: OrderIntent | None = None
    was_reduced: bool = False
    applied_rules: tuple[RuleTraceEntry, ...] = ()
    stp_params: dict[str, str] = field(default_factory=dict)
    auto_pause_bot: bool = False
    circuit_break_action: CircuitBreakerAction | None = None

    @property
    def approved(self) -> bool:
        return self.decision == RiskDecision.APPROVED and self.token is not None
