"""内置策略库 3.0 — 第一批均衡类 9 个高阶策略（L2 / L3）。

包含策略：
9.  multi_asset_trend: 多币种 CTA 趋势组合（按 ATR 波动率倒数风险平价分仓）
10. cross_sectional_momentum: 横截面动量（多强空弱）
11. vol_target_overlay: 波动率目标仓位叠加器
12. pairs_trading: 统计套利配对交易（协整检验 + Z-Score 回归）
13. funding_mean_reversion: 资金费率极值均值回归
14. session_seasonality: 交易时段与周末效应策略（UTC 时段门控）
15. option_iron_condor: 期权铁鹰策略（封顶最大亏损赚 Theta）
16. option_volatility_arb: 期权波动率套利（VRP 与 25D Skew 切换）
17. weekend_low_vol_grid: 周末低波专属网格（周一美股开盘前自动收网）
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO, from_utc_ms
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import BarEvent, FundingEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata

_DAYS_PER_YEAR = Decimal("365")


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
# 9. multi_asset_trend 多币种 CTA 趋势组合
# ======================================================================
class MultiAssetTrendParams(BaseModel):
    """多币种 CTA 趋势组合参数（追踪多币并按波动率倒数分配单币等风险预算）。"""

    universe_max_assets: int = Field(default=30, ge=1, le=50, description="最多同时跟踪交易币种数")
    fast_ema_key: str = Field(default="ema_12", description="快线指标键名")
    slow_ema_key: str = Field(default="ema_26", description="慢线指标键名")
    atr_key: str = Field(default="atr_14", description="ATR 波动率指标键名")
    risk_budget_per_asset_pct: Decimal = Field(
        default=Decimal("0.5"),
        ge=Decimal("0.1"),
        le=Decimal("3"),
        description="单币每日目标风险预算%",
    )
    max_single_weight_pct: Decimal = Field(
        default=Decimal("15"), ge=Decimal("2"), le=Decimal("100"), description="单币最高仓位权重%"
    )
    atr_stop_mult: Decimal = Field(
        default=Decimal("2.5"), ge=Decimal("1"), le=Decimal("6"), description="ATR 止损倍数"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="数量步长")


class MultiAssetTrendStrategy(BaseStrategy[MultiAssetTrendParams]):
    """multi_asset_trend：多币种趋势跟踪 + ATR 倒数波动率平价分配。"""

    params_model = MultiAssetTrendParams
    metadata = StrategyMetadata(
        key="multi_asset_trend",
        name="多币种 CTA 趋势组合",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("1000"),
        suitable_regimes=("trending", "high_volatility"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3", "S2"),
        principle_zh=(
            "同时监控 20–50 个高流动性主流与次主流合约，由快慢均线判别各自趋势，"
            "按历史 ATR 百分比的倒数分配名义权重，使高波山寨币与低波主流币贡献同等组合风险。"
        ),
        applicable_market_zh="板块轮动大趋势行情或牛熊转折强单边波段。",
        risk_warning_zh="全市场同步窄幅震荡期多个币种可能同时出现小额趋势止损磨损。",
        capital_advice_zh="建议资金 ≥ 2,000 USDT，保证 10+ 标的都能满足最小名义下单额。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "4h",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        ind = self.ctx.get_indicators(event.symbol)
        fast = _dec(ind.get(self.params.fast_ema_key))
        slow = _dec(ind.get(self.params.slow_ema_key))
        atr = _dec(ind.get(self.params.atr_key), px * Decimal("0.025"))
        if fast <= ZERO or slow <= ZERO or atr <= ZERO:
            return

        pos = self.ctx.get_position(event.symbol)
        atr_pct = atr / px
        raw_weight_pct = min(
            self.params.max_single_weight_pct,
            (self.params.risk_budget_per_asset_pct / max(atr_pct, Decimal("0.002"))),
        )
        target_notional = self.ctx.equity_usdt * (raw_weight_pct / HUNDRED)
        target_qty = _step_down(target_notional / px, self.params.qty_step)
        if target_qty <= ZERO:
            return

        if fast > slow and pos <= ZERO:
            if pos < ZERO:
                await self.ctx.close_position(event.symbol)
            sl = max(Decimal("0.01"), px - atr * self.params.atr_stop_mult).quantize(
                Decimal("0.01")
            )
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=target_qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"cta_weight_pct": str(raw_weight_pct.quantize(Decimal("0.01")))},
            )
        elif fast < slow and pos > ZERO:
            await self.ctx.close_position(event.symbol)


# ======================================================================
# 10. cross_sectional_momentum 横截面动量
# ======================================================================
class CrossSectionalMomentumParams(BaseModel):
    """横截面动量多强空弱参数（做多领涨 Top N + 做空领跌 Bottom N）。"""

    lookback_bars: int = Field(default=24, ge=3, le=360, description="横截面动量回望周期")
    top_n: int = Field(default=3, ge=1, le=15, description="做多最强币种数量")
    bottom_n: int = Field(default=3, ge=0, le=15, description="做空最弱币种数量（0 为纯多偏置）")
    net_long_bias_pct: Decimal = Field(
        default=Decimal("0"), ge=Decimal("0"), le=Decimal("40"), description="净多头偏向比例%"
    )
    rebalance_bars: int = Field(default=12, ge=1, le=168, description="调仓周期（K线数）")
    leg_notional_usdt: Decimal = Field(
        default=Decimal("500"), gt=ZERO, description="单币目标名义额"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")


class CrossSectionalMomentumStrategy(BaseStrategy[CrossSectionalMomentumParams]):
    """cross_sectional_momentum：强者恒强横截面选币多空轮动。"""

    params_model = CrossSectionalMomentumParams
    metadata = StrategyMetadata(
        key="cross_sectional_momentum",
        name="横截面动量多强空弱",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="medium",
        min_capital_usdt=Decimal("800"),
        suitable_regimes=("trending", "high_volatility"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3", "S2"),
        principle_zh=(
            "定期统计候选池过去 N 期涨跌幅横截面排名，做多动量最强的 Top N 领涨币，"
            "同时等市值（或保留微偏多敞口）做空 Bottom N 滞涨弱势币，捕捉币种间强弱分化超额收益。"
        ),
        applicable_market_zh="山寨币板块分化明显、主线叙事持续领涨的结构性行情。",
        risk_warning_zh="极端情绪踩踏引发前期领跌弱势币大幅逼空反弹、领涨币补跌时多空两边同时回撤（动量崩盘）。",
        capital_advice_zh="建议资金 ≥ 1,000 USDT 并分散在 ≥ 6 个独立流动性板块。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "4h",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._bar_counter = 0

    async def on_bar(self, event: BarEvent) -> None:
        self._bar_counter += 1
        if self._bar_counter % self.params.rebalance_bars != 0:
            return
        board = self.ctx.get_auxiliary_data("cross_sectional_returns")
        if not isinstance(board, list) or len(board) < max(2, self.params.top_n):
            return

        ranked = sorted(board, key=lambda x: _dec(x.get("return_pct")), reverse=True)
        longs = ranked[: self.params.top_n]
        shorts = ranked[-self.params.bottom_n :] if self.params.bottom_n > 0 else []

        long_syms = {str(x["symbol"]) for x in longs}
        short_syms = {str(x["symbol"]) for x in shorts if str(x["symbol"]) not in long_syms}
        target_syms = long_syms | short_syms

        for sym in list(self.ctx.get_all_positions().keys()):
            if sym not in target_syms:
                await self.ctx.close_position(sym)

        long_scale = ONE + self.params.net_long_bias_pct / HUNDRED
        for item in longs:
            sym = str(item["symbol"])
            px = _dec(item.get("price"), event.close)
            if px <= ZERO or self.ctx.get_position(sym) > ZERO:
                continue
            qty = _step_down(
                (self.params.leg_notional_usdt * long_scale) / px, self.params.qty_step
            )
            if qty > ZERO:
                await self.ctx.submit_order(
                    symbol=sym,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    stop_loss_price=(px * Decimal("0.88")).quantize(Decimal("0.01")),
                    metadata={"rank_bucket": "top_momentum", "ret": str(item.get("return_pct"))},
                )

        for item in shorts:
            sym = str(item["symbol"])
            if sym not in short_syms or self.ctx.get_position(sym) < ZERO:
                continue
            px = _dec(item.get("price"), event.close)
            if px <= ZERO:
                continue
            qty = _step_down(self.params.leg_notional_usdt / px, self.params.qty_step)
            if qty > ZERO:
                await self.ctx.submit_order(
                    symbol=sym,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=px,
                    stop_loss_price=(px * Decimal("1.12")).quantize(Decimal("0.01")),
                    metadata={"rank_bucket": "bottom_momentum", "ret": str(item.get("return_pct"))},
                )


# ======================================================================
# 11. vol_target_overlay 波动率目标仓位叠加器
# ======================================================================
class VolTargetOverlayParams(BaseModel):
    """波动率目标仓位管理叠加器参数（高波降仓 / 低波加仓维持恒定波动）。"""

    target_annual_vol_pct: Decimal = Field(
        default=Decimal("25"), ge=Decimal("5"), le=Decimal("100"), description="组合目标年化波动率%"
    )
    min_scale: Decimal = Field(
        default=Decimal("0.25"), ge=Decimal("0.1"), description="最小仓位倍数"
    )
    max_scale: Decimal = Field(
        default=Decimal("2.0"), le=Decimal("3.0"), description="最大仓位倍数"
    )
    deadband_pct: Decimal = Field(
        default=Decimal("10"),
        ge=Decimal("1"),
        le=Decimal("50"),
        description="偏离度低于该百分比不调仓",
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")


class VolTargetOverlayStrategy(BaseStrategy[VolTargetOverlayParams]):
    """vol_target_overlay：根据实测年化波动率实时缩放风险敞口。"""

    params_model = VolTargetOverlayParams
    metadata = StrategyMetadata(
        key="vol_target_overlay",
        name="波动率目标动态仓位",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3", "S1", "S2"),
        principle_zh=(
            "计算标的近期年化实现波动率 RV，按照 target_vol / realized_vol 动态调整净持仓名义倍比："
            "市场恐慌暴涨暴跌时主动大幅降仓压缩回撤，平静期温和加仓防止收益踏空。"
        ),
        applicable_market_zh="全天候核心底仓保护或挂载作为高阶组合风险平价总开关。",
        risk_warning_zh="若波动率骤升出现流动性跳空，减仓成交滑点可能放大瞬时偏离。",
        capital_advice_zh="建议配合主趋势仓位使用，资金 ≥ 500 USDT。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._closes: list[Decimal] = []
        self._current_scale: Decimal = ONE

    async def on_bar(self, event: BarEvent) -> None:
        px = event.close
        if px <= ZERO:
            return
        self._closes.append(px)
        if len(self._closes) > 30:
            self._closes.pop(0)

        ext_rv = _dec(self.ctx.get_auxiliary_data("realized_vol_pct"))
        if ext_rv > ZERO:
            rv_pct = ext_rv
        elif len(self._closes) >= 10:
            rets = [
                (self._closes[i] - self._closes[i - 1]) / self._closes[i - 1]
                for i in range(1, len(self._closes))
                if self._closes[i - 1] > ZERO
            ]
            if not rets:
                return
            mean_r = sum(rets, ZERO) / Decimal(len(rets))
            var = sum(((r - mean_r) ** 2 for r in rets), ZERO) / Decimal(len(rets))
            rv_pct = (var.sqrt() * Decimal("19.104973") * HUNDRED).quantize(Decimal("0.01"))
        else:
            return

        if rv_pct <= ZERO:
            return
        raw_scale = self.params.target_annual_vol_pct / rv_pct
        target_scale = max(self.params.min_scale, min(self.params.max_scale, raw_scale)).quantize(
            Decimal("0.01")
        )
        diff_pct = (
            abs(target_scale - self._current_scale) / max(self._current_scale, ONE)
        ) * HUNDRED
        if diff_pct < self.params.deadband_pct:
            return

        self._current_scale = target_scale
        base_notional = self.ctx.equity_usdt * Decimal("0.5")
        desired_qty = _step_down((base_notional * target_scale) / px, self.params.qty_step)
        cur_pos = self.ctx.get_position(event.symbol)
        delta_qty = desired_qty - cur_pos
        if delta_qty > self.params.qty_step:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=delta_qty,
                reference_price=px,
                stop_loss_price=(px * Decimal("0.85")).quantize(Decimal("0.01")),
                metadata={"vol_target_scale": str(target_scale), "rv_pct": str(rv_pct)},
            )
        elif delta_qty < -self.params.qty_step and cur_pos > ZERO:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=min(cur_pos, abs(delta_qty)),
                reference_price=px,
                reduce_only=True,
                metadata={"vol_target_scale": str(target_scale), "rv_pct": str(rv_pct)},
            )


# ======================================================================
# 12. pairs_trading 统计套利配对交易
# ======================================================================
class PairsTradingParams(BaseModel):
    """统计套利配对交易参数（基于强相关/协整币对价差 Z-Score 均值回归）。"""

    hedge_symbol: str = Field(default="ETH/USDT:USDT", description="对冲配对标的 B")
    hedge_ratio: Decimal = Field(default=Decimal("1"), gt=ZERO, description="对冲比例系数")
    lookback_bars: int = Field(default=30, ge=10, le=200, description="价差滚动窗口长度")
    entry_z: Decimal = Field(
        default=Decimal("2.0"), ge=Decimal("1.0"), description="入场 Z-Score 绝对值阈值"
    )
    exit_z: Decimal = Field(default=Decimal("0.3"), ge=ZERO, description="回归平仓 Z-Score 绝对值")
    stop_z: Decimal = Field(
        default=Decimal("4.0"), ge=Decimal("2.5"), description="协整发散强制止损 Z-Score"
    )
    max_coint_pvalue: Decimal = Field(
        default=Decimal("0.05"),
        gt=ZERO,
        le=Decimal("0.2"),
        description="允许入场的最大协整 p-value",
    )
    leg_notional_usdt: Decimal = Field(default=Decimal("1000"), gt=ZERO, description="单边名义价值")
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="数量步长")


class PairsTradingStrategy(BaseStrategy[PairsTradingParams]):
    """pairs_trading：BTC/ETH 等协整对冲组合价差均值回归多空配对。"""

    params_model = PairsTradingParams
    metadata = StrategyMetadata(
        key="pairs_trading",
        name="统计套利配对交易",
        category="mean_reversion",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="medium",
        min_capital_usdt=Decimal("800"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3"),
        principle_zh=(
            "筛选历史价格长期协整的高相关性双币（如 ETH/BTC、SOL/AVAX），"
            "构建市场中性多空配对；当对数/比率价差 Z-Score 偏离 2 倍标准差且协整显著时"
            "反向做多/做空价差，回归均值即止盈，若突破 stop_z 表明结构性脱钩立即强制止损。"
        ),
        applicable_market_zh="板块内联动的正常盘整阶段。",
        risk_warning_zh="重大基本面黑天鹅导致两个标的长期协整破裂时，价差可能持续扩大触发 stop_z。",
        capital_advice_zh="建议资金 ≥ 1,000 USDT 并使用全仓统一保证金降低双边穿仓概率。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_start(self) -> None:
        self._spreads: list[Decimal] = []

    async def on_bar(self, event: BarEvent) -> None:
        pair_info = self.ctx.get_auxiliary_data("pair_quote")
        if not isinstance(pair_info, dict):
            return
        px_a = event.close
        px_b = _dec(pair_info.get("hedge_price"))
        pvalue = _dec(pair_info.get("coint_pvalue"), Decimal("0.02"))
        if px_a <= ZERO or px_b <= ZERO:
            return

        spread = px_a / px_b
        self._spreads.append(spread)
        if len(self._spreads) > self.params.lookback_bars:
            self._spreads.pop(0)
        if len(self._spreads) < min(10, self.params.lookback_bars):
            return

        mean_s = sum(self._spreads, ZERO) / Decimal(len(self._spreads))
        var_s = sum(((x - mean_s) ** 2 for x in self._spreads), ZERO) / Decimal(len(self._spreads))
        std_s = var_s.sqrt()
        if std_s <= ZERO:
            return
        z = ((spread - mean_s) / std_s).quantize(Decimal("0.001"))

        pos_a = self.ctx.get_position(event.symbol)
        # 协整失效 / 回归止盈 / 极端发散止损
        if pos_a != ZERO and (
            pvalue > self.params.max_coint_pvalue
            or abs(z) <= self.params.exit_z
            or abs(z) >= self.params.stop_z
        ):
            await self.ctx.close_position(event.symbol)
            await self.ctx.close_position(self.params.hedge_symbol)
            return

        if pos_a == ZERO and pvalue <= self.params.max_coint_pvalue:
            qty_a = _step_down(self.params.leg_notional_usdt / px_a, self.params.qty_step)
            qty_b = _step_down(
                (self.params.leg_notional_usdt * self.params.hedge_ratio) / px_b,
                self.params.qty_step,
            )
            if qty_a <= ZERO or qty_b <= ZERO:
                return
            if z >= self.params.entry_z:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty_a,
                    reference_price=px_a,
                    stop_loss_price=(px_a * Decimal("1.12")).quantize(Decimal("0.01")),
                    metadata={"pairs_z": str(z)},
                )
                await self.ctx.submit_order(
                    symbol=self.params.hedge_symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty_b,
                    reference_price=px_b,
                    stop_loss_price=(px_b * Decimal("0.88")).quantize(Decimal("0.01")),
                    metadata={"pairs_z": str(z)},
                )
            elif z <= -self.params.entry_z:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty_a,
                    reference_price=px_a,
                    stop_loss_price=(px_a * Decimal("0.88")).quantize(Decimal("0.01")),
                    metadata={"pairs_z": str(z)},
                )
                await self.ctx.submit_order(
                    symbol=self.params.hedge_symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=qty_b,
                    reference_price=px_b,
                    stop_loss_price=(px_b * Decimal("1.12")).quantize(Decimal("0.01")),
                    metadata={"pairs_z": str(z)},
                )


# ======================================================================
# 13. funding_mean_reversion 资金费率极值均值回归
# ======================================================================
class FundingMeanReversionParams(BaseModel):
    """资金费率极值逆向均值回归参数（过度拥挤后反向布局 + 严格止损）。"""

    extreme_annual_rate_pct: Decimal = Field(
        default=Decimal("65"), ge=Decimal("20"), description="极端年化资金费率绝对值门槛%"
    )
    normalize_annual_rate_pct: Decimal = Field(
        default=Decimal("15"), ge=ZERO, description="回归正常平仓年化阈值%"
    )
    order_notional_usdt: Decimal = Field(
        default=Decimal("500"), gt=ZERO, description="单笔反手名义额"
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("4.5"), ge=Decimal("1"), le=Decimal("15"), description="单笔严格硬止损%"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="步长")


class FundingMeanReversionStrategy(BaseStrategy[FundingMeanReversionParams]):
    """funding_mean_reversion：费率极度狂热或极度恐慌时的逆拥挤交易。"""

    params_model = FundingMeanReversionParams
    metadata = StrategyMetadata(
        key="funding_mean_reversion",
        name="资金费率极值均值回归",
        category="mean_reversion",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="medium",
        min_capital_usdt=Decimal("400"),
        suitable_regimes=("high_volatility", "ranging"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3"),
        principle_zh=(
            "当永续年化资金费率飙升超过 65%（多头极度拥挤）或跌破 -65%（空头极度拥挤）时，"
            "说明单向杠杆成本已难以为继，轻仓逆向入场并附硬止损；费率回归中性区间时获利平仓。"
        ),
        applicable_market_zh="狂热多头顶部挤压或极端连跌空头回补阶段。",
        risk_warning_zh="极端 FOMO 行情中费率可在高位维持数天，必须设置硬止损防止逆势被连续扫损。",
        capital_advice_zh="建议资金 ≥ 400 USDT，禁止超过 3 倍净杠杆逆势重仓。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "8h",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_funding(self, event: FundingEvent) -> None:
        px = _dec(event.mark_price, ZERO)
        if px <= ZERO:
            return
        ann_pct = event.funding_rate * Decimal("3") * _DAYS_PER_YEAR * HUNDRED
        pos = self.ctx.get_position(event.symbol)

        if pos != ZERO and abs(ann_pct) <= self.params.normalize_annual_rate_pct:
            await self.ctx.close_position(event.symbol)
            return

        if pos != ZERO:
            return
        qty = _step_down(self.params.order_notional_usdt / px, self.params.qty_step)
        if qty <= ZERO:
            return
        if ann_pct >= self.params.extreme_annual_rate_pct:
            sl = (px * (ONE + self.params.stop_loss_pct / HUNDRED)).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"ann_funding_pct": str(ann_pct.quantize(Decimal("0.01")))},
            )
        elif ann_pct <= -self.params.extreme_annual_rate_pct:
            sl = (px * (ONE - self.params.stop_loss_pct / HUNDRED)).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"ann_funding_pct": str(ann_pct.quantize(Decimal("0.01")))},
            )


# ======================================================================
# 14. session_seasonality 交易时段与周末效应策略
# ======================================================================
class SessionSeasonalityParams(BaseModel):
    """基于 UTC 交易时段（亚洲/欧美盘）与星期日历规律的统计效应策略。"""

    entry_hour_utc: int = Field(
        default=13, ge=0, le=23, description="入场 UTC 小时（默认美盘初 13:00）"
    )
    exit_hour_utc: int = Field(default=20, ge=0, le=23, description="平仓 UTC 小时（默认 20:00）")
    side: Literal["buy", "sell"] = Field(default="buy", description="统计优势方向")
    skip_weekends: bool = Field(default=True, description="是否跳过周六日低流动性时段")
    order_notional_usdt: Decimal = Field(default=Decimal("500"), gt=ZERO, description="单笔名义额")
    stop_loss_pct: Decimal = Field(
        default=Decimal("3"), gt=ZERO, le=Decimal("15"), description="固定止损%"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")

    @model_validator(mode="after")
    def _validate_hours(self) -> "SessionSeasonalityParams":
        if self.entry_hour_utc == self.exit_hour_utc:
            raise ValueError("entry_hour_utc 与 exit_hour_utc 不能相同")
        return self


class SessionSeasonalityStrategy(BaseStrategy[SessionSeasonalityParams]):
    """session_seasonality：严格基于 UTC 盘口时段开平仓的时段效应策略。"""

    params_model = SessionSeasonalityParams
    metadata = StrategyMetadata(
        key="session_seasonality",
        name="交易时段与周期效应",
        category="trend",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("300"),
        suitable_regimes=("all",),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3"),
        principle_zh=(
            "利用亚盘整固与欧美机构重叠时段资金流入差异的日内统计规律，"
            "按 UTC 时钟窗口精准开仓并在时段结束自动清仓，隔夜零暴露。"
        ),
        applicable_market_zh="欧美 ETF 资金净流入稳定或宏观流动性规律清晰的阶段。",
        risk_warning_zh="时段统计规律可能受单一突发宏观新闻或节假日效应暂时失效，仍需设置每笔止损。",
        capital_advice_zh="建议资金 ≥ 300 USDT。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        dt: datetime = from_utc_ms(event.open_time_ms).astimezone(UTC)
        px = event.close
        if px <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)
        if dt.hour == self.params.exit_hour_utc and pos != ZERO:
            await self.ctx.close_position(event.symbol)
            return

        if self.params.skip_weekends and dt.weekday() >= 5:
            return

        if dt.hour == self.params.entry_hour_utc and pos == ZERO:
            qty = _step_down(self.params.order_notional_usdt / px, self.params.qty_step)
            if qty <= ZERO:
                return
            is_buy = self.params.side == "buy"
            sl = (
                px * (ONE - self.params.stop_loss_pct / HUNDRED)
                if is_buy
                else px * (ONE + self.params.stop_loss_pct / HUNDRED)
            ).quantize(Decimal("0.01"))
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY if is_buy else OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=px,
                stop_loss_price=sl,
                metadata={"utc_hour": dt.hour, "weekday": dt.weekday()},
            )


# ======================================================================
# 15. option_iron_condor 期权铁鹰策略
# ======================================================================
class OptionIronCondorParams(BaseModel):
    """期权铁鹰（Short Strangle + 远端买腿保护）封顶最大亏损参数。"""

    short_delta: Decimal = Field(
        default=Decimal("0.20"),
        ge=Decimal("0.08"),
        le=Decimal("0.35"),
        description="卖腿目标 Delta",
    )
    wing_delta: Decimal = Field(
        default=Decimal("0.07"),
        ge=Decimal("0.02"),
        le=Decimal("0.20"),
        description="远端保护腿目标 Delta",
    )
    min_dte_days: int = Field(default=5, ge=1, le=30, description="最短到期天数")
    max_dte_days: int = Field(default=21, ge=3, le=60, description="最长到期天数")
    contract_qty: Decimal = Field(default=Decimal("0.1"), gt=ZERO, description="每条腿张数")

    @model_validator(mode="after")
    def _validate_deltas(self) -> "OptionIronCondorParams":
        if self.wing_delta >= self.short_delta:
            raise ValueError("保护腿 wing_delta 必须小于卖出腿 short_delta")
        return self


class OptionIronCondorStrategy(BaseStrategy[OptionIronCondorParams]):
    """option_iron_condor：四腿期权铁鹰组合，严格封顶单轮最大亏损。"""

    params_model = OptionIronCondorParams
    metadata = StrategyMetadata(
        key="option_iron_condor",
        name="期权铁鹰（亏损封顶赚 Theta）",
        category="options",
        supported_markets=(MarketType.OPTION,),
        risk_level="medium",
        min_capital_usdt=Decimal("800"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3"),
        principle_zh=(
            "同时构建牛市看跌价差与熊市看涨价差（卖近端虚值 Put/Call + 买更远端虚值 Put/Call），"
            "利用保护翼将最大亏损严格锁定在「行权间距 - 净权利金」之内，"
            "温和震荡期赚取双边 Theta 时间衰减。"
        ),
        applicable_market_zh="标的价格处于宽幅区间且隐含波动率处于中高位。",
        risk_warning_zh="强单边突破保护腿行权价将录得封顶最大亏损；流动性薄时四腿组合滑点较高。",
        capital_advice_zh="建议资金 ≥ 800 USDT 覆盖全部价差最大保证金要求。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    @staticmethod
    def _pick(
        chain: list[dict[str, Any]], right: str, target_delta: Decimal, min_dte: int, max_dte: int
    ) -> dict[str, Any] | None:
        cands = []
        for item in chain:
            r = str(item.get("option_type") or item.get("right") or "").lower()
            dte = int(item.get("dte_days", 0))
            if r == right and min_dte <= dte <= max_dte:
                d = abs(_dec(item.get("delta")))
                if d > ZERO:
                    cands.append((abs(d - target_delta), item))
        if not cands:
            return None
        cands.sort(key=lambda pair: pair[0])
        return cands[0][1]

    async def on_bar(self, event: BarEvent) -> None:
        _ = event
        chain = self.ctx.get_auxiliary_data("option_chain")
        if not isinstance(chain, list) or len(chain) < 4:
            return
        if self.ctx.get_all_positions():
            return

        sc = self._pick(
            chain,
            "call",
            self.params.short_delta,
            self.params.min_dte_days,
            self.params.max_dte_days,
        )
        lc = self._pick(
            chain,
            "call",
            self.params.wing_delta,
            self.params.min_dte_days,
            self.params.max_dte_days,
        )
        sp = self._pick(
            chain,
            "put",
            self.params.short_delta,
            self.params.min_dte_days,
            self.params.max_dte_days,
        )
        lp = self._pick(
            chain, "put", self.params.wing_delta, self.params.min_dte_days, self.params.max_dte_days
        )
        if not (sc and lc and sp and lp):
            return
        if _dec(lc.get("strike")) <= _dec(sc.get("strike")) or _dec(lp.get("strike")) >= _dec(
            sp.get("strike")
        ):
            return

        legs = [
            (sc, OrderSide.SELL, "short_call"),
            (lc, OrderSide.BUY, "long_call_wing"),
            (sp, OrderSide.SELL, "short_put"),
            (lp, OrderSide.BUY, "long_put_wing"),
        ]
        for leg, side, role in legs:
            px = _dec(leg.get("mark_price"), Decimal("0.01"))
            if px <= ZERO:
                continue
            await self.ctx.submit_order(
                symbol=str(leg["symbol"]),
                side=side,
                order_type=OrderType.LIMIT,
                quantity=self.params.contract_qty,
                price=px,
                reference_price=px,
                stop_loss_price=(px * Decimal("4")).quantize(Decimal("0.0001"))
                if side == OrderSide.SELL
                else None,
                market_type_override=MarketType.OPTION,
                metadata={"condor_leg": role},
            )


# ======================================================================
# 16. option_volatility_arb 期权波动率套利
# ======================================================================
class OptionVolatilityArbParams(BaseModel):
    """期权波动率套利（基于 VRP = IV - RV 与 25D Skew 切换买波/卖波）。"""

    sell_vol_vrp_threshold_pct: Decimal = Field(
        default=Decimal("8"), gt=ZERO, description="IV 显著高估于 RV 多少百分点时卖波"
    )
    buy_vol_vrp_threshold_pct: Decimal = Field(
        default=Decimal("-4"), lt=ZERO, description="IV 低于 RV 多少百分点时买波"
    )
    min_dte_days: int = Field(default=5, ge=1, le=30, description="最短到期天数")
    max_dte_days: int = Field(default=30, ge=3, le=90, description="最长到期天数")
    contract_qty: Decimal = Field(default=Decimal("0.1"), gt=ZERO, description="单边期权张数")


class OptionVolatilityArbStrategy(BaseStrategy[OptionVolatilityArbParams]):
    """option_volatility_arb：根据波动率风险溢价（VRP）自动切换买跨或卖跨套利。"""

    params_model = OptionVolatilityArbParams
    metadata = StrategyMetadata(
        key="option_volatility_arb",
        name="期权波动率 VRP 套利",
        category="options",
        supported_markets=(MarketType.OPTION, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("1000"),
        suitable_regimes=("high_volatility", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L2", "L3"),
        principle_zh=(
            "跟踪期权隐含波动率（IV）与实际实现波动率（RV）的差值 VRP 及 25D Skew："
            "当 VRP 显著正溢价说明期权偏贵，卖出近 ATM 跨式收割波动率均值回归；"
            "当 VRP 为负说明期权低估潜在突破动能，转为买入跨式等待大波动爆发。"
        ),
        applicable_market_zh="重大事件前高 IV 溢价期或历史波动极度收缩后的变盘前夕。",
        risk_warning_zh="卖跨做空 Gamma 面临极端黑天鹅单向爆拉/暴跌风险，务必及时对冲 Delta。",
        capital_advice_zh="建议资金 ≥ 1,000 USDT，并结合永续对冲保持组合近 Delta 中性。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1d",
            "lookback_days": 730,
            "initial_capital": "10000",
        },
    )

    async def on_bar(self, event: BarEvent) -> None:
        _ = event
        vol_metrics = self.ctx.get_auxiliary_data("option_vol_metrics")
        chain = self.ctx.get_auxiliary_data("option_chain")
        if not isinstance(vol_metrics, dict) or not isinstance(chain, list) or not chain:
            return
        if self.ctx.get_all_positions():
            return

        iv = _dec(vol_metrics.get("iv_pct"))
        rv = _dec(vol_metrics.get("rv_pct"))
        vrp = iv - rv
        if vrp >= self.params.sell_vol_vrp_threshold_pct:
            side = OrderSide.SELL
            regime = "short_vrp"
        elif vrp <= self.params.buy_vol_vrp_threshold_pct:
            side = OrderSide.BUY
            regime = "long_vrp"
        else:
            return

        atm_call = None
        atm_put = None
        best_c = Decimal("99")
        best_p = Decimal("99")
        for item in chain:
            dte = int(item.get("dte_days", 0))
            if dte < self.params.min_dte_days or dte > self.params.max_dte_days:
                continue
            r = str(item.get("option_type") or item.get("right") or "").lower()
            d = abs(_dec(item.get("delta")))
            diff = abs(d - Decimal("0.50"))
            if r == "call" and diff < best_c:
                best_c, atm_call = diff, item
            elif r == "put" and diff < best_p:
                best_p, atm_put = diff, item

        for leg in (atm_call, atm_put):
            if leg is None:
                continue
            px = _dec(leg.get("mark_price"), Decimal("0.01"))
            if px <= ZERO:
                continue
            await self.ctx.submit_order(
                symbol=str(leg["symbol"]),
                side=side,
                order_type=OrderType.LIMIT,
                quantity=self.params.contract_qty,
                price=px,
                reference_price=px,
                stop_loss_price=(px * Decimal("3")).quantize(Decimal("0.0001"))
                if side == OrderSide.SELL
                else None,
                market_type_override=MarketType.OPTION,
                metadata={"vrp": str(vrp), "regime": regime},
            )


# ======================================================================
# 17. weekend_low_vol_grid 周末低波专属网格
# ======================================================================
class WeekendLowVolGridParams(BaseModel):
    """周末低波动网格参数（周五夜间启动、周日美股期货开盘前强行收网）。"""

    band_width_pct: Decimal = Field(
        default=Decimal("4"),
        ge=Decimal("1"),
        le=Decimal("20"),
        description="围绕周五收盘中心上下网格宽度%",
    )
    grid_count: int = Field(default=8, ge=2, le=40, description="网格切分数")
    order_qty: Decimal = Field(default=Decimal("0.002"), gt=ZERO, description="单格下单量")
    start_friday_utc_hour: int = Field(default=21, ge=12, le=23, description="周五启网 UTC 小时")
    close_sunday_utc_hour: int = Field(
        default=22, ge=12, le=23, description="周日强制清仓收网 UTC 小时"
    )


class WeekendLowVolGridStrategy(BaseStrategy[WeekendLowVolGridParams]):
    """weekend_low_vol_grid：利用机构休市期间窄幅低波做网格，周一开盘前自动退场。"""

    params_model = WeekendLowVolGridParams
    metadata = StrategyMetadata(
        key="weekend_low_vol_grid",
        name="周末低波专属网格",
        category="grid",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("300"),
        suitable_regimes=("low_volatility", "ranging"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        allowed_earn_tiers=("L1", "L2", "L3"),
        principle_zh=(
            "欧美现货 ETF 与 CME 期货周末休市期间主流币波动率普遍收敛。"
            "每周五晚间以锚定中心自动张开窄幅高周转网格，在周日夜间期货开盘前自动收网平仓，"
            "避免遭遇周一早盘缺口（CME Gap）单边冲击。"
        ),
        applicable_market_zh="传统周末清淡震荡期。",
        risk_warning_zh="周末监管/地缘突发消息往往会打破低波假设并因盘口浅导致滑点放大。",
        capital_advice_zh="建议资金 ≥ 300 USDT，使用 1x-2x 低杠杆配置。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital": "5000",
        },
    )

    async def on_start(self) -> None:
        self._anchor_px: Decimal | None = None
        self._last_idx: int | None = None

    def _is_weekend_window(self, dt: datetime) -> bool:
        wd = dt.weekday()  # Mon=0 ... Fri=4, Sat=5, Sun=6
        if wd == 4 and dt.hour >= self.params.start_friday_utc_hour:
            return True
        if wd == 5:
            return True
        return wd == 6 and dt.hour < self.params.close_sunday_utc_hour

    async def on_bar(self, event: BarEvent) -> None:
        dt = from_utc_ms(event.open_time_ms).astimezone(UTC)
        px = event.close
        if px <= ZERO:
            return
        pos = self.ctx.get_position(event.symbol)

        if not self._is_weekend_window(dt):
            if pos != ZERO:
                await self.ctx.close_position(event.symbol)
            self._anchor_px = None
            self._last_idx = None
            return

        if self._anchor_px is None:
            self._anchor_px = px

        lower = self._anchor_px * (ONE - self.params.band_width_pct / HUNDRED)
        upper = self._anchor_px * (ONE + self.params.band_width_pct / HUNDRED)
        step = (upper - lower) / Decimal(self.params.grid_count)
        idx = max(0, min(self.params.grid_count, int((px - lower) // step))) if step > ZERO else 0

        if self._last_idx is None:
            self._last_idx = idx
            return
        if idx < self._last_idx and px >= lower:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=self.params.order_qty,
                price=px,
                reference_price=px,
                stop_loss_price=(lower * Decimal("0.97")).quantize(Decimal("0.01")),
                metadata={"weekend_grid_idx": idx},
            )
        elif idx > self._last_idx and pos >= self.params.order_qty:
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=OrderType.LIMIT,
                quantity=self.params.order_qty,
                price=px,
                reference_price=px,
                reduce_only=True,
                metadata={"weekend_grid_idx": idx},
            )
        self._last_idx = idx

    def save_state(self) -> dict[str, Any]:
        return {
            "anchor_px": str(self._anchor_px) if self._anchor_px is not None else None,
            "last_idx": self._last_idx,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        raw_a = state.get("anchor_px")
        self._anchor_px = Decimal(str(raw_a)) if raw_a is not None else None
        self._last_idx = state.get("last_idx")
