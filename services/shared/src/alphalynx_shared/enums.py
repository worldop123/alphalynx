"""AlphaLynx · 灵犀 全局枚举与交易模式预设参数。"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class ExchangeId(StrEnum):
    """已规划接入的交易所标识（第一批：OKX、Binance）。"""

    OKX = "okx"
    BINANCE = "binance"
    BYBIT = "bybit"
    BITGET = "bitget"
    GATE = "gate"
    HTX = "htx"
    KUCOIN = "kucoin"
    DERIBIT = "deribit"
    HYPERLIQUID = "hyperliquid"


class MarketType(StrEnum):
    """支持的交易品种类型。"""

    SPOT = "spot"  # 现货
    LINEAR_PERP = "linear_perp"  # U 本位永续
    INVERSE_PERP = "inverse_perp"  # 币本位合约
    DELIVERY = "delivery"  # 交割合约
    OPTION = "option"  # 期权


class AccountEnvironment(StrEnum):
    """账户运行环境分类。"""

    LIVE = "live"  # 交易所实盘
    DEMO = "demo"  # 交易所官方模拟盘（如 OKX 模拟盘、Bitget 模拟盘）
    TESTNET = "testnet"  # 交易所测试网（如 Binance Testnet、Deribit Testnet）
    SHADOW = "shadow"  # 本地影子盘（实盘行情 + 本地撮合）


class TradingMode(StrEnum):
    """平台 7 种交易模式。"""

    CONSERVATIVE = "conservative"  # 保守
    STEADY = "steady"  # 稳健（默认）
    BALANCED = "balanced"  # 均衡
    AGGRESSIVE = "aggressive"  # 激进
    EXTREME = "extreme"  # 极限（默认关闭，权益<=200U且需签署风险告知）
    AI_MANAGED = "ai_managed"  # AI 托管
    CUSTOM = "custom"  # 自定义


class BotStatus(StrEnum):
    """交易机器人状态机。"""

    DRAFT = "draft"
    CREATED = "created"
    BACKTESTING = "backtesting"
    PAPER = "paper"
    RUNNING = "running"
    PAUSED = "paused"
    CIRCUIT_BROKEN = "circuit_broken"  # 被风控熔断停止
    STOPPED = "stopped"
    ERROR = "error"


class OrderSide(StrEnum):
    """订单买卖方向。"""

    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    """订单类型。"""

    MARKET = "market"
    LIMIT = "limit"
    POST_ONLY = "post_only"
    STOP_MARKET = "stop_market"
    TAKE_PROFIT_MARKET = "take_profit_market"
    CONDITIONAL = "conditional"


class OrderStatus(StrEnum):
    """订单生命周期状态。"""

    PENDING_RISK = "pending_risk"
    REJECTED_BY_RISK = "rejected_by_risk"
    SUBMITTED = "submitted"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED_BY_EXCHANGE = "rejected_by_exchange"


class RiskDecision(StrEnum):
    """Lynx Shield 风控审核结论。"""

    APPROVED = "approved"
    REJECTED = "rejected"
    CIRCUIT_BREAK = "circuit_break"


class CircuitBreakerAction(StrEnum):
    """熔断触发后的默认执行动作：仅停止开新仓 / 平掉全部仓位。"""

    STOP_NEW_ORDERS = "stop_new_orders"
    CLOSE_ALL = "close_all"


class RiskRuleAction(StrEnum):
    """风控责任链单条规则裁决动作：放行 / 缩量修改 / 拒绝。"""

    ALLOW = "allow"
    REDUCE = "reduce"
    REJECT = "reject"


class RiskEventSeverity(StrEnum):
    """风控事件严重级别。"""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class BacktestStatus(StrEnum):
    """Lynx Lab 回测任务状态。"""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


class RadarOpportunityType(StrEnum):
    """Lynx Radar 机会雷达分类。"""

    TREND_BREAKOUT = "trend_breakout"
    RANGE_GRID = "range_grid"
    FUNDING_ARB = "funding_arb"
    CROSS_EXCHANGE_SPREAD = "cross_exchange_spread"
    OVERSOLD_BOUNCE = "oversold_bounce"
    NEW_LISTING = "new_listing"
    ANOMALY_ALERT = "anomaly_alert"
    # 兼容历史枚举值
    BREAKOUT = "breakout"
    FUNDING_ARBITRAGE = "funding_arbitrage"
    LIQUIDATION_CASCADE = "liquidation_cascade"
    MEAN_REVERSION = "mean_reversion"
    MOMENTUM = "momentum"


class PlanTier(StrEnum):
    """SaaS 订阅套餐等级（控制雷达、机器人、AI 与回测权益）。"""

    FREE = "free"
    PRO = "pro"
    ELITE = "elite"
    TEAM = "team"


class PaymentOrderStatus(StrEnum):
    """支付订单状态机。"""

    PENDING = "pending"
    CONFIRMING = "confirming"
    PAID = "paid"
    EXPIRED = "expired"
    FAILED = "failed"
    REFUNDED = "refunded"


class PaymentChannel(StrEnum):
    """支持的支付通道。"""

    NOWPAYMENTS_USDT_TRC20 = "nowpayments_usdt_trc20"
    NOWPAYMENTS_USDT_ERC20 = "nowpayments_usdt_erc20"
    NOWPAYMENTS_USDT_BEP20 = "nowpayments_usdt_bep20"
    STRIPE = "stripe"


class SubscriptionStatus(StrEnum):
    """用户套餐订阅状态。"""

    ACTIVE = "active"
    GRACE_PERIOD = "grace_period"
    EXPIRED = "expired"
    CANCELED = "canceled"


class CommissionStatus(StrEnum):
    """返佣佣金状态。"""

    FROZEN = "frozen"
    AVAILABLE = "available"
    WITHDRAWN = "withdrawn"
    REJECTED = "rejected"


class WithdrawalStatus(StrEnum):
    """代理商/邀请佣金提现审核状态。"""

    PENDING = "pending"
    APPROVED = "approved"
    PAID = "paid"
    REJECTED = "rejected"


class NotificationChannel(StrEnum):
    """多渠道通知送达方式。"""

    IN_APP = "in_app"
    EMAIL = "email"
    TELEGRAM = "telegram"
    WECOM = "wecom"
    FEISHU = "feishu"
    DINGTALK = "dingtalk"
    CUSTOM_WEBHOOK = "custom_webhook"


class NotificationEventType(StrEnum):
    """系统事件通知分类。"""

    ORDER_FILLED = "order_filled"
    TP_SL_TRIGGERED = "tp_sl_triggered"
    RISK_CIRCUIT_BREAK = "risk_circuit_break"
    BOT_ERROR = "bot_error"
    API_KEY_INVALID = "api_key_invalid"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    SUBSCRIPTION_EXPIRING = "subscription_expiring"
    DAILY_REPORT = "daily_report"


class AiAction(StrEnum):
    """AI 多专家决策统一输出动作。"""

    OPEN_LONG = "open_long"
    OPEN_SHORT = "open_short"
    CLOSE = "close"
    HOLD = "hold"
    ADJUST = "adjust"


class MarketRegime(StrEnum):
    """AI 市场状态识别器标准输出。"""

    TREND_UP = "trend_up"
    TREND_DOWN = "trend_down"
    RANGE = "range"
    HIGH_VOL = "high_vol"
    LOW_VOL = "low_vol"


class RoleCode(StrEnum):
    """平台 RBAC 角色定义。"""

    SUPER_ADMIN = "super_admin"  # 超级管理员
    OPERATOR = "operator"  # 运营管理员
    SUPPORT = "support"  # 客服支持
    AGENT = "agent"  # 代理商
    USER = "user"  # 普通交易用户


class InvitationStatus(StrEnum):
    """邀请记录状态。"""

    PENDING = "pending"
    ACCEPTED = "accepted"
    EXPIRED = "expired"
    REVOKED = "revoked"


class LoginMethod(StrEnum):
    """登录认证方式。"""

    PASSWORD = "password"  # noqa: S105
    GOOGLE_OAUTH = "google_oauth"
    REFRESH_TOKEN = "refresh_token"  # noqa: S105


DEFAULT_ROLE_PERMISSIONS: dict[RoleCode, tuple[str, ...]] = {
    RoleCode.SUPER_ADMIN: ("*",),
    RoleCode.OPERATOR: (
        "admin:users:read",
        "admin:users:write",
        "admin:audit:read",
        "admin:login_logs:read",
        "admin:invitations:read",
        "admin:risk:read",
        "admin:risk:write",
    ),
    RoleCode.SUPPORT: (
        "admin:users:read",
        "admin:login_logs:read",
        "admin:audit:read",
    ),
    RoleCode.AGENT: (
        "self:profile:read",
        "self:profile:write",
        "self:credentials:manage",
        "self:devices:manage",
        "self:invitations:manage",
        "agent:downline:read",
    ),
    RoleCode.USER: (
        "self:profile:read",
        "self:profile:write",
        "self:credentials:manage",
        "self:devices:manage",
        "self:invitations:manage",
    ),
}


@dataclass(frozen=True, slots=True)
class TradingModeSpec:
    """交易模式硬性风控规格定义。"""

    mode: TradingMode
    label_zh: str
    max_leverage: Decimal
    risk_per_trade_pct: Decimal
    daily_loss_limit_pct: Decimal
    max_drawdown_limit_pct: Decimal
    enabled_by_default: bool
    max_equity_usdt: Decimal | None
    requires_risk_disclosure: bool
    circuit_breakers_mandatory: bool = True  # 日亏损与总回撤熔断在任何模式下不可关闭


# 严格对应 PROJECT_SPEC.md 第 6 节参数表
TRADING_MODE_PRESETS: dict[TradingMode, TradingModeSpec] = {
    TradingMode.CONSERVATIVE: TradingModeSpec(
        mode=TradingMode.CONSERVATIVE,
        label_zh="保守",
        max_leverage=Decimal("1"),
        risk_per_trade_pct=Decimal("1"),
        daily_loss_limit_pct=Decimal("2"),
        max_drawdown_limit_pct=Decimal("8"),
        enabled_by_default=True,
        max_equity_usdt=None,
        requires_risk_disclosure=False,
    ),
    TradingMode.STEADY: TradingModeSpec(
        mode=TradingMode.STEADY,
        label_zh="稳健",
        max_leverage=Decimal("3"),
        risk_per_trade_pct=Decimal("1.5"),
        daily_loss_limit_pct=Decimal("3"),
        max_drawdown_limit_pct=Decimal("12"),
        enabled_by_default=True,
        max_equity_usdt=None,
        requires_risk_disclosure=False,
    ),
    TradingMode.BALANCED: TradingModeSpec(
        mode=TradingMode.BALANCED,
        label_zh="均衡",
        max_leverage=Decimal("5"),
        risk_per_trade_pct=Decimal("2"),
        daily_loss_limit_pct=Decimal("5"),
        max_drawdown_limit_pct=Decimal("18"),
        enabled_by_default=True,
        max_equity_usdt=None,
        requires_risk_disclosure=False,
    ),
    TradingMode.AGGRESSIVE: TradingModeSpec(
        mode=TradingMode.AGGRESSIVE,
        label_zh="激进",
        max_leverage=Decimal("10"),
        risk_per_trade_pct=Decimal("3"),
        daily_loss_limit_pct=Decimal("8"),
        max_drawdown_limit_pct=Decimal("25"),
        enabled_by_default=True,
        max_equity_usdt=None,
        requires_risk_disclosure=False,
    ),
    TradingMode.EXTREME: TradingModeSpec(
        mode=TradingMode.EXTREME,
        label_zh="极限",
        max_leverage=Decimal("20"),
        risk_per_trade_pct=Decimal("5"),
        daily_loss_limit_pct=Decimal("15"),
        max_drawdown_limit_pct=Decimal("40"),
        enabled_by_default=False,
        max_equity_usdt=Decimal("200"),
        requires_risk_disclosure=True,
    ),
}


class EarnSchemeCode(StrEnum):
    """8 大全谱系赚U方案编码（覆盖 L0 超保守到 L4 物理封顶火箭仓与 S1/S2 组合）。"""

    L0_FIXED_YIELD = "l0_fixed_yield"
    L05_STABLE_CARRY = "l05_stable_carry"
    L1_EARN_GRID = "l1_earn_grid"
    L2_ALL_WEATHER = "l2_all_weather"
    L3_HUNTER_SWING = "l3_hunter_swing"
    L4_ROCKET_OPTION_LOTTO = "l4_rocket_option_lotto"
    L4_ROCKET_PROFIT_SNOWBALL = "l4_rocket_profit_snowball"
    L4_ROCKET_RADAR_SNIPER = "l4_rocket_radar_sniper"
    S1_BARBELL_DUAL = "s1_barbell_dual"
    S2_AUTOPILOT = "s2_autopilot"


def is_l4_rocket_scheme(code: EarnSchemeCode | str) -> bool:
    """判断方案是否属于 L4 火箭挑战仓（物理隔离与冷静期强制约束）。"""
    val = code.value if isinstance(code, EarnSchemeCode) else str(code)
    return val.startswith("l4_rocket_")


class VaultIsolationMode(StrEnum):
    """资金仓隔离模式：交易所子账户划转 / 平台严格额度隔离。"""

    EXCHANGE_SUBACCOUNT = "exchange_subaccount"
    PLATFORM_QUOTA = "platform_quota"


class VaultStatus(StrEnum):
    """资金仓运行状态。"""

    ACTIVE = "active"
    PAUSED = "paused"
    COOLING_DOWN = "cooling_down"
    CLOSED = "closed"


class VaultLedgerType(StrEnum):
    """资金仓流水类型。"""

    DEPOSIT = "deposit"
    ALLOCATE = "allocate"
    PROFIT_SWEEP = "profit_sweep"
    LOCKBOX_LOCK = "lockbox_lock"
    BARBELL_REBALANCE = "barbell_rebalance"
    TOPUP = "topup"
    COOLDOWN_TRIGGERED = "cooldown_triggered"
    TRANSFER_TO_VAULT = "transfer_to_vault"


@dataclass(frozen=True, slots=True)
class EarnSchemeSpec:
    """赚U方案硬性风控与资金保护规格。"""

    scheme_code: EarnSchemeCode
    tier_label: str
    label_zh: str
    base_trading_mode: TradingMode
    max_leverage: Decimal
    risk_per_trade_pct: Decimal
    daily_loss_limit_pct: Decimal
    max_drawdown_limit_pct: Decimal
    enabled_by_default: bool
    requires_risk_disclosure: bool
    spot_only: bool = False
    whitelist_only: bool = False
    zero_directional_net_exposure: bool = False
    forbid_loss_averaging: bool = False
    option_buyer_only: bool = False
    max_option_delta: Decimal | None = None
    max_net_exposure_deviation_pct: Decimal | None = None
    min_liquidation_distance_pct: Decimal | None = None
    max_symbol_weight_pct: Decimal | None = None
    min_equity_usdt: Decimal = Decimal("20")
    max_equity_usdt: Decimal | None = None
    default_sweep_multiplier: Decimal = Decimal("2.0")
    default_lockbox_pct: Decimal = Decimal("25")
    default_cooldown_days: int = 7
    min_cooldown_days: int = 3
    monthly_topup_limit: int = 1
    monthly_topup_max_pct: Decimal = Decimal("10")
    risk_sources_zh: str = ""
    drawdown_boundary_zh: str = ""


EARN_SCHEME_PRESETS: dict[EarnSchemeCode, EarnSchemeSpec] = {
    EarnSchemeCode.L0_FIXED_YIELD: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L0_FIXED_YIELD,
        tier_label="L0",
        label_zh="L0 零杠杆固收宝",
        base_trading_mode=TradingMode.CONSERVATIVE,
        max_leverage=Decimal("1"),
        risk_per_trade_pct=Decimal("0.5"),
        daily_loss_limit_pct=Decimal("0.5"),
        max_drawdown_limit_pct=Decimal("2"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        zero_directional_net_exposure=True,
        max_option_delta=Decimal("0.15"),
        max_net_exposure_deviation_pct=Decimal("0"),
        min_equity_usdt=Decimal("50"),
        risk_sources_zh="交易所平台信用/理财利率下行、交割基差短暂扩大或提前展期滑点风险",
        drawdown_boundary_zh="1x 无杠杆，禁止净方向性敞口，单日熔断 0.5%，总回撤熔断 2%",
    ),
    EarnSchemeCode.L05_STABLE_CARRY: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L05_STABLE_CARRY,
        tier_label="L0.5",
        label_zh="L0.5 稳定现金流",
        base_trading_mode=TradingMode.CONSERVATIVE,
        max_leverage=Decimal("3"),
        risk_per_trade_pct=Decimal("1"),
        daily_loss_limit_pct=Decimal("1.5"),
        max_drawdown_limit_pct=Decimal("4"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        max_net_exposure_deviation_pct=Decimal("2"),
        min_liquidation_distance_pct=Decimal("30"),
        min_equity_usdt=Decimal("100"),
        risk_sources_zh="资金费率转负、跨所基差剧烈波动及单腿滑点摩擦成本风险",
        drawdown_boundary_zh="净敞口偏差 ≤2%，强平预警距离 ≥30%，日熔断 1.5%，总回撤 4%",
    ),
    EarnSchemeCode.L1_EARN_GRID: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L1_EARN_GRID,
        tier_label="L1",
        label_zh="L1 生息网格定投",
        base_trading_mode=TradingMode.CONSERVATIVE,
        max_leverage=Decimal("1"),
        risk_per_trade_pct=Decimal("1"),
        daily_loss_limit_pct=Decimal("2"),
        max_drawdown_limit_pct=Decimal("8"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        spot_only=True,
        whitelist_only=True,
        min_equity_usdt=Decimal("50"),
        risk_sources_zh="单边持续下跌导致现货持仓浮亏、理财赎回延迟导致成交错失风险",
        drawdown_boundary_zh="仅限现货 1x 与主流高流动性白名单币池，日熔断 2%，总回撤 8%",
    ),
    EarnSchemeCode.L2_ALL_WEATHER: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L2_ALL_WEATHER,
        tier_label="L2",
        label_zh="L2 全天候平衡（推荐默认）",
        base_trading_mode=TradingMode.STEADY,
        max_leverage=Decimal("3"),
        risk_per_trade_pct=Decimal("1.5"),
        daily_loss_limit_pct=Decimal("3"),
        max_drawdown_limit_pct=Decimal("15"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        max_symbol_weight_pct=Decimal("30"),
        min_liquidation_distance_pct=Decimal("15"),
        min_equity_usdt=Decimal("200"),
        risk_sources_zh="多资产趋势共振假突破、波动率突变及期权车轮被行权持币回撤风险",
        drawdown_boundary_zh="最大杠杆 ≤3x，单币集中度受限，日熔断 3%，总回撤熔断 15%",
    ),
    EarnSchemeCode.L3_HUNTER_SWING: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L3_HUNTER_SWING,
        tier_label="L3",
        label_zh="L3 猎手波段",
        base_trading_mode=TradingMode.AGGRESSIVE,
        max_leverage=Decimal("10"),
        risk_per_trade_pct=Decimal("3"),
        daily_loss_limit_pct=Decimal("8"),
        max_drawdown_limit_pct=Decimal("25"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        max_symbol_weight_pct=Decimal("20"),
        min_liquidation_distance_pct=Decimal("8"),
        min_equity_usdt=Decimal("100"),
        risk_sources_zh="高杠杆波段连续止损、强弱动量风格切换及铁鹰翼端突破亏损风险",
        drawdown_boundary_zh="最大杠杆 ≤10x，单币上限 20%，日熔断 8%，总回撤熔断 25%",
    ),
    EarnSchemeCode.L4_ROCKET_OPTION_LOTTO: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L4_ROCKET_OPTION_LOTTO,
        tier_label="L4",
        label_zh="L4 火箭挑战仓 · 期权彩票型",
        base_trading_mode=TradingMode.EXTREME,
        max_leverage=Decimal("1"),
        risk_per_trade_pct=Decimal("10"),
        daily_loss_limit_pct=Decimal("25"),
        max_drawdown_limit_pct=Decimal("40"),
        enabled_by_default=False,
        requires_risk_disclosure=True,
        option_buyer_only=True,
        min_equity_usdt=Decimal("20"),
        max_equity_usdt=Decimal("200"),
        default_sweep_multiplier=Decimal("2.0"),
        default_lockbox_pct=Decimal("30"),
        risk_sources_zh="时间价值衰减耗尽权利金风险；波动率不及预期导致到期权利金全部损失",
        drawdown_boundary_zh="物理隔离 ≤200U，只做期权买方绝不爆仓，最大亏损严格等于已付权利金",
    ),
    EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L4_ROCKET_PROFIT_SNOWBALL,
        tier_label="L4",
        label_zh="L4 火箭挑战仓 · 浮盈滚仓型",
        base_trading_mode=TradingMode.EXTREME,
        max_leverage=Decimal("15"),
        risk_per_trade_pct=Decimal("5"),
        daily_loss_limit_pct=Decimal("15"),
        max_drawdown_limit_pct=Decimal("40"),
        enabled_by_default=False,
        requires_risk_disclosure=True,
        forbid_loss_averaging=True,
        min_equity_usdt=Decimal("20"),
        max_equity_usdt=Decimal("200"),
        default_sweep_multiplier=Decimal("2.0"),
        default_lockbox_pct=Decimal("30"),
        risk_sources_zh="连续试错触发固定止损消耗本金、剧烈反转打穿保护止损导致利润回吐",
        drawdown_boundary_zh="物理隔离 ≤200U，严禁亏损加仓，翻倍自动抽离，触限强制 7 天冷静期",
    ),
    EarnSchemeCode.L4_ROCKET_RADAR_SNIPER: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.L4_ROCKET_RADAR_SNIPER,
        tier_label="L4",
        label_zh="L4 火箭挑战仓 · 雷达猎杀型",
        base_trading_mode=TradingMode.EXTREME,
        max_leverage=Decimal("20"),
        risk_per_trade_pct=Decimal("5"),
        daily_loss_limit_pct=Decimal("15"),
        max_drawdown_limit_pct=Decimal("40"),
        enabled_by_default=False,
        requires_risk_disclosure=True,
        forbid_loss_averaging=True,
        min_equity_usdt=Decimal("20"),
        max_equity_usdt=Decimal("200"),
        default_sweep_multiplier=Decimal("2.0"),
        default_lockbox_pct=Decimal("30"),
        risk_sources_zh="新币首日高滑点/插针流动性风险、强平簇二次延续止损风险",
        drawdown_boundary_zh="物理隔离 ≤200U，单仓独立结算不连累主金库，触限 7 天冷静期+月补仓上限",
    ),
    EarnSchemeCode.S1_BARBELL_DUAL: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.S1_BARBELL_DUAL,
        tier_label="S1",
        label_zh="S1 杠铃自动双引擎",
        base_trading_mode=TradingMode.STEADY,
        max_leverage=Decimal("3"),
        risk_per_trade_pct=Decimal("1.5"),
        daily_loss_limit_pct=Decimal("3"),
        max_drawdown_limit_pct=Decimal("12"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        min_equity_usdt=Decimal("200"),
        default_lockbox_pct=Decimal("30"),
        risk_sources_zh="金库低波策略回撤叠加火箭子仓全额止损、再平衡滑点成本风险",
        drawdown_boundary_zh="默认 90% 金库 + 10% 火箭物理隔离（5%–25%可调），利润自动回流金库",
    ),
    EarnSchemeCode.S2_AUTOPILOT: EarnSchemeSpec(
        scheme_code=EarnSchemeCode.S2_AUTOPILOT,
        tier_label="S2",
        label_zh="S2 Lynx Autopilot AI 全托管",
        base_trading_mode=TradingMode.AI_MANAGED,
        max_leverage=Decimal("5"),
        risk_per_trade_pct=Decimal("2"),
        daily_loss_limit_pct=Decimal("3"),
        max_drawdown_limit_pct=Decimal("12"),
        enabled_by_default=True,
        requires_risk_disclosure=False,
        min_equity_usdt=Decimal("200"),
        default_lockbox_pct=Decimal("25"),
        risk_sources_zh="AI 市场状态识别滞后或切换调仓期连续止损风险",
        drawdown_boundary_zh="仅在用户设定总回撤上限（如 5%/12%/20%）内调配，不可关闭日/总熔断",
    ),
}
