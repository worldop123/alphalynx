"""第二批标准与进阶策略。

包含：mean_reversion / momentum_breakout / martingale_capped / rebalance / tv_signal。
"""

import hashlib
import hmac
import secrets
from collections import deque
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import AISignalEvent, BarEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


# ======================================================================
# 6. mean_reversion 均值回归（布林带 + RSI，ADX 过滤趋势行情）
# ======================================================================
class MeanReversionParams(BaseModel):
    """均值回归策略参数 Schema。"""

    rsi_oversold: Decimal = Field(
        default=Decimal("30"), ge=Decimal("10"), le=Decimal("45"), description="RSI 超卖买入阈值"
    )
    rsi_overbought: Decimal = Field(
        default=Decimal("70"), ge=Decimal("55"), le=Decimal("90"), description="RSI 超买卖出阈值"
    )
    max_adx_trend: Decimal = Field(
        default=Decimal("28"), ge=Decimal("10"), le=Decimal("60"), description="ADX 趋势过滤上限"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("3"), ge=Decimal("0.5"), le=Decimal("20"), description="固定止损%"
    )
    position_pct: Decimal = Field(
        default=Decimal("10"), ge=Decimal("1"), le=Decimal("100"), description="开仓资金占比%"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")

    @model_validator(mode="after")
    def _check_rsi(self) -> "MeanReversionParams":
        if self.rsi_oversold >= self.rsi_overbought:
            raise ValueError("rsi_oversold 必须小于 rsi_overbought")
        return self


class MeanReversionStrategy(BaseStrategy[MeanReversionParams]):
    """mean_reversion 均值回归（布林带上下轨 + RSI 超买超卖 + ADX 趋势过滤器）。"""

    params_model = MeanReversionParams
    metadata = StrategyMetadata(
        key="mean_reversion",
        name="布林 RSI 均值回归",
        category="mean_reversion",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "价格跌破布林带下轨且 RSI 超卖时做多回归中轨；"
            "用 ADX 指标识别强趋势（ADX > 阈值时禁止逆势接飞刀）。"
        ),
        applicable_market_zh="无明显单边大趋势的区间震荡市场。",
        risk_warning_zh="横盘突发单边突破时可能被止损，必须保持 ADX 过滤与硬止损生效。",
        capital_advice_zh="建议资金 ≥ 500 USDT，单笔止损敞口控制在总权益 1.5% 以内。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "ETH/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "steady",
            "strategy_params": MeanReversionParams().model_dump(mode="json"),
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        inds = self.ctx.get_indicators(event.symbol)
        bb = inds.get("bollinger")
        rsi = inds.get("rsi")
        adx = inds.get("adx")
        if bb is None or not isinstance(rsi, Decimal):
            return

        pos = self.ctx.get_position(event.symbol)
        # 回归至中轨或 RSI 达超买阈值时止盈平仓
        if pos > ZERO and (event.close >= bb.middle or rsi >= self.params.rsi_overbought):
            await self.ctx.close_position(event.symbol)
            return

        # 趋势过滤：ADX 超过阈值表明处于强单边行情，暂停逆势均值回归开仓
        if isinstance(adx, Decimal) and adx > self.params.max_adx_trend:
            return

        if pos <= ZERO and event.close <= bb.lower and rsi <= self.params.rsi_oversold:
            alloc = (self.ctx.equity_usdt * self.params.position_pct) / HUNDRED
            qty = _step_down(alloc / event.close, self.params.qty_step)
            if qty > ZERO:
                sl = event.close * (ONE - (self.params.stop_loss_pct / HUNDRED))
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                    stop_loss_price=sl,
                )


# ======================================================================
# 7. momentum_breakout 动量突破（成交量放大 + 价格突破）
# ======================================================================
class MomentumBreakoutParams(BaseModel):
    """动量放量突破策略参数 Schema。"""

    lookback_bars: int = Field(default=20, ge=5, le=200, description="价格高低点突破回望周期")
    volume_multiplier: Decimal = Field(
        default=Decimal("1.5"), ge=ONE, le=Decimal("10"), description="成交量相对均量放大倍数"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("3"), ge=Decimal("0.5"), le=Decimal("20"), description="破位止损%"
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("8"), ge=Decimal("1"), le=Decimal("100"), description="目标止盈%"
    )
    position_pct: Decimal = Field(
        default=Decimal("12"), ge=Decimal("1"), le=Decimal("100"), description="单次开仓权益占比%"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="数量步长")


