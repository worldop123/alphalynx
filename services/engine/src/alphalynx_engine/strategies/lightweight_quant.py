"""AlphaLynx 自研轻量实时量化因子模型策略（lightweight_quant_alpha）。

优先加载 **DeepSeek-MoE 8 大全球交易员流派多专家模型（lightquant_v2_moe.pt）**，
若未训练 v2 权重则自动回退至 **v1 Ridge+Logistic 轻量模型**，在本地执行亚毫秒推理
并随 K 线实时收盘进行在线 NLMS 增量自适应，零外部大模型 Token 消耗。
"""

from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ZERO
from pydantic import BaseModel, Field

from alphalynx_engine.core.events import BarEvent, TickEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata
from alphalynx_engine.quant.lightweight_model import (
    LightQuantModel,
    LightQuantPrediction,
    extract_causal_features,
    load_or_default_model,
)
from alphalynx_engine.quant.moe_model import (
    MoEQuantPrediction,
    MoEQuantRuntime,
    compute_effective_gate,
    extract_runtime_moe_features,
    load_moe_runtime_if_exists,
    passes_causal_trend_filter,
)


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


class LightQuantAlphaParams(BaseModel):
    """自研轻量实时量化因子 Alpha 策略参数 Schema。"""

    entry_prob_threshold: Decimal = Field(
        default=Decimal("0.55"),
        ge=Decimal("0.51"),
        le=Decimal("0.85"),
        description="开仓所需方向上涨/下跌概率阈值",
    )
    exit_prob_threshold: Decimal = Field(
        default=Decimal("0.49"),
        ge=Decimal("0.30"),
        le=Decimal("0.55"),
        description="概率反转平仓阈值（低于该值平多，高于 1-阈值平空）",
    )
    min_signal_score: Decimal = Field(
        default=Decimal("12.0"),
        ge=Decimal("2.0"),
        le=Decimal("80.0"),
        description="最小绝对信号强度门槛（0-100）",
    )
    position_pct: Decimal = Field(
        default=Decimal("24.0"),
        ge=Decimal("2.0"),
        le=Decimal("100.0"),
        description="单次开仓权益占比%",
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("3.5"),
        ge=Decimal("0.5"),
        le=Decimal("20.0"),
        description="强制硬止损百分比%",
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("9.0"),
        ge=Decimal("1.0"),
        le=Decimal("60.0"),
        description="移动/目标止盈百分比%",
    )
    min_hold_bars: int = Field(
        default=2,
        ge=0,
        le=24,
        description="概率反转平仓前最短持仓 K 线根数（抑制高频来回磨手续费）",
    )
    cooldown_bars: int = Field(
        default=1,
        ge=0,
        le=12,
        description="平仓或止损后最少等待的冷却 K 线根数",
    )
    min_expected_edge_bps: Decimal = Field(
        default=Decimal("15.0"),
        ge=ZERO,
        le=Decimal("200.0"),
        description="开仓最低预期收益优势 (bps)",
    )
    allow_short: bool = Field(
        default=True,
        description="合约市场信号转空时是否允许反向做空",
    )
    online_learning: bool = Field(
        default=True,
        description="是否启用 K 线收盘实时在线增量微调（NLMS）",
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")


class LightQuantAlphaStrategy(BaseStrategy[LightQuantAlphaParams]):
    """lightweight_quant_alpha 自研轻量实时量化模型策略（支持 v2 MoE 多流派路由 + v1 回退）。"""

    params_model = LightQuantAlphaParams
    metadata = StrategyMetadata(
        key="lightweight_quant_alpha",
        name="灵犀 DeepSeek-MoE 轻量实时量化模型",
        category="ai_driven",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("50"),
        suitable_regimes=("trending", "ranging", "high_volatility", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "内置 DeepSeek-MoE 门控架构的 8 大全球交易员流派专家（趋势动量、均值插针猎手、"
            "网格做市、资金费率跨所套利、订单流鲸鱼、期权隐波凸性、宏观情绪逆向、防御风控），"
            "综合 24 维全球多所量价与衍生品宏观因子亚毫秒本地推理，并按已结算收益实时在线增量微调。"
        ),
        applicable_market_zh="全天候 15m/1h 多行情自适应，适合高频、套利或小资金全市场智能切换。",
        risk_warning_zh=(
            "任何量化模型在极端黑天鹅与流动性枯竭下均存在失效风险；已强制挂载硬止损与 Lynx Shield 风控审查，"
            "历史样本外验证不构成未来收益承诺。"
        ),
        capital_advice_zh="50 USDT 起即可运行，推荐在稳健/均衡/激进模式按 15%-30% 仓位比例配置。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 90,
            "initial_capital_usdt": "10000",
            "trading_mode": "aggressive",
            "strategy_params": LightQuantAlphaParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: LightQuantAlphaParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._moe_runtime: MoEQuantRuntime | None = load_moe_runtime_if_exists()
        self._v1_model: LightQuantModel = load_or_default_model()
        self._prev_features_by_symbol: dict[str, tuple[str, Any, float, float, int]] = {}
        self._hold_bars_by_symbol: dict[str, int] = {}
        self._bar_count_by_symbol: dict[str, int] = {}
        self._cooldown_until_bar: dict[str, int] = {}
        self._entry_ts_ms_by_symbol: dict[str, int] = {}
        self.last_prediction_by_symbol: dict[str, LightQuantPrediction | MoEQuantPrediction] = {}

    def reload_moe_model(self) -> bool:
        """热重载最新晋级的私有 DeepSeek-MoE 模型权重。"""
        fresh = load_moe_runtime_if_exists()
        if fresh is None:
            return False
        self._moe_runtime = fresh
        return True

    async def on_tick(self, event: TickEvent) -> None:
        pos = self.ctx.get_position(event.symbol)
        entry_price = self.ctx.get_avg_entry_price(event.symbol)
        if pos == ZERO or entry_price <= ZERO or event.last <= ZERO:
            return
        opened_ms = self._entry_ts_ms_by_symbol.get(event.symbol, 0)
        if event.ts_ms > 0 and opened_ms > 0 and (event.ts_ms - opened_ms) < 5000:
            return
        sl_ratio = self.params.stop_loss_pct / HUNDRED
        tp_ratio = self.params.take_profit_pct / HUNDRED
        pnl_pct = (
            (event.last - entry_price) / entry_price
            if pos > ZERO
            else (entry_price - event.last) / entry_price
        )
        if pnl_pct <= -sl_ratio or pnl_pct >= tp_ratio:
            await self.ctx.close_position(event.symbol)
            self._hold_bars_by_symbol[event.symbol] = 0
            self._cooldown_until_bar[event.symbol] = (
                self._bar_count_by_symbol.get(event.symbol, 0) + self.params.cooldown_bars
            )

    async def on_bar(self, event: BarEvent) -> None:
        bar_idx = self._bar_count_by_symbol.get(event.symbol, 0) + 1
        self._bar_count_by_symbol[event.symbol] = bar_idx
        history = self.ctx.get_klines(event.symbol, limit=120)
        if len(history) < 25:
            return

        opens = [float(b.open) for b in history]
        highs = [float(b.high) for b in history]
        lows = [float(b.low) for b in history]
        closes = [float(b.close) for b in history]
        volumes = [float(b.volume) for b in history]
        cur_close = float(event.close)

        use_moe = self._moe_runtime is not None and len(history) >= 65
        if use_moe:
            feats, vols = extract_runtime_moe_features(
                self.ctx,
                event.symbol,
                opens=opens,
                highs=highs,
                lows=lows,
                closes=closes,
                volumes=volumes,
            )
            engine_tag = "v2_moe"
        else:
            feats, vols = extract_causal_features(
                opens=opens,
                highs=highs,
                lows=lows,
                closes=closes,
                volumes=volumes,
            )
            engine_tag = "v1_ridge"

        cur_x = feats[-1]
        cur_vol = float(vols[-1])

        prev_state = self._prev_features_by_symbol.get(event.symbol)
        if event.is_closed and self.params.online_learning and prev_state is not None:
            prev_tag, prev_x, prev_close, prev_vol, prev_ts = prev_state
            if prev_close > 0 and prev_tag == engine_tag and event.open_time_ms > prev_ts:
                realized_ret = (cur_close / prev_close) - 1.0
                realized_z = realized_ret / max(prev_vol, 0.0006)
                if use_moe and self._moe_runtime is not None:
                    self._moe_runtime.online_update(prev_x, realized_z)
                else:
                    self._v1_model.online_update(prev_x, realized_z)

        if event.is_closed:
            self._prev_features_by_symbol[event.symbol] = (
                engine_tag,
                cur_x,
                cur_close,
                cur_vol,
                event.open_time_ms,
            )
        pred: LightQuantPrediction | MoEQuantPrediction = (
            self._moe_runtime.predict(cur_x, vol_est=cur_vol)
            if (use_moe and self._moe_runtime is not None)
            else self._v1_model.predict(cur_x, vol_est=cur_vol)
        )
        self.last_prediction_by_symbol[event.symbol] = pred

        pos = self.ctx.get_position(event.symbol)
        entry_price = self.ctx.get_avg_entry_price(event.symbol)
        sl_ratio = self.params.stop_loss_pct / HUNDRED
        tp_ratio = self.params.take_profit_pct / HUNDRED

        if pos > ZERO and entry_price > ZERO:
            pnl_pct = (event.close - entry_price) / entry_price
            if pnl_pct <= -sl_ratio or pnl_pct >= tp_ratio:
                await self.ctx.close_position(event.symbol)
                self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                return
        elif pos < ZERO and entry_price > ZERO:
            pnl_pct = (entry_price - event.close) / entry_price
            if pnl_pct <= -sl_ratio or pnl_pct >= tp_ratio:
                await self.ctx.close_position(event.symbol)
                self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                return

        distilled_guards = (
            dict(self._moe_runtime.report.get("distilled_guards") or {})
            if self._moe_runtime is not None and isinstance(self._moe_runtime.report, dict)
            else {}
        )
        entry_p, min_score, min_edge_bps = compute_effective_gate(
            entry_prob_threshold=float(self.params.entry_prob_threshold),
            min_signal_score=float(self.params.min_signal_score),
            min_expected_edge_bps=float(self.params.min_expected_edge_bps),
            distilled_guards=distilled_guards,
        )
        eff_min_hold = max(
            self.params.min_hold_bars,
            int(distilled_guards.get("recommended_min_hold_bars") or 0),
        )
        exit_p = float(self.params.exit_prob_threshold)
        can_short = self.params.allow_short and self.ctx.market_type != MarketType.SPOT

        if pos != ZERO:
            held = self._hold_bars_by_symbol.get(event.symbol, 0) + 1
            self._hold_bars_by_symbol[event.symbol] = held
            if held >= eff_min_hold:
                if pos > ZERO and (pred.prob_up <= exit_p and pred.signal_score <= -min_score * 0.5):
                    await self.ctx.close_position(event.symbol)
                    self._hold_bars_by_symbol[event.symbol] = 0
                    self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                    return
                elif pos < ZERO and (pred.prob_up >= (1.0 - exit_p) and pred.signal_score >= min_score * 0.5):
                    await self.ctx.close_position(event.symbol)
                    self._hold_bars_by_symbol[event.symbol] = 0
                    self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                    return

        if pos != ZERO:
            return
        if bar_idx <= self._cooldown_until_bar.get(event.symbol, -1):
            return
        if abs(pred.expected_return_bps) < min_edge_bps:
            return

        alloc_usdt = self.ctx.equity_usdt * self.params.position_pct / HUNDRED
        if alloc_usdt < Decimal("6.0"):
            return
        qty = _step_down(
            alloc_usdt / event.close,
            self.params.qty_step,
        )
        if qty <= ZERO:
            return

        if pred.regime == "high_volatility":
            qty = _step_down(qty * Decimal("0.5"), self.params.qty_step)
            if qty <= ZERO:
                return

        meta = {
            "model": getattr(pred, "model_version", self._v1_model.version),
            "prob_up": pred.prob_up,
            "signal_score": pred.signal_score,
            "regime": pred.regime,
        }
        if isinstance(pred, MoEQuantPrediction):
            meta["top_expert"] = pred.expert_weights[0]["code"] if pred.expert_weights else ""
            meta["recommended_strategies"] = pred.recommended_strategies

        if (
            pred.prob_up >= entry_p
            and pred.signal_score >= min_score
            and passes_causal_trend_filter(closes, is_long=True)
        ):
            tp_px = (event.close * (Decimal("1") + tp_ratio)).quantize(Decimal("0.0001"))
            self._hold_bars_by_symbol[event.symbol] = 0
            self._entry_ts_ms_by_symbol[event.symbol] = int(event.open_time_ms)
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                stop_loss_price=event.close * (Decimal("1") - sl_ratio),
                metadata={**meta, "take_profit_price": str(tp_px)},
            )
        elif (
            can_short
            and pred.prob_up <= (1.0 - entry_p)
            and pred.signal_score <= -min_score
            and passes_causal_trend_filter(closes, is_long=False)
        ):
            tp_px = (event.close * (Decimal("1") - tp_ratio)).quantize(Decimal("0.0001"))
            self._hold_bars_by_symbol[event.symbol] = 0
            self._entry_ts_ms_by_symbol[event.symbol] = int(event.open_time_ms)
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                stop_loss_price=event.close * (Decimal("1") + sl_ratio),
                metadata={**meta, "take_profit_price": str(tp_px)},
            )
