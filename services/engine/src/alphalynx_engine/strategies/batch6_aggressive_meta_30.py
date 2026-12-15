"""内置策略库 3.0 — 第二批激进 5 个 + 专业与元策略 4 个（L3 / L4 与组合元控制）。

包含策略：
18. profit_snowball: 浮盈滚仓器（L4 核心，严禁亏损补仓）
19. liquidation_reversal: 爆仓簇反转（实时强平流 + 盘口失衡）
20. smart_liquidation_hunter: 瀑布插针分批接针（带严格时间止损）
21. new_listing_momentum: 新币上线首日动量（限 L4 火箭仓手动确认开启）
22. event_driven: 宏观与代币解锁事件驱动交易
23. cross_exchange_spread_v2: 跨所价差增强版（净价差 > 3x 摩擦成本 + 单腿超时对冲）
24. triangular_arb_scanner: 三角套利扫描器（默认关闭，仅限 VIP/零费率账户）
25. dynamic_kelly_allocator: 动态分数凯利资金分配器（最多 1/4 凯利 + 相关性惩罚）
26. strategy_decay_monitor: 策略衰退监控器（实盘偏离基准自动降权/暂停并告警）
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import ExchangeId, MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO, utc_now
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import BarEvent, TimerEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata

_BPS_DIVISOR = Decimal("10000")
_MAX_QUARTER_KELLY = Decimal("0.25")


def _dec(raw: Any, default: Decimal = ZERO) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    if raw is None:
        return default
    return Decimal(str(raw))


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


# ======================================================================
# 18. profit_snowball 浮盈滚仓器（L4 核心）
# ======================================================================
class ProfitSnowballParams(BaseModel):
    """L4 浮盈滚仓器参数：固定止损小额试错，达 1R 推成本止损后再用浮盈滚仓，严禁亏损加仓。"""

    direction: Literal["long", "short", "auto"] = Field(
        default="auto", description="方向模式：auto 依据快慢均线顺势试错"
    )
    initial_risk_pct: Decimal = Field(
        default=Decimal("2"),
        ge=Decimal("0.5"),
        le=Decimal("5"),
        description="首次试错风控资金占比%",
    )
    initial_stop_loss_pct: Decimal = Field(
        default=Decimal("2.5"), ge=Decimal("0.5"), le=Decimal("10"), description="首仓初始硬止损%"
    )
    breakeven_trigger_r: Decimal = Field(
        default=Decimal("1.0"),
        ge=Decimal("0.8"),
        le=Decimal("3.0"),
        description="触发推至开仓成本止损的盈亏比 R",
    )
    breakeven_buffer_pct: Decimal = Field(
        default=Decimal("0.2"), ge=ZERO, le=Decimal("2"), description="成本止损线盈利缓冲%"
    )
    max_pyramid_layers: int = Field(default=3, ge=1, le=5, description="最大浮盈金字塔加仓次数")
    pyramid_decay_ratio: Decimal = Field(
        default=Decimal("0.6"), ge=Decimal("0.3"), le=Decimal("1.0"), description="每次滚仓递减比例"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")


class ProfitSnowballStrategy(BaseStrategy[ProfitSnowballParams]):
    """profit_snowball：小资金火箭仓核心策略——赢时滚仓、输时截断、绝不亏损摊平。"""

    params_model = ProfitSnowballParams
    metadata = StrategyMetadata(
        key="profit_snowball",
        name="L4 浮盈金字塔滚仓器",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="high",
        min_capital_usdt=Decimal("20"),
        suitable_regimes=("trending", "high_volatility"),
        allowed_trading_modes=(
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L3", "L4"),
        principle_zh=(
            "严格遵守顺势滚仓铁律：第一笔仓位仅用固定小额止损试错；"
            "只有当浮盈达到 1R 并将止损推至开仓成本价之上后，才允许用受保护利润递减式加仓；"
            "任何亏损状态下严禁逆势补仓摊平成本。"
        ),
        applicable_market_zh="强烈单边大趋势启动阶段（严控在独立隔离的 L4 小资金仓位运行）。",
        risk_warning_zh=(
            "高杠杆环境下反抽插针仍可能快速回吐浮盈并击穿成本止损线；"
            "仅限 ≤200U 物理隔离仓运行，连损触发冷静期将强制锁仓 7 天。"
        ),
        capital_advice_zh="专供 20–200 USDT 小资金物理隔离挑战仓使用。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "15m",
            "lookback_days": 730,
            "initial_capital": "200",
        },
    )

    async def on_start(self) -> None:
        self._layers_used: int = 0
        self._active_stop: Decimal | None = None
        self._risk_1r_usdt: Decimal = ZERO
        self._breakeven_locked: bool = False

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)
        entry = self.ctx.get_avg_entry_price(event.symbol)

        if pos == ZERO:
            self._layers_used = 0
            self._active_stop = None
            self._breakeven_locked = False
            ind = self.ctx.get_indicators(event.symbol)
            fast = _dec(ind.get("ema_12"))
            slow = _dec(ind.get("ema_26"))
            if self.params.direction == "long" or (self.params.direction == "auto" and fast > slow):
                side = OrderSide.BUY
                sl = (px * (ONE - self.params.initial_stop_loss_pct / HUNDRED)).quantize(
                    Decimal("0.01")
                )
            elif self.params.direction == "short" or (
                self.params.direction == "auto" and fast < slow and fast > ZERO
            ):
                side = OrderSide.SELL
                sl = (px * (ONE + self.params.initial_stop_loss_pct / HUNDRED)).quantize(
                    Decimal("0.01")
                )
            else:
                return

            risk_usdt = (self.ctx.equity_usdt * self.params.initial_risk_pct / HUNDRED).quantize(
                Decimal("0.01")
            )
            stop_dist_pct = self.params.initial_stop_loss_pct / HUNDRED
            notional = risk_usdt / max(stop_dist_pct, Decimal("0.005"))
            qty = _step_down(notional / px, self.params.qty_step)
            if qty <= ZERO:
                return
            self._risk_1r_usdt = risk_usdt
            self._active_stop = sl
            self._layers_used = 1
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=side,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"snowball_layer": 1, "risk_1r": str(risk_usdt)},
            )
            return

        # 持仓中检查止损 & 浮盈滚仓规则（严禁亏损加仓）
        if entry <= ZERO:
            return
        upnl = (px - entry) * pos
        if self._active_stop is not None and (
            (pos > ZERO and px <= self._active_stop) or (pos < ZERO and px >= self._active_stop)
        ):
            await self.ctx.close_position(event.symbol)
            self._layers_used = 0
            self._active_stop = None
            return

        # 铁律：亏损或未达 1R 时严禁加仓
        if upnl <= ZERO or self._risk_1r_usdt <= ZERO:
            return
        current_r = upnl / self._risk_1r_usdt
        if current_r < self.params.breakeven_trigger_r:
            return

        # 先推止损至保本线以上，再允许加仓
        buf = self.params.breakeven_buffer_pct / HUNDRED
        new_be = (
            (entry * (ONE + buf)).quantize(Decimal("0.01"))
            if pos > ZERO
            else (entry * (ONE - buf)).quantize(Decimal("0.01"))
        )
        self._active_stop = new_be
        self._breakeven_locked = True

        if self._layers_used < self.params.max_pyramid_layers:
            decay = self.params.pyramid_decay_ratio**self._layers_used
            add_notional = min(upnl * Decimal("2"), self.ctx.equity_usdt * decay)
            add_qty = _step_down(add_notional / px, self.params.qty_step)
            if add_qty > ZERO:
                self._layers_used += 1
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY if pos > ZERO else OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=add_qty,
                    reference_price=px,
                    stop_loss_price=new_be,
                    metadata={
                        "snowball_layer": self._layers_used,
                        "breakeven_stop": str(new_be),
                        "protected_upnl": str(upnl.quantize(Decimal("0.01"))),
                    },
                )

    def save_state(self) -> dict[str, Any]:
        return {
            "layers_used": self._layers_used,
            "active_stop": str(self._active_stop) if self._active_stop is not None else None,
            "risk_1r_usdt": str(self._risk_1r_usdt),
            "breakeven_locked": self._breakeven_locked,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self._layers_used = int(state.get("layers_used", 0))
        raw_s = state.get("active_stop")
        self._active_stop = Decimal(str(raw_s)) if raw_s is not None else None
        self._risk_1r_usdt = Decimal(str(state.get("risk_1r_usdt", "0")))
        self._breakeven_locked = bool(state.get("breakeven_locked", False))


# ======================================================================
# 19. liquidation_reversal 爆仓簇反转
# ======================================================================
class LiquidationReversalParams(BaseModel):
    """爆仓簇反转参数（基于实时全市场强平集群与盘口买/卖承接失衡）。"""

    min_cluster_usdt: Decimal = Field(
        default=Decimal("5000000"), gt=ZERO, description="触发反转监测的短时强平簇金额门槛"
    )
    min_orderbook_imbalance: Decimal = Field(
        default=Decimal("1.8"), ge=Decimal("1.1"), description="反向盘口承接失衡倍数阈值"
    )
    order_notional_usdt: Decimal = Field(
        default=Decimal("150"), gt=ZERO, description="单笔试探名义额"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("2.0"), ge=Decimal("0.5"), le=Decimal("8"), description="固定止损%"
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("4.0"), ge=Decimal("1"), le=Decimal("20"), description="快速止盈%"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="数量步长")


class LiquidationReversalStrategy(BaseStrategy[LiquidationReversalParams]):
    """liquidation_reversal：强平流衰竭 + 盘口反转承接共振策略。"""

    params_model = LiquidationReversalParams
    metadata = StrategyMetadata(
        key="liquidation_reversal",
        name="爆仓簇流动性反转",
        category="mean_reversion",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="high",
        min_capital_usdt=Decimal("30"),
        suitable_regimes=("high_volatility",),
        allowed_trading_modes=(
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L3", "L4"),
        principle_zh=(
            "跟踪全市场强平集群脉冲：当空头或多头被动连环踩踏强平达到阈值、"
            "同时对手方买/卖盘口挂单承接失衡比显著转强时，捕捉强平抛压竭尽后的流动性回补反转。"
        ),
        applicable_market_zh="剧烈洗盘插针或连环强平后的快速修复阶段。",
        risk_warning_zh="踩踏尚未结束时可能遭遇二次瀑布延续，必须带紧窄止损禁止扛单。",
        capital_advice_zh="建议放在 L3/L4 小额度风控仓运行。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "5m",
            "lookback_days": 730,
            "initial_capital": "200",
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)
        entry = self.ctx.get_avg_entry_price(event.symbol)
        if pos != ZERO and entry > ZERO:
            pnl_pct = ((px - entry) / entry) * HUNDRED * (ONE if pos > ZERO else -ONE)
            if pnl_pct >= self.params.take_profit_pct or pnl_pct <= -self.params.stop_loss_pct:
                await self.ctx.close_position(event.symbol)
            return

        cluster = self.ctx.get_auxiliary_data("liquidation_cluster")
        if not isinstance(cluster, dict):
            return
        long_liqs = _dec(cluster.get("long_liq_usdt"))
        short_liqs = _dec(cluster.get("short_liq_usdt"))
        imbalance = _dec(cluster.get("bid_ask_imbalance"), ONE)

        qty = _step_down(self.params.order_notional_usdt / px, self.params.qty_step)
        if qty <= ZERO:
            return
        # 多头连环爆仓 + 买盘承接强 -> 反向做多
        if (
            long_liqs >= self.params.min_cluster_usdt
            and imbalance >= self.params.min_orderbook_imbalance
        ):
            sl = (px * (ONE - self.params.stop_loss_pct / HUNDRED)).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"liq_cluster_usdt": str(long_liqs), "imbalance": str(imbalance)},
            )
        # 空头连环逼空爆仓 + 卖盘压制 -> 反向做空
        elif short_liqs >= self.params.min_cluster_usdt and imbalance <= (
            ONE / self.params.min_orderbook_imbalance
        ):
            sl = (px * (ONE + self.params.stop_loss_pct / HUNDRED)).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"liq_cluster_usdt": str(short_liqs), "imbalance": str(imbalance)},
            )


# ======================================================================
# 20. smart_liquidation_hunter 瀑布插针分批接针
# ======================================================================
class SmartLiquidationHunterParams(BaseModel):
    """瀑布插针分批接针参数（必须携带严格时间止损 + 底部止损防接在半山腰）。"""

    min_drop_pct: Decimal = Field(
        default=Decimal("4.0"),
        ge=Decimal("1.5"),
        le=Decimal("25"),
        description="单根或连跌急跌幅度%",
    )
    min_lower_wick_ratio: Decimal = Field(
        default=Decimal("0.45"),
        ge=Decimal("0.1"),
        le=Decimal("0.9"),
        description="下影线占K线振幅最低比例",
    )
    max_batches: int = Field(default=3, ge=1, le=5, description="最大分批接针次数")
    batch_notional_usdt: Decimal = Field(
        default=Decimal("60"), gt=ZERO, description="每批接针名义额"
    )
    max_hold_bars: int = Field(default=6, ge=1, le=48, description="严格时间止损K线数（超时强平）")
    stop_loss_pct: Decimal = Field(
        default=Decimal("3.0"), ge=Decimal("0.5"), le=Decimal("10"), description="入场均价硬止损%"
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("3.5"), ge=Decimal("1"), le=Decimal("15"), description="反弹止盈%"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")


class SmartLiquidationHunterStrategy(BaseStrategy[SmartLiquidationHunterParams]):
    """smart_liquidation_hunter：带严格时间止损的分批接针猎手，严防无休止阴跌接飞刀。"""

    params_model = SmartLiquidationHunterParams
    metadata = StrategyMetadata(
        key="smart_liquidation_hunter",
        name="智能瀑布接针（带时间止损）",
        category="mean_reversion",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="high",
        min_capital_usdt=Decimal("30"),
        suitable_regimes=("high_volatility",),
        allowed_trading_modes=(
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L3", "L4"),
        principle_zh=(
            "捕获单针恐慌性闪崩（满足跌幅与长下影线承接特征）进行限次分批挂单接针；"
            "持仓达到 max_hold_bars 仍未实现反抽盈利时触发「时间止损」立即平仓，"
            "防止阴跌中接在半山腰演化成深套。"
        ),
        applicable_market_zh="剧烈抛售瞬间流动性断层导致的超跌下影线修复行情。",
        risk_warning_zh="极端黑天鹅连续暴跌阶段时间止损将集中兑现多笔亏损，请控制单批金额与总批数。",
        capital_advice_zh="建议资金 ≥ 60 USDT，分 2-3 批严控总敞口。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "15m",
            "lookback_days": 730,
            "initial_capital": "200",
        },
    )

    async def on_start(self) -> None:
        self._bars_held: int = 0
        self._batches_used: int = 0

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO or event.open <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)
        entry = self.ctx.get_avg_entry_price(event.symbol)

        if pos > ZERO:
            self._bars_held += 1
            pnl_pct = ((px - entry) / entry) * HUNDRED if entry > ZERO else ZERO
            # 严格时间止损 + 价格止损 + 止盈
            if (
                self._bars_held >= self.params.max_hold_bars
                or pnl_pct <= -self.params.stop_loss_pct
                or pnl_pct >= self.params.take_profit_pct
            ):
                await self.ctx.close_position(event.symbol)
                self._bars_held = 0
                self._batches_used = 0
                return

        if self._batches_used >= self.params.max_batches:
            return

        bar_range = event.high - event.low
        drop_pct = ((event.open - event.low) / event.open) * HUNDRED
        lower_wick = min(event.open, px) - event.low
        wick_ratio = (lower_wick / bar_range) if bar_range > ZERO else ZERO

        if drop_pct >= self.params.min_drop_pct and wick_ratio >= self.params.min_lower_wick_ratio:
            qty = _step_down(self.params.batch_notional_usdt / px, self.params.qty_step)
            if qty <= ZERO:
                return
            self._batches_used += 1
            if pos == ZERO:
                self._bars_held = 0
            sl = (px * (ONE - self.params.stop_loss_pct / HUNDRED)).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=qty,
                price=px,
                reference_price=px,
                stop_loss_price=sl,
                metadata={
                    "hunter_batch": self._batches_used,
                    "wick_ratio": str(wick_ratio.quantize(Decimal("0.01"))),
                },
            )


# ======================================================================
# 21. new_listing_momentum 新币上线首日动量（严限 L4 手动确认）
# ======================================================================
class NewListingMomentumParams(BaseModel):
    """新币上线首日动量参数（默认关闭，仅 L4 火箭仓用户手动风险确认后开启）。"""

    manual_confirmed: bool = Field(
        default=False, description="风控红线门控：默认 False，必须手动签署 L4 风险告知确认后开启"
    )
    max_listing_age_hours: int = Field(
        default=24, ge=1, le=72, description="仅限上线 N 小时内新币动量窗口"
    )
    min_radar_score: Decimal = Field(
        default=Decimal("75"), ge=Decimal("50"), le=Decimal("100"), description="Lynx Radar 最低分"
    )
    order_notional_usdt: Decimal = Field(
        default=Decimal("50"), gt=ZERO, description="单笔下单名义额"
    )
    trailing_stop_pct: Decimal = Field(
        default=Decimal("6"), ge=Decimal("2"), le=Decimal("20"), description="严格移动止损%"
    )
    qty_step: Decimal = Field(default=Decimal("0.1"), gt=ZERO, description="数量步长")


class NewListingMomentumStrategy(BaseStrategy[NewListingMomentumParams]):
    """new_listing_momentum：联动 Lynx Radar 捕捉新币首日动量（默认禁止自动交易）。"""

    params_model = NewListingMomentumParams
    metadata = StrategyMetadata(
        key="new_listing_momentum",
        name="新币上线首日动量（L4手动确认）",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="high",
        min_capital_usdt=Decimal("20"),
        suitable_regimes=("high_volatility",),
        allowed_trading_modes=(TradingMode.EXTREME, TradingMode.CUSTOM),
        allowed_earn_tiers=("L4",),
        principle_zh=(
            "联动 Lynx Radar 的 new_listing 机会流，仅在用户手动确认开启"
            "（manual_confirmed=True）且在 L4 物理隔离火箭仓中运行时，"
            "对高热度高分新币在上线 24h 内顺势突破轻仓追击并设移动止损。"
        ),
        applicable_market_zh="牛市新币上市首日流动性爆发阶段。",
        risk_warning_zh=(
            "新币首日极易遭遇项目方/做市商密集抛压、超大滑点或瞬时腰斩，"
            "默认仅提醒不自动交易，严禁使用主账户大资金开启。"
        ),
        capital_advice_zh="严格限定 20–200 USDT L4 物理隔离火箭仓。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "15m",
            "lookback_days": 730,
            "initial_capital": "200",
        },
    )

    async def on_start(self) -> None:
        self._peak_since_entry: Decimal = ZERO

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)
        if pos > ZERO:
            self._peak_since_entry = max(self._peak_since_entry, px)
            trail_stop = self._peak_since_entry * (ONE - self.params.trailing_stop_pct / HUNDRED)
            if px <= trail_stop:
                await self.ctx.close_position(event.symbol)
                self._peak_since_entry = ZERO
            return

        # 铁律：未手动风险确认绝不下单
        if not self.params.manual_confirmed:
            return

        listing = self.ctx.get_auxiliary_data("new_listing_signal")
        if not isinstance(listing, dict):
            return
        age_hours = _dec(listing.get("listing_age_hours"), Decimal("999"))
        score = _dec(listing.get("radar_score"))
        if (
            age_hours > Decimal(self.params.max_listing_age_hours)
            or score < self.params.min_radar_score
        ):
            return

        if px > event.open:
            qty = _step_down(self.params.order_notional_usdt / px, self.params.qty_step)
            if qty <= ZERO:
                return
            self._peak_since_entry = px
            sl = (px * (ONE - self.params.trailing_stop_pct / HUNDRED)).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"listing_age_hours": str(age_hours), "radar_score": str(score)},
            )


# ======================================================================
# 22. event_driven 宏观与解锁事件驱动交易
# ======================================================================
class EventDrivenParams(BaseModel):
    """宏观数据（CPI/FOMC/非农）与大额代币解锁事件驱动交易参数。"""

    min_unlock_supply_pct: Decimal = Field(
        default=Decimal("2.0"), ge=Decimal("0.5"), description="代币悬崖解锁占流通量最低触发%"
    )
    window_minutes_before: int = Field(
        default=60, ge=5, le=1440, description="事件前介入窗口(分钟)"
    )
    window_minutes_after: int = Field(
        default=120, ge=5, le=1440, description="事件后最迟平仓(分钟)"
    )
    order_notional_usdt: Decimal = Field(default=Decimal("100"), gt=ZERO, description="单笔名义额")
    stop_loss_pct: Decimal = Field(
        default=Decimal("3.0"), ge=Decimal("0.5"), le=Decimal("12"), description="固定止损%"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="步长")


class MacroEventDrivenStrategy(BaseStrategy[EventDrivenParams]):
    """event_driven：宏观与代币解锁时间窗口事件驱动策略。"""

    params_model = EventDrivenParams
    metadata = StrategyMetadata(
        key="event_driven",
        name="宏观与解锁事件驱动",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="high",
        min_capital_usdt=Decimal("50"),
        suitable_regimes=("high_volatility",),
        allowed_trading_modes=(
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L3", "L4"),
        principle_zh=(
            "对接 DataHub 宏观事件（FOMC/CPI/NFP）与代币大额解锁日历："
            "在大额解锁临近做空对冲，或依据宏观预期超调方向带硬止损介入，事件窗口结束后强制清仓退场。"
        ),
        applicable_market_zh="关键宏观利率决议发布前后及山寨大额悬崖解锁窗口。",
        risk_warning_zh="重要数据发布瞬间盘口点差急剧拉宽、双边扫针风险极高。",
        capital_advice_zh="建议小仓位 L3/L4 严格限制单笔风险。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "15m",
            "lookback_days": 730,
            "initial_capital": "500",
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        ev = self.ctx.get_auxiliary_data("macro_or_unlock_event")
        pos = self.ctx.get_position(event.symbol)
        if not isinstance(ev, dict):
            return

        mins_to_event = int(ev.get("minutes_to_event", 9999))
        if pos != ZERO and mins_to_event <= -self.params.window_minutes_after:
            await self.ctx.close_position(event.symbol)
            return
        if pos != ZERO:
            return

        if mins_to_event > self.params.window_minutes_before or mins_to_event < -30:
            return

        ev_type = str(ev.get("event_type") or "").lower()
        bias = str(ev.get("bias") or "").lower()
        unlock_pct = _dec(ev.get("unlock_supply_pct"))

        side: OrderSide | None = None
        if ev_type == "token_unlock" and unlock_pct >= self.params.min_unlock_supply_pct:
            side = OrderSide.SELL
        elif bias == "bullish":
            side = OrderSide.BUY
        elif bias == "bearish":
            side = OrderSide.SELL
        if side is None:
            return

        qty = _step_down(self.params.order_notional_usdt / px, self.params.qty_step)
        if qty <= ZERO:
            return
        sl = (
            px * (ONE - self.params.stop_loss_pct / HUNDRED)
            if side == OrderSide.BUY
            else px * (ONE + self.params.stop_loss_pct / HUNDRED)
        ).quantize(Decimal("0.01"))
        await self.ctx.submit_order(
            symbol=event.symbol,
            side=side,
            order_type=OrderType.MARKET,
            quantity=qty,
            reference_price=px,
            stop_loss_price=sl,
            metadata={"event_type": ev_type, "minutes_to_event": mins_to_event},
        )


# ======================================================================
# 23a. cross_exchange_spread_v2 跨所价差增强版
# ======================================================================
class CrossExchangeSpreadV2Params(BaseModel):
    """跨所价差增强版参数：净价差 > 3x 双边摩擦成本才开仓，带单腿超时对冲保护。"""

    min_friction_multiple: Decimal = Field(
        default=Decimal("3.0"),
        ge=Decimal("2.0"),
        le=Decimal("10.0"),
        description="最低成本覆盖倍数",
    )
    total_friction_bps: Decimal = Field(
        default=Decimal("12"), gt=ZERO, description="双边合计手续费+滑点预估(bps)"
    )
    single_leg_hedge_timeout_sec: int = Field(
        default=5, ge=1, le=60, description="单腿成交而对侧超时未成时强行市价对冲秒数"
    )
    leg_notional_usdt: Decimal = Field(default=Decimal("500"), gt=ZERO, description="单笔名义额")
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")


class CrossExchangeSpreadV2Strategy(BaseStrategy[CrossExchangeSpreadV2Params]):
    """cross_exchange_spread_v2：高安全边际跨所搬砖 + 单腿残缺超时强制对冲。"""

    params_model = CrossExchangeSpreadV2Params
    metadata = StrategyMetadata(
        key="cross_exchange_spread_v2",
        name="跨所价差套利 V2（单腿保护）",
        category="arbitrage",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("800"),
        suitable_regimes=("high_volatility", "all"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3", "L4"),
        principle_zh=(
            "只有当跨交易所买卖一档净价差严格大于 min_friction_multiple"
            "（默认 3 倍）双边摩擦成本时才出击；"
            "若一腿成交而另一腿超时未成交，触发单腿超时对冲保护立即反手市价消除裸露风险。"
        ),
        applicable_market_zh="行情急剧波动导致两所价格短暂异步阶段。",
        risk_warning_zh="极端行情滑点可能突破 3 倍摩擦预算；须在两个交易所提前备足可用余额。",
        capital_advice_zh="建议两端各自配置 ≥ 400 USDT 现货/保证金。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1m",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_start(self) -> None:
        self._unhedged_since: datetime | None = None
        self._unhedged_leg: dict[str, Any] | None = None

    async def on_bar(self, event: BarEvent) -> None:
        _ = event
        unhedged = self.ctx.get_auxiliary_data("unhedged_single_leg")
        if isinstance(unhedged, dict) and unhedged.get("filled_side"):
            elapsed = int(unhedged.get("elapsed_sec", 0))
            if elapsed >= self.params.single_leg_hedge_timeout_sec:
                fill_side = str(unhedged["filled_side"]).lower()
                close_side = OrderSide.SELL if fill_side == "buy" else OrderSide.BUY
                qty = _dec(unhedged.get("filled_qty"), ZERO)
                px = _dec(unhedged.get("mark_price"), ZERO)
                ex = ExchangeId(str(unhedged.get("exchange", self.ctx.exchange.value)))
                if qty > ZERO and px > ZERO:
                    await self.ctx.submit_order(
                        symbol=str(unhedged.get("symbol", event.symbol)),
                        side=close_side,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=px,
                        reduce_only=True,
                        exchange_override=ex,
                        metadata={"reason": "single_leg_timeout_hedge", "elapsed_sec": elapsed},
                    )
                return

        quote = self.ctx.get_auxiliary_data("cross_exchange_spread")
        if not isinstance(quote, dict):
            return
        buy_ex = ExchangeId(str(quote.get("buy_exchange", "okx")))
        sell_ex = ExchangeId(str(quote.get("sell_exchange", "binance")))
        ask_px = _dec(quote.get("buy_ask"))
        bid_px = _dec(quote.get("sell_bid"))
        if ask_px <= ZERO or bid_px <= ask_px:
            return
        gross_bps = ((bid_px - ask_px) / ask_px) * _BPS_DIVISOR
        required_bps = self.params.total_friction_bps * self.params.min_friction_multiple
        if gross_bps <= required_bps:
            return

        qty = _step_down(self.params.leg_notional_usdt / ask_px, self.params.qty_step)
        if qty <= ZERO:
            return
        await self.ctx.submit_order(
            symbol=event.symbol,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=ask_px,
            reference_price=ask_px,
            stop_loss_price=(ask_px * Decimal("0.97")).quantize(Decimal("0.01")),
            exchange_override=buy_ex,
            metadata={"spread_bps": str(gross_bps.quantize(Decimal("0.01")))},
        )
        await self.ctx.submit_order(
            symbol=event.symbol,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=bid_px,
            reference_price=bid_px,
            stop_loss_price=(bid_px * Decimal("1.03")).quantize(Decimal("0.01")),
            exchange_override=sell_ex,
            metadata={"spread_bps": str(gross_bps.quantize(Decimal("0.01")))},
        )


# ======================================================================
# 23b. triangular_arb_scanner 三角套利扫描器（默认关闭，仅 VIP/零费率）
# ======================================================================
class TriangularArbScannerParams(BaseModel):
    """同所三角套利扫描器参数（默认关闭，仅限 VIP / 零费率或做市豁免账户开启）。"""

    enabled: bool = Field(
        default=False, description="默认严格关闭；仅限 VIP 或零手续费账户了解风险后手动开启"
    )
    fee_per_leg_bps: Decimal = Field(
        default=Decimal("0"),
        ge=ZERO,
        le=Decimal("20"),
        description="单腿手续费(bps)，默认 VIP 零费",
    )
    min_net_edge_bps: Decimal = Field(
        default=Decimal("5"), gt=ZERO, description="扣除三腿手续费后的最低净套利门槛(bps)"
    )
    notional_usdt: Decimal = Field(default=Decimal("300"), gt=ZERO, description="起始环路名义额")


class TriangularArbScannerStrategy(BaseStrategy[TriangularArbScannerParams]):
    """triangular_arb_scanner：三币汇率闭合环路套利扫描（默认关闭 + VIP/零费率标注）。"""

    params_model = TriangularArbScannerParams
    metadata = StrategyMetadata(
        key="triangular_arb_scanner",
        name="三角套利扫描器（仅限VIP/零费率）",
        category="arbitrage",
        supported_markets=(MarketType.SPOT,),
        risk_level="medium",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("high_volatility", "all"),
        allowed_trading_modes=(
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L3", "L4"),
        is_pro=True,
        principle_zh=(
            "同一交易所内扫描三条关联交易对（如 BTC/USDT、ETH/USDT、ETH/BTC）的隐含交叉汇率偏离；"
            "扣除三笔吃单手续费后净利仍大于门槛时触发快速闭合套利。仅限 VIP/零费率账户使用。"
        ),
        applicable_market_zh="极少数做市/VIP零费率账户于波动瞬间捕捉盘口短暂定价错误。",
        risk_warning_zh=(
            "普通散户 Taker 费率三腿叠加达 15-30 bps 以上几乎必然亏损，因此本策略默认关闭。"
        ),
        capital_advice_zh="仅供 VIP 零费率或负 Maker 返佣账户使用。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1m",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_start(self) -> None:
        self._last_scan: dict[str, Any] | None = None

    async def on_bar(self, event: BarEvent) -> None:
        _ = event
        tri = self.ctx.get_auxiliary_data("triangular_quotes")
        if not isinstance(tri, dict):
            return
        ab_ask = _dec(tri.get("btc_usdt_ask"))  # USDT -> BTC
        bc_ask = _dec(tri.get("eth_btc_ask"))  # BTC -> ETH
        ca_bid = _dec(tri.get("eth_usdt_bid"))  # ETH -> USDT
        if ab_ask <= ZERO or bc_ask <= ZERO or ca_bid <= ZERO:
            return

        fee_factor = ONE - self.params.fee_per_leg_bps / _BPS_DIVISOR
        gross_ratio = (ONE / ab_ask) * (ONE / bc_ask) * ca_bid
        net_ratio = gross_ratio * (fee_factor**3)
        net_edge_bps = ((net_ratio - ONE) * _BPS_DIVISOR).quantize(Decimal("0.01"))
        self._last_scan = {
            "enabled": self.params.enabled,
            "net_edge_bps": str(net_edge_bps),
            "triggered": self.params.enabled and net_edge_bps >= self.params.min_net_edge_bps,
        }
        if not self.params.enabled or net_edge_bps < self.params.min_net_edge_bps:
            return

        btc_qty = (self.params.notional_usdt / ab_ask).quantize(Decimal("0.0001"))
        if btc_qty <= ZERO:
            return
        await self.ctx.submit_order(
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=btc_qty,
            reference_price=ab_ask,
            metadata={"tri_net_edge_bps": str(net_edge_bps)},
        )

    def save_state(self) -> dict[str, Any]:
        return {"last_scan": self._last_scan}

    def load_state(self, state: dict[str, Any]) -> None:
        self._last_scan = state.get("last_scan")


# ======================================================================
# 24. dynamic_kelly_allocator 动态分数凯利资金分配器（元策略）
# ======================================================================
class DynamicKellyAllocatorParams(BaseModel):
    """分数凯利资金分配参数（硬封顶 ≤ 1/4 凯利，含策略相关性惩罚）。"""

    max_kelly_fraction: Decimal = Field(
        default=Decimal("0.25"),
        gt=ZERO,
        le=Decimal("0.25"),
        description="分数凯利硬上限（不可超过 0.25 即 1/4 凯利）",
    )
    correlation_penalty_weight: Decimal = Field(
        default=Decimal("0.5"), ge=ZERO, le=Decimal("1.0"), description="组合平均相关性惩罚系数"
    )
    min_weight_pct: Decimal = Field(default=Decimal("2"), ge=ZERO, description="入选策略最小权重%")

    @model_validator(mode="after")
    def _cap_quarter_kelly(self) -> "DynamicKellyAllocatorParams":
        if self.max_kelly_fraction > _MAX_QUARTER_KELLY:
            raise ValueError("安全红线：分数凯利上限严禁超过 0.25（1/4 凯利）")
        return self


class DynamicKellyAllocatorStrategy(BaseStrategy[DynamicKellyAllocatorParams]):
    """dynamic_kelly_allocator：元策略，基于胜率/盈亏比与相关性惩罚输出组合权重。"""

    params_model = DynamicKellyAllocatorParams
    metadata = StrategyMetadata(
        key="dynamic_kelly_allocator",
        name="动态分数凯利资金分配器",
        category="ai",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3", "L4", "S2"),
        principle_zh=(
            "基于各子策略滚动胜率 p 与盈亏比 b 计算全凯利 f* = p - (1-p)/b，"
            "按组合平均相关性进行惩罚折扣，并严格封顶于 1/4 凯利（0.25）"
            "防止参数估计误差引起过度集中。"
        ),
        applicable_market_zh="多策略并行组合（如 S1 杠铃 / S2 AI 托管动态权重分配）。",
        risk_warning_zh="极端市场下不同策略相关性可能瞬间趋近于 1，务必保留 1/4 凯利安全系数。",
        capital_advice_zh="元策略用于控制子策略资金配比。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._last_allocations: dict[str, str] = {}

    async def on_timer(self, event: TimerEvent) -> None:
        _ = event
        candidates = self.ctx.get_auxiliary_data("kelly_sub_strategies")
        if not isinstance(candidates, list) or not candidates:
            return
        weights: dict[str, Decimal] = {}
        for item in candidates:
            key = str(item.get("strategy_key") or "")
            p = _dec(item.get("win_rate"))
            b = _dec(item.get("payoff_ratio"))
            corr = max(ZERO, min(ONE, _dec(item.get("avg_correlation"), ZERO)))
            if not key or b <= ZERO or p <= ZERO or p >= ONE:
                continue
            full_k = p - ((ONE - p) / b)
            if full_k <= ZERO:
                weights[key] = ZERO
                continue
            corr_factor = max(Decimal("0.2"), ONE - corr * self.params.correlation_penalty_weight)
            capped_k = min(self.params.max_kelly_fraction, full_k * self.params.max_kelly_fraction)
            w_pct = (capped_k * corr_factor * HUNDRED).quantize(Decimal("0.01"))
            weights[key] = w_pct if w_pct >= self.params.min_weight_pct else ZERO

        total = sum(weights.values(), ZERO)
        if total > HUNDRED:
            scale = HUNDRED / total
            weights = {k: (v * scale).quantize(Decimal("0.01")) for k, v in weights.items()}
        self._last_allocations = {k: str(v) for k, v in weights.items()}

    def save_state(self) -> dict[str, Any]:
        return {"allocations": self._last_allocations}

    def load_state(self, state: dict[str, Any]) -> None:
        self._last_allocations = dict(state.get("allocations") or {})


# ======================================================================
# 25. strategy_decay_monitor 策略衰退监控器（元策略）
# ======================================================================
class StrategyDecayMonitorParams(BaseModel):
    """策略衰退监控参数（实盘表现显著劣于回测基准时自动降权或暂停并告警）。"""

    max_sharpe_drop_ratio_pct: Decimal = Field(
        default=Decimal("40"),
        ge=Decimal("10"),
        le=Decimal("90"),
        description="实盘夏普较回测下降触发阈值%",
    )
    drawdown_breach_multiplier: Decimal = Field(
        default=Decimal("1.5"),
        ge=Decimal("1.1"),
        le=Decimal("3.0"),
        description="实盘回撤超越回测倍数",
    )
    deweight_factor_pct: Decimal = Field(
        default=Decimal("50"),
        ge=Decimal("10"),
        le=Decimal("90"),
        description="触发衰退后的降权目标比例%",
    )
    pause_on_severe_decay: bool = Field(
        default=True, description="夏普转负或回撤双倍超标时自动建议暂停策略"
    )


class StrategyDecayMonitorStrategy(BaseStrategy[StrategyDecayMonitorParams]):
    """strategy_decay_monitor：实盘滚动夏普/回撤漂移监控、降权与暂停告警器。"""

    params_model = StrategyDecayMonitorParams
    metadata = StrategyMetadata(
        key="strategy_decay_monitor",
        name="策略衰退与漂移监控器",
        category="ai",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="low",
        min_capital_usdt=Decimal("100"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L0", "L0.5", "L1", "L2", "L3", "L4", "S1", "S2"),
        principle_zh=(
            "持续对比策略实盘滚动夏普与最大回撤同回测/影子盘基准表现；"
            "一旦识别 Alpha 衰减或结构性失效信号，自动执行降权（deweighted）"
            "或在严重偏离时标记暂停（paused）并向用户推送风险告警。"
        ),
        applicable_market_zh="全天候元风控护航，适用于所有已上架和运行中的策略组合。",
        risk_warning_zh=(
            "短期市场结构换挡亦可能触发短暂告警，应结合周度 Walk-Forward 验证结果判断。"
        ),
        capital_advice_zh="建议作为后台组合质量看门狗常驻启用。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._decay_reports: list[dict[str, Any]] = []

    async def on_timer(self, event: TimerEvent) -> None:
        _ = event
        metrics = self.ctx.get_auxiliary_data("strategy_decay_metrics")
        if not isinstance(metrics, list):
            return
        reports: list[dict[str, Any]] = []
        now_iso = utc_now().isoformat()
        for row in metrics:
            key = str(row.get("strategy_key") or "")
            bt_sharpe = _dec(row.get("backtest_sharpe"), Decimal("1.5"))
            live_sharpe = _dec(row.get("live_rolling_sharpe"), Decimal("1.5"))
            bt_dd = _dec(row.get("backtest_max_drawdown_pct"), Decimal("10"))
            live_dd = _dec(row.get("live_drawdown_pct"), ZERO)

            sharpe_drop = (
                ((bt_sharpe - live_sharpe) / bt_sharpe) * HUNDRED if bt_sharpe > ZERO else ZERO
            )
            dd_breach = bt_dd > ZERO and live_dd >= bt_dd * self.params.drawdown_breach_multiplier
            severe = (live_sharpe < ZERO and bt_sharpe > ONE) or (
                bt_dd > ZERO and live_dd >= bt_dd * Decimal("2")
            )

            if severe and self.params.pause_on_severe_decay:
                status = "paused"
                weight_pct = ZERO
                notify = True
            elif sharpe_drop >= self.params.max_sharpe_drop_ratio_pct or dd_breach:
                status = "deweighted"
                weight_pct = self.params.deweight_factor_pct
                notify = True
            else:
                status = "healthy"
                weight_pct = HUNDRED
                notify = False

            reports.append(
                {
                    "strategy_key": key,
                    "status": status,
                    "recommended_weight_pct": str(weight_pct),
                    "sharpe_drop_pct": str(sharpe_drop.quantize(Decimal("0.01"))),
                    "dd_breach": dd_breach,
                    "notify_user": notify,
                    "checked_at": now_iso,
                }
            )
        self._decay_reports = reports

    def save_state(self) -> dict[str, Any]:
        return {"decay_reports": self._decay_reports}

    def load_state(self, state: dict[str, Any]) -> None:
        self._decay_reports = list(state.get("decay_reports") or [])