class MomentumBreakoutStrategy(BaseStrategy[MomentumBreakoutParams]):
    """momentum_breakout 动量放量突破策略。"""

    params_model = MomentumBreakoutParams
    metadata = StrategyMetadata(
        key="momentum_breakout",
        name="放量动量突破",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="high",
        min_capital_usdt=Decimal("300"),
        suitable_regimes=("trending", "high_volatility"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "监测价格放量向上突破近期 N 根 K 线阻力高点"
            "（成交量需超越均量 volume_multiplier 倍），确认真实资金推进后追击突破动量。"
        ),
        applicable_market_zh="整理蓄势末期突发消息或趋势启动的放量加速行情。",
        risk_warning_zh="高波动假突破插针回落风险较高，需严设 stop_loss_pct 防止倒挂。",
        capital_advice_zh="建议资金 ≥ 500 USDT，搭配 Balanced 或 Aggressive 模式。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "balanced",
            "strategy_params": MomentumBreakoutParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | MomentumBreakoutParams | None = None) -> None:
        super().__init__(params)
        self._highs: deque[Decimal] = deque(maxlen=self.params.lookback_bars)
        self._vols: deque[Decimal] = deque(maxlen=self.params.lookback_bars)

    async def on_bar(self, event: BarEvent) -> None:
        if len(self._highs) < self.params.lookback_bars:
            hist = self.ctx.get_klines(event.symbol, limit=self.params.lookback_bars + 1)
            for hb in hist[:-1]:
                if hb.open_time_ms < event.open_time_ms:
                    self._highs.append(hb.high)
                    self._vols.append(hb.volume)

        pos = self.ctx.get_position(event.symbol)
        avg_entry = self.ctx.get_avg_entry_price(event.symbol)
        if pos > ZERO and avg_entry > ZERO:
            ret_pct = ((event.close - avg_entry) / avg_entry) * HUNDRED
            if ret_pct >= self.params.take_profit_pct or ret_pct <= -self.params.stop_loss_pct:
                await self.ctx.close_position(event.symbol)
                self._highs.append(event.high)
                self._vols.append(event.volume)
                return

        if len(self._highs) >= self.params.lookback_bars and pos <= ZERO:
            prev_high = max(self._highs)
            vol_ma = sum(self._vols, ZERO) / Decimal(len(self._vols))
            if event.close > prev_high and event.volume >= vol_ma * self.params.volume_multiplier:
                alloc = (self.ctx.equity_usdt * self.params.position_pct) / HUNDRED
                qty = _step_down(alloc / event.close, self.params.qty_step)
                if qty > ZERO:
                    sl = event.close * (ONE - (self.params.stop_loss_pct / HUNDRED))
                    await self.ctx.submit_order(
                        symbol=event.symbol,
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=event.close,
                        stop_loss_price=sl,
                    )

        self._highs.append(event.high)
        self._vols.append(event.volume)


# ======================================================================
# 8. martingale_capped 限层马丁（强制最大层数与总投入上限，超出后止损）
# ======================================================================
class MartingaleCappedParams(BaseModel):
    """限层马丁策略参数 Schema（强制层数上限与总投入上限）。"""

    base_order_usdt: Decimal = Field(default=Decimal("50"), gt=ZERO, description="首单金额 (USDT)")
    multiplier: Decimal = Field(
        default=Decimal("1.5"), ge=Decimal("1.1"), le=Decimal("3"), description="加仓倍率"
    )
    step_drop_pct: Decimal = Field(
        default=Decimal("3"), ge=Decimal("0.5"), le=Decimal("20"), description="每层补仓触发跌幅%"
    )
    max_layers: int = Field(default=4, ge=1, le=8, description="强制最大加仓层数（严禁无限马丁）")
    max_total_allocation_usdt: Decimal = Field(
        default=Decimal("1000"), gt=ZERO, description="强制最大累计总投入上限 (USDT)"
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("2.5"), ge=Decimal("0.5"), le=Decimal("30"), description="均价止盈目标%"
    )
    stop_loss_after_max_layer_pct: Decimal = Field(
        default=Decimal("4"), ge=Decimal("0.5"), le=Decimal("30"), description="满层后再跌强制止损%"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="数量步长")


