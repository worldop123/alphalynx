"""Lynx Radar 全量领域模型（全量 Decimal 因子、配置、动态币池与事件）。"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import ExchangeId, MarketType, RadarOpportunityType, TradingMode
from alphalynx_shared.types import ONE, ZERO


@dataclass(frozen=True, slots=True)
class RadarQualityFilterConfig:
    """后台可配的雷达质量过滤规则（未通过币种同步至风控禁止列表）。"""

    min_volume_24h_usdt: Decimal = Decimal("500000")
    max_spread_pct: Decimal = Decimal("0.5")
    min_depth_2pct_usdt: Decimal = Decimal("20000")
    min_listing_days: int = 3
    max_spike_5m_pct: Decimal = Decimal("25")
    delisting_symbols: frozenset[str] = field(default_factory=frozenset)
    watchlist_symbols: frozenset[str] = field(default_factory=frozenset)
    platform_blacklist: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class RadarScoringWeights:
    """后台可调的雷达多因子评分权重与状态跃迁阈值配置。"""

    momentum_weight: Decimal = Decimal("0.22")
    volume_surge_weight: Decimal = Decimal("0.15")
    breakout_weight: Decimal = Decimal("0.15")
    relative_btc_weight: Decimal = Decimal("0.10")
    volatility_weight: Decimal = Decimal("0.08")
    funding_arb_weight: Decimal = Decimal("0.10")
    orderbook_micro_weight: Decimal = Decimal("0.10")
    liquidation_anomaly_weight: Decimal = Decimal("0.05")
    spread_basis_weight: Decimal = Decimal("0.05")
    score_jump_threshold: Decimal = Decimal("12")
    disappear_below_score: Decimal = Decimal("30")


@dataclass(frozen=True, slots=True)
class StrategyRecommendation:
    """针对某雷达机会自动匹配的推荐策略、交易模式与默认参数。"""

    strategy_code: str
    recommended_mode: TradingMode
    default_params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HistoricalPerformanceStats:
    """历史上该类雷达信号在 1h / 4h / 24h 后的实际涨跌表现统计。"""

    opportunity_type: RadarOpportunityType
    sample_count: int = 0
    avg_return_1h_pct: Decimal = ZERO
    avg_return_4h_pct: Decimal = ZERO
    avg_return_24h_pct: Decimal = ZERO
    win_rate_24h_pct: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class L1TickerSnapshot:
    """L1 广扫（覆盖 100% 交易对）输入快照。"""

    exchange: ExchangeId
    market_type: MarketType
    symbol: str
    last_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    volume_24h_usdt: Decimal
    price_change_pct_24h: Decimal
    funding_rate: Decimal = ZERO
    liquidation_1h_usdt: Decimal = ZERO
    is_new_listing: bool = False
    event_ts_ms: int = 0
    # 扩展质量与行情字段（均保留默认兼容旧调用）
    canonical_symbol: str = ""
    depth_2pct_usdt: Decimal | None = None
    listing_days: int = 30
    spike_5m_pct: Decimal = ZERO
    mark_price: Decimal = ZERO
    spot_reference_price: Decimal = ZERO
    bar_volume: Decimal = ZERO
    bar_high: Decimal = ZERO
    bar_low: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class L2DepthSnapshot:
    """L2 深扫（仅针对高分候选与机器人持仓币种）深度、逐笔与持仓量快照。"""

    symbol: str
    bid_depth_top5_usdt: Decimal
    ask_depth_top5_usdt: Decimal
    aggressive_buy_ratio: Decimal  # [0, 1] 主动买盘占比
    oi_change_1h_pct: Decimal = ZERO
    trades_per_minute: Decimal = ZERO
    open_interest_usdt: Decimal = ZERO
    long_short_ratio: Decimal = ONE
    large_trade_net_flow_usdt: Decimal = ZERO
    depth_2pct_usdt: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class RadarFactorVector:
    """14 项实时增量滚动因子标准向量（纯 Decimal）。"""

    volume_surge_mult: Decimal = ONE
    n_day_high_breakout_pct: Decimal = ZERO
    n_day_low_breakout_pct: Decimal = ZERO
    momentum_rank_pct: Decimal = Decimal("50")
    rel_strength_btc_pct: Decimal = ZERO
    volatility_expansion_ratio: Decimal = ONE
    funding_rate: Decimal = ZERO
    funding_annualized_pct: Decimal = ZERO
    funding_arb_net_annualized_pct: Decimal = ZERO
    oi_change_pct: Decimal = ZERO
    long_short_ratio: Decimal = ONE
    liquidation_cluster_usdt: Decimal = ZERO
    orderbook_imbalance: Decimal = ZERO
    large_trade_net_flow_usdt: Decimal = ZERO
    cross_exchange_spread_pct: Decimal = ZERO
    spot_futures_basis_pct: Decimal = ZERO

    def as_dict(self) -> dict[str, Decimal]:
        return {
            "volume_surge_mult": self.volume_surge_mult,
            "n_day_high_breakout_pct": self.n_day_high_breakout_pct,
            "n_day_low_breakout_pct": self.n_day_low_breakout_pct,
            "momentum_rank_pct": self.momentum_rank_pct,
            "rel_strength_btc_pct": self.rel_strength_btc_pct,
            "volatility_expansion_ratio": self.volatility_expansion_ratio,
            "funding_rate": self.funding_rate,
            "funding_annualized_pct": self.funding_annualized_pct,
            "funding_arb_net_annualized_pct": self.funding_arb_net_annualized_pct,
            "oi_change_pct": self.oi_change_pct,
            "long_short_ratio": self.long_short_ratio,
            "liquidation_cluster_usdt": self.liquidation_cluster_usdt,
            "orderbook_imbalance": self.orderbook_imbalance,
            "large_trade_net_flow_usdt": self.large_trade_net_flow_usdt,
            "cross_exchange_spread_pct": self.cross_exchange_spread_pct,
            "spot_futures_basis_pct": self.spot_futures_basis_pct,
        }


@dataclass(frozen=True, slots=True)
class RadarOpportunityReport:
    """机会雷达输出卡片（0-100 评分 + 分类 + 策略推荐 + AI 解读 + 历史胜率）。"""

    opportunity_id: str
    exchange: ExchangeId
    market_type: MarketType
    symbol: str
    opportunity_type: RadarOpportunityType
    score: Decimal
    l1_score: Decimal
    l2_score: Decimal
    factors: dict[str, Decimal] = field(default_factory=dict)
    ai_summary: str = ""
    is_active_bot_symbol: bool = False
    detected_at_ms: int = 0
    last_price: Decimal = ZERO
    recommended_strategy: str = "trend_following"
    recommended_mode: TradingMode = TradingMode.STEADY
    recommended_params: dict[str, Any] = field(default_factory=dict)
    ai_recommended_strategy: str = ""
    ai_main_risk: str = ""
    auto_trade_allowed_by_default: bool = True
    historical_performance: HistoricalPerformanceStats | None = None


@dataclass(frozen=True, slots=True)
class RadarEvent:
    """雷达状态变更或异动事件（appeared / score_jump / disappeared / announcement_*）。"""

    event_id: str
    event_type: str
    exchange: ExchangeId
    market_type: MarketType
    symbol: str
    opportunity_type: RadarOpportunityType | None
    prev_score: Decimal | None
    new_score: Decimal | None
    payload: dict[str, Any] = field(default_factory=dict)
    occurred_at_ms: int = 0


@dataclass(frozen=True, slots=True)
class RadarAnnouncementEvent:
    """交易所公告监控解析结果（上新 / 下架 / 维护）。"""

    announcement_id: str
    exchange: ExchangeId
    category: Literal["new_listing", "delisting", "maintenance", "other"]
    title: str
    url: str
    symbols: tuple[str, ...]
    published_at_ms: int
    classified_by: Literal["keywords", "deepseek"] = "keywords"
    summary: str = ""


@dataclass(frozen=True, slots=True)
class RotationDecision:
    """动态币池自动选币轮动决策结果。"""

    keep: tuple[str, ...]
    add: tuple[str, ...]
    remove: tuple[str, ...]
    final_pool: tuple[str, ...]
    blocked_by_cooldown: tuple[str, ...] = ()
    blocked_by_cost: tuple[str, ...] = ()
    removal_action: Literal["close_immediately", "stop_new_orders"] = "stop_new_orders"
    max_symbol_position_usdt: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RadarUniverseRule:
    """机器人动态币池 RadarUniverse 选币与轮动规则。"""

    condition_tree: dict[str, Any] = field(default_factory=dict)
    opportunity_types: tuple[RadarOpportunityType, ...] = ()
    min_score: Decimal = Decimal("60")
    sort_by: str = "score"  # "score" 或任一因子名
    top_n: int = 5
    rotation_interval_seconds: int = 900
    cooldown_seconds: int = 1800
    max_symbol_position_usdt: Decimal | None = None
    estimated_switch_cost_bps: Decimal = Decimal("20")
    min_edge_over_cost_bps: Decimal = Decimal("30")
    on_remove_action: Literal["close_immediately", "stop_new_orders"] = "stop_new_orders"