class MartingaleCappedStrategy(BaseStrategy[MartingaleCappedParams]):
    """martingale_capped 限层安全马丁（强制最大层数与总预算上限 + 满层破位全平止损）。"""

    params_model = MartingaleCappedParams
    metadata = StrategyMetadata(
        key="martingale_capped",
        name="限层熔断马丁",
        category="mean_reversion",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="high",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("ranging",),
        allowed_trading_modes=(
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "逆势回调按固定步长与倍率加码拉低持仓均价并博弈反弹快速止盈；"
            "强制锁定 max_layers 层数与 max_total_allocation_usdt 预算上限，"
            "满层后继续跌破即刻止损保命。"
        ),
        applicable_market_zh="震荡箱体或短期超跌快速反弹行情（仅限激进/极限/自定义模式）。",
        risk_warning_zh="马丁格尔在极少数单边崩盘行情下会触及满层止损造成单轮显著回撤，绝不可关闭止损与层数上限。",
        capital_advice_zh="建议资金 ≥ 1000 USDT，至少覆盖全满层投入金额的 2 倍。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "ETH/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "aggressive",
            "strategy_params": MartingaleCappedParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | MartingaleCappedParams | None = None) -> None:
        super().__init__(params)
        self._layers_used = 0
        self._spent_usdt = ZERO
        self._last_entry_price: Decimal | None = None

    def _reset_cycle(self) -> None:
        self._layers_used = 0
        self._spent_usdt = ZERO
        self._last_entry_price = None

    async def on_bar(self, event: BarEvent) -> None:
        pos = self.ctx.get_position(event.symbol)
        avg_entry = self.ctx.get_avg_entry_price(event.symbol)

        if pos > ZERO and avg_entry > ZERO:
            pnl_pct = ((event.close - avg_entry) / avg_entry) * HUNDRED
            if pnl_pct >= self.params.take_profit_pct:
                await self.ctx.close_position(event.symbol)
                self._reset_cycle()
                return

            # 已达到最大层数或最大总投入，价格相对末次买入继续恶化 -> 强制止损平仓
            if (
                self._layers_used >= self.params.max_layers
                or self._spent_usdt >= self.params.max_total_allocation_usdt
            ) and self._last_entry_price is not None:
                extra_drop = (
                    (self._last_entry_price - event.close) / self._last_entry_price
                ) * HUNDRED
                if extra_drop >= self.params.stop_loss_after_max_layer_pct:
                    await self.ctx.close_position(event.symbol)
                    self._reset_cycle()
                    return

        if pos <= ZERO:
            self._reset_cycle()
            usdt = min(self.params.base_order_usdt, self.params.max_total_allocation_usdt)
            qty = _step_down(usdt / event.close, self.params.qty_step)
            if qty > ZERO:
                self._layers_used = 1
                self._spent_usdt = qty * event.close
                self._last_entry_price = event.close
                sl = event.close * Decimal("0.75")
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                    stop_loss_price=sl,
                )
            return

        if (
            self._layers_used < self.params.max_layers
            and self._spent_usdt < self.params.max_total_allocation_usdt
            and self._last_entry_price is not None
        ):
            drop_pct = ((self._last_entry_price - event.close) / self._last_entry_price) * HUNDRED
            if drop_pct >= self.params.step_drop_pct:
                next_usdt = self.params.base_order_usdt * (
                    self.params.multiplier**self._layers_used
                )
                budget_left = self.params.max_total_allocation_usdt - self._spent_usdt
                alloc_usdt = min(next_usdt, budget_left)
                qty = _step_down(alloc_usdt / event.close, self.params.qty_step)
                if qty > ZERO:
                    self._layers_used += 1
                    self._spent_usdt += qty * event.close
                    self._last_entry_price = event.close
                    await self.ctx.submit_order(
                        symbol=event.symbol,
                        side=OrderSide.BUY,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        reference_price=event.close,
                        stop_loss_price=event.close * Decimal("0.8"),
                    )


# ======================================================================
# 9. rebalance 多币种组合再平衡
# ======================================================================
class RebalanceParams(BaseModel):
    """多币种动态再平衡参数 Schema。"""

    target_weights: dict[str, Decimal] = Field(
        default_factory=lambda: {
            "BTC/USDT": Decimal("50"),
            "ETH/USDT": Decimal("50"),
        },
        description="各标的仓位目标权重%（总和不超过 100%）",
    )
    rebalance_mode: Literal["periodic", "threshold", "hybrid"] = Field(
        default="hybrid", description="触发方式：periodic 定期 / threshold 偏离阈值 / hybrid 混合"
    )
    interval_bars: int = Field(default=24, ge=1, le=720, description="定期检查间隔 K 线数")
    drift_threshold_pct: Decimal = Field(
        default=Decimal("5"), ge=Decimal("0.5"), le=Decimal("40"), description="权重偏离触发阈值%"
    )
    min_rebalance_usdt: Decimal = Field(
        default=Decimal("20"), gt=ZERO, description="单笔最小调仓名义额 (USDT)"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="数量步长")

    @model_validator(mode="after")
    def _validate_weights(self) -> "RebalanceParams":
        total = sum(self.target_weights.values(), ZERO)
        if total <= ZERO or total > HUNDRED:
            raise ValueError("target_weights 权重总和必须在 (0, 100] 之间")
        for sym, w in self.target_weights.items():
            if w < ZERO:
                raise ValueError(f"{sym} 权重不能为负")
        return self


class MultiAssetRebalanceStrategy(BaseStrategy[RebalanceParams]):
    """rebalance 多币种组合动态再平衡策略。"""

    params_model = RebalanceParams
    metadata = StrategyMetadata(
        key="rebalance",
        name="多币种动态再平衡",
        category="multi_factor",
        supported_markets=(MarketType.SPOT,),
        risk_level="low",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("all", "ranging", "trending"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh="设定多种核心资产的目标权重比例，按固定时间周期或单资产市值权重偏离度超过阈值时高抛超配币种、低吸低配币种自动恢复目标配置。",
        applicable_market_zh="BTC/ETH/主流公链等多资产配置与板块轮动行情。",
        risk_warning_zh="系统性熊市下组合整体净值仍会随现货资产下跌，需留存一定稳定币比例缓冲。",
        capital_advice_zh="建议资金 ≥ 500 USDT，单资产目标分配金额建议不低于 100 USDT。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "conservative",
            "strategy_params": RebalanceParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | RebalanceParams | None = None) -> None:
        super().__init__(params)
        self._bar_count = 0
        self._last_prices: dict[str, Decimal] = {}

    async def on_bar(self, event: BarEvent) -> None:
        self._bar_count += 1
        self._last_prices[event.symbol] = event.close
        aux_px = self.ctx.get_auxiliary_data("spot_prices")
        if isinstance(aux_px, dict):
            for k, v in aux_px.items():
                self._last_prices[str(k)] = Decimal(str(v))

        equity = self.ctx.equity_usdt
        if equity <= ZERO:
            return

        is_periodic_due = self._bar_count % self.params.interval_bars == 0
        if self.params.rebalance_mode == "periodic" and not is_periodic_due:
            return

        # 先卖出超配资产，再买入低配资产
        sells: list[tuple[str, Decimal, Decimal]] = []
        buys: list[tuple[str, Decimal, Decimal]] = []

        for sym, target_pct in self.params.target_weights.items():
            px = self._last_prices.get(sym)
            if px is None or px <= ZERO:
                continue
            cur_qty = self.ctx.get_position(sym)
            cur_val = cur_qty * px
            cur_pct = (cur_val / equity) * HUNDRED
            drift = abs(cur_pct - target_pct)
            if (
                self.params.rebalance_mode == "threshold"
                and drift < self.params.drift_threshold_pct
            ):
                continue
            if (
                self.params.rebalance_mode == "hybrid"
                and not is_periodic_due
                and drift < self.params.drift_threshold_pct
            ):
                continue

            target_val = (equity * target_pct) / HUNDRED
            diff_val = target_val - cur_val
            if abs(diff_val) < self.params.min_rebalance_usdt:
                continue
            qty = _step_down(abs(diff_val) / px, self.params.qty_step)
            if qty <= ZERO:
                continue
            if diff_val < ZERO and cur_qty > ZERO:
                sells.append((sym, min(cur_qty, qty), px))
            elif diff_val > ZERO:
                buys.append((sym, qty, px))

        for sym, qty, px in sells:
            await self.ctx.submit_order(
                symbol=sym,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                reduce_only=True,
            )
        for sym, qty, px in buys:
            await self.ctx.submit_order(
                symbol=sym,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=px * Decimal("0.75"),
            )


# ======================================================================
# 10. tv_signal TradingView Webhook 信号执行（独立 URL + 签名校验）
# ======================================================================
def generate_tv_webhook_credentials(
    bot_id: str, *, base_path: str = "/api/v1/webhooks/tv"
) -> dict[str, str]:
    """为每个机器人生成独立的 TradingView Webhook URL、webhook_id 与 HMAC 签名密钥。"""
    webhook_id = secrets.token_urlsafe(12)
    webhook_secret = secrets.token_hex(24)
    return {
        "webhook_id": webhook_id,
        "webhook_secret": webhook_secret,
        "webhook_url": f"{base_path.rstrip('/')}/{bot_id}/{webhook_id}",
    }


def sign_tv_webhook_payload(payload_bytes: bytes, secret: str) -> str:
    """计算 TradingView Webhook 请求体 HMAC-SHA256 签名。"""
    return hmac.new(secret.encode(), payload_bytes, hashlib.sha256).hexdigest()


def verify_tv_webhook_signature(payload_bytes: bytes, signature: str | None, secret: str) -> bool:
    """恒定时间验证 TradingView Webhook 签名，防伪造信号下单。"""
    if not signature or not secret:
        return False
    cleaned = signature.strip().removeprefix("sha256=")
    expected = sign_tv_webhook_payload(payload_bytes, secret)
    return hmac.compare_digest(cleaned.lower(), expected.lower())


class TvSignalParams(BaseModel):
    """TradingView Webhook 信号执行策略参数 Schema。"""

    webhook_id: str = Field(default="", description="机器人独立 Webhook ID（系统自动生成）")
    order_size_pct: Decimal = Field(
        default=Decimal("10"), ge=Decimal("1"), le=Decimal("100"), description="每次信号开仓权益%"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("3"), ge=Decimal("0.3"), le=Decimal("30"), description="默认风控止损%"
    )
    min_confidence: Decimal = Field(
        default=Decimal("0.5"), ge=ZERO, le=ONE, description="最低采纳信号置信度"
    )
    allow_short: bool = Field(default=True, description="是否响应卖出做空信号")
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")


class TradingViewSignalStrategy(BaseStrategy[TvSignalParams]):
    """tv_signal TradingView Webhook 信号执行策略（严格经过 Lynx Shield 终审）。"""

    params_model = TvSignalParams
    metadata = StrategyMetadata(
        key="tv_signal",
        name="TradingView Webhook 信号执行",
        category="multi_factor",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("200"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "为每个机器人生成专属 Webhook URL 与独立 HMAC-SHA256 签名密钥，"
            "验证来自 TradingView 警报的买卖平仓信号并经 Lynx Shield 审核后毫秒级执行。"
        ),
        applicable_market_zh="全市场通用（由用户在 TradingView 自定义 Pine Script 指标发出报警）。",
        risk_warning_zh=(
            "严禁泄露 Webhook URL 与密钥；"
            "若信号频繁反向刷单，Lynx Shield 防对敲与单日交易次数规则将自动拦截。"
        ),
        capital_advice_zh="建议资金 ≥ 300 USDT。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "steady",
            "strategy_params": TvSignalParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: dict[str, Any] | TvSignalParams | None = None) -> None:
        super().__init__(params)
        self._last_close: dict[str, Decimal] = {}

    async def on_bar(self, event: BarEvent) -> None:
        self._last_close[event.symbol] = event.close
        # 回测或无外部信号时的平滑信号检查支持
        aux_sig = self.ctx.get_auxiliary_data("tv_signal_event")
        if isinstance(aux_sig, AISignalEvent):
            self.ctx.set_auxiliary_data("tv_signal_event", None)
            await self.on_ai_signal(aux_sig)

    async def on_ai_signal(self, event: AISignalEvent) -> None:
        if event.confidence < self.params.min_confidence:
            return
        px = self._last_close.get(event.symbol)
        if px is None:
            tk = self.ctx.get_tick(event.symbol)
            px = tk.last if tk is not None else ZERO
        if px <= ZERO:
            return

        action = event.suggested_action.lower().strip()
        pos = self.ctx.get_position(event.symbol)
        if action in {"close", "exit", "flat"}:
            await self.ctx.close_position(event.symbol)
            return

        alloc = (self.ctx.equity_usdt * self.params.order_size_pct) / HUNDRED
        qty = _step_down(alloc / px, self.params.qty_step)
        if qty <= ZERO:
            return

        if action in {"buy", "long"}:
            if pos < ZERO:
                await self.ctx.close_position(event.symbol)
            if pos <= ZERO:
                sl = px * (ONE - (self.params.stop_loss_pct / HUNDRED))
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    stop_loss_price=sl,
                )
        elif action in {"sell", "short"}:
            if pos > ZERO:
                await self.ctx.close_position(event.symbol)
            if pos >= ZERO and self.params.allow_short and self.ctx.market_type != MarketType.SPOT:
                sl = px * (ONE + (self.params.stop_loss_pct / HUNDRED))
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    stop_loss_price=sl,
                )
