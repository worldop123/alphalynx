"""第三批期权、套利、做市与 AI 状态切换策略。

包含策略：
11. covered_call: 备兑看涨期权
12. cash_secured_put: 现金担保卖看跌期权
13. short_strangle_hedged: 卖宽跨 + 永续 Delta 对冲
14. basis_arbitrage: 期现基差套利（交割合约）
15. cross_exchange_arbitrage: 跨交易所价差套利
16. market_making: Avellaneda-Stoikov 做市（专业版）
17. ai_regime_switcher: AI 市场状态识别与子策略切换
"""

from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import ExchangeId, MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO
from pydantic import BaseModel, Field, model_validator

from alphalynx_engine.core.events import AISignalEvent, BarEvent, OrderBookEvent, TickEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    """按给定步长向下取整（全程使用 Decimal）。"""
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


def _tick_round(price: Decimal, tick: Decimal) -> Decimal:
    """按价格最小变动单位（tick size）对齐价格。"""
    if tick <= ZERO:
        return price
    return ((price / tick).to_integral_value() * tick).quantize(tick.normalize())


def _as_decimal(raw: Any, default: Decimal = ZERO) -> Decimal:
    """安全将外部行权价/Delta/报价转为 Decimal，绝不引入 float 运算。"""
    if isinstance(raw, Decimal):
        return raw
    if raw is None:
        return default
    return Decimal(str(raw))


def _select_option_by_delta(
    chain: list[dict[str, Any]],
    *,
    option_type: Literal["call", "put"],
    target_delta: Decimal,
    min_dte_days: int,
    max_dte_days: int,
) -> dict[str, Any] | None:
    """从期权链辅助数据中筛选到期区间内最接近目标 Delta 的合约。"""
    candidates: list[tuple[Decimal, dict[str, Any]]] = []
    for item in chain:
        item_type = str(item.get("option_type") or item.get("right") or "").lower()
        if item_type != option_type:
            continue
        dte = int(item.get("dte_days", 0))
        if dte < min_dte_days or dte > max_dte_days:
            continue
        delta_abs = abs(_as_decimal(item.get("delta")))
        if delta_abs <= ZERO:
            continue
        diff = abs(delta_abs - target_delta)
        candidates.append((diff, item))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


# ======================================================================
# 11. covered_call 备兑看涨期权
# ======================================================================
class CoveredCallParams(BaseModel):
    """备兑看涨期权策略参数 Schema。"""

    target_delta: Decimal = Field(
        default=Decimal("0.25"),
        ge=Decimal("0.05"),
        le=Decimal("0.49"),
        description="目标卖出虚值看涨期权 Delta",
    )
    min_dte_days: int = Field(default=7, ge=1, le=90, description="最短到期天数")
    max_dte_days: int = Field(default=30, ge=2, le=180, description="最长到期天数")
    roll_days_before_expiry: int = Field(default=2, ge=0, le=14, description="距到期提前展期天数")
    contract_qty: Decimal = Field(
        default=Decimal("0.1"), gt=ZERO, description="单份期权对应标的张数/数量"
    )
    spot_stop_loss_pct: Decimal = Field(
        default=Decimal("15"),
        ge=Decimal("2"),
        le=Decimal("50"),
        description="现货底层资产风控止损百分比%",
    )
    qty_step: Decimal = Field(default=Decimal("0.01"), gt=ZERO, description="下单数量步长")

    @model_validator(mode="after")
    def _validate_dte(self) -> "CoveredCallParams":
        if self.min_dte_days > self.max_dte_days:
            raise ValueError("min_dte_days 不能大于 max_dte_days")
        if self.roll_days_before_expiry >= self.min_dte_days:
            raise ValueError("roll_days_before_expiry 必须小于 min_dte_days")
        return self


class CoveredCallStrategy(BaseStrategy[CoveredCallParams]):
    """covered_call 备兑看涨（持有现货 + 按 Delta 卖出虚值看涨期权 + 到期自动展期）。"""

    params_model = CoveredCallParams
    metadata = StrategyMetadata(
        key="covered_call",
        name="备兑看涨期权",
        category="options",
        supported_markets=(MarketType.SPOT, MarketType.OPTION),
        risk_level="low",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "持有足额标的现货的同时，定期按目标 Delta（如 0.25）和剩余到期天数卖出虚值看涨期权"
            "收取权利金，临近到期时自动平旧开新完成展期。"
        ),
        applicable_market_zh="温和上涨、高位横盘或缓跌震荡行情（降低持仓成本、增厚现货收益）。",
        risk_warning_zh="标的暴涨突破行权价时上方收益封顶；标的暴跌时权利金仅能部分缓冲现货亏损，因此需配置现货回撤止损。",
        capital_advice_zh="建议至少持有价值 ≥ 500 USDT 现货作为全额担保，严禁裸卖看涨。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "4h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "conservative",
            "strategy_params": CoveredCallParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: CoveredCallParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._active_call_symbol: str | None = None
        self._active_call_qty: Decimal = ZERO

    async def on_bar(self, event: BarEvent) -> None:
        qty = _step_down(self.params.contract_qty, self.params.qty_step)
        if qty <= ZERO:
            return

        # 1. 检查并维护足额现货底仓
        spot_pos = self.ctx.get_position(event.symbol)
        if spot_pos < qty:
            buy_qty = _step_down(qty - max(spot_pos, ZERO), self.params.qty_step)
            if buy_qty > ZERO:
                sl_price = event.close * (ONE - self.params.spot_stop_loss_pct / HUNDRED)
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=buy_qty,
                    reference_price=event.close,
                    stop_loss_price=sl_price,
                    market_type_override=MarketType.SPOT,
                    metadata={"leg": "covered_spot"},
                )
            return

        # 2. 获取期权链辅助数据
        chain = self.ctx.get_auxiliary_data("option_chain")
        if not isinstance(chain, list) or not chain:
            return

        # 3. 检查现有空头看涨期权是否触发自动展期
        if self._active_call_symbol is not None:
            current_opt = next(
                (item for item in chain if item.get("symbol") == self._active_call_symbol),
                None,
            )
            if current_opt is not None:
                dte = int(current_opt.get("dte_days", 999))
                if dte > self.params.roll_days_before_expiry:
                    return
                ask_price = _as_decimal(
                    current_opt.get("ask") or current_opt.get("mark_price"), ONE
                )
                await self.ctx.submit_order(
                    symbol=self._active_call_symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.LIMIT,
                    quantity=self._active_call_qty,
                    price=ask_price,
                    reference_price=ask_price,
                    reduce_only=True,
                    market_type_override=MarketType.OPTION,
                    metadata={"action": "roll_close"},
                )
                self._active_call_symbol = None
                self._active_call_qty = ZERO

        # 4. 选择新一期虚值看涨期权并卖出开仓
        selected = _select_option_by_delta(
            chain,
            option_type="call",
            target_delta=self.params.target_delta,
            min_dte_days=self.params.min_dte_days,
            max_dte_days=self.params.max_dte_days,
        )
        if selected is None:
            return
        opt_symbol = str(selected["symbol"])
        bid_price = _as_decimal(selected.get("bid") or selected.get("mark_price"), ONE)
        strike = _as_decimal(selected.get("strike"), event.close * Decimal("1.1"))
        await self.ctx.submit_order(
            symbol=opt_symbol,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=bid_price,
            reference_price=bid_price,
            stop_loss_price=bid_price * Decimal("3"),
            market_type_override=MarketType.OPTION,
            metadata={"action": "sell_covered_call", "strike": str(strike)},
        )
        self._active_call_symbol = opt_symbol
        self._active_call_qty = qty

    def save_state(self) -> dict[str, Any]:
        return {
            "active_call_symbol": self._active_call_symbol,
            "active_call_qty": str(self._active_call_qty),
        }

    def load_state(self, state: dict[str, Any]) -> None:
        raw_sym = state.get("active_call_symbol")
        self._active_call_symbol = str(raw_sym) if raw_sym else None
        self._active_call_qty = _as_decimal(state.get("active_call_qty"))


# ======================================================================
# 12. cash_secured_put 现金担保卖看跌期权
# ======================================================================
class CashSecuredPutParams(BaseModel):
    """现金担保卖看跌期权策略参数 Schema。"""

    target_delta: Decimal = Field(
        default=Decimal("0.25"),
        ge=Decimal("0.05"),
        le=Decimal("0.49"),
        description="目标虚值看跌期权 Delta 绝对值",
    )
    min_dte_days: int = Field(default=7, ge=1, le=90, description="最短到期天数")
    max_dte_days: int = Field(default=30, ge=2, le=180, description="最长到期天数")
    roll_days_before_expiry: int = Field(default=2, ge=0, le=14, description="距到期提前展期天数")
    take_profit_pct: Decimal = Field(
        default=Decimal("50"),
        ge=Decimal("10"),
        le=Decimal("95"),
        description="权利金衰减止盈百分比%",
    )
    cash_reserve_buffer_pct: Decimal = Field(
        default=Decimal("5"), ge=ZERO, le=Decimal("50"), description="行权现金担保额外缓冲百分比%"
    )
    contract_qty: Decimal = Field(
        default=Decimal("0.1"), gt=ZERO, description="单次卖出看跌期权数量"
    )
    qty_step: Decimal = Field(default=Decimal("0.01"), gt=ZERO, description="下单数量步长")

    @model_validator(mode="after")
    def _validate_dte(self) -> "CashSecuredPutParams":
        if self.min_dte_days > self.max_dte_days:
            raise ValueError("min_dte_days 不能大于 max_dte_days")
        if self.roll_days_before_expiry >= self.min_dte_days:
            raise ValueError("roll_days_before_expiry 必须小于 min_dte_days")
        return self


class CashSecuredPutStrategy(BaseStrategy[CashSecuredPutParams]):
    """cash_secured_put 现金担保卖看跌（保证金全额现金覆盖 + 按 Delta 选约 + 止盈与展期）。"""

    params_model = CashSecuredPutParams
    metadata = StrategyMetadata(
        key="cash_secured_put",
        name="现金担保卖看跌",
        category="options",
        supported_markets=(MarketType.OPTION,),
        risk_level="low",
        min_capital_usdt=Decimal("1000"),
        suitable_regimes=("ranging", "low_volatility", "trending"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "以账户足额稳定币作为行权担保，在支撑位下方卖出虚值看跌期权收取时间价值；"
            "权利金衰减至目标比例时主动止盈，若未跌破行权价则稳健落袋，若跌破则按折价接货。"
        ),
        applicable_market_zh="温和偏多、区间筑底震荡或隐含波动率偏高（IV > RV）的行情。",
        risk_warning_zh=(
            "极端单边暴跌穿透行权价时将按行权价买入标的承担账面浮亏，"
            "因此必须确保现金 100% 全额覆盖行权名义价值，严禁加杠杆裸卖。"
        ),
        capital_advice_zh="建议资金 ≥ 1000 USDT，确保 USDT 余额 ≥ 行权价 × 数量 × (1 + 缓冲%)。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "4h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "conservative",
            "strategy_params": CashSecuredPutParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: CashSecuredPutParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._active_put_symbol: str | None = None
        self._active_put_qty: Decimal = ZERO
        self._entry_premium: Decimal = ZERO

    async def on_bar(self, event: BarEvent) -> None:
        _ = event
        chain = self.ctx.get_auxiliary_data("option_chain")
        if not isinstance(chain, list) or not chain:
            return

        qty = _step_down(self.params.contract_qty, self.params.qty_step)
        if qty <= ZERO:
            return

        # 1. 检查在手空头看跌期权止盈或展期
        if self._active_put_symbol is not None:
            current_opt = next(
                (item for item in chain if item.get("symbol") == self._active_put_symbol),
                None,
            )
            if current_opt is not None:
                dte = int(current_opt.get("dte_days", 999))
                ask_price = _as_decimal(
                    current_opt.get("ask") or current_opt.get("mark_price"), ZERO
                )
                tp_target = self._entry_premium * (ONE - self.params.take_profit_pct / HUNDRED)
                should_tp = self._entry_premium > ZERO and ZERO < ask_price <= tp_target
                should_roll = dte <= self.params.roll_days_before_expiry
                if not should_tp and not should_roll:
                    return
                await self.ctx.submit_order(
                    symbol=self._active_put_symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.LIMIT,
                    quantity=self._active_put_qty,
                    price=ask_price if ask_price > ZERO else self._entry_premium,
                    reference_price=ask_price if ask_price > ZERO else self._entry_premium,
                    reduce_only=True,
                    market_type_override=MarketType.OPTION,
                    metadata={"action": "tp_close" if should_tp else "roll_close"},
                )
                self._active_put_symbol = None
                self._active_put_qty = ZERO
                self._entry_premium = ZERO
                if should_tp and not should_roll:
                    return

        # 2. 筛选目标 Delta 虚值看跌期权并校验 100% 现金担保充足性
        selected = _select_option_by_delta(
            chain,
            option_type="put",
            target_delta=self.params.target_delta,
            min_dte_days=self.params.min_dte_days,
            max_dte_days=self.params.max_dte_days,
        )
        if selected is None:
            return

        strike = _as_decimal(selected.get("strike"))
        required_cash = strike * qty * (ONE + self.params.cash_reserve_buffer_pct / HUNDRED)
        usdt_avail = self.ctx.get_balance("USDT")
        if required_cash <= ZERO or usdt_avail < required_cash:
            self.ctx.set_auxiliary_data(
                "cash_secured_put_status",
                f"rejected_insufficient_cash:{usdt_avail}<{required_cash}",
            )
            return

        opt_symbol = str(selected["symbol"])
        bid_price = _as_decimal(selected.get("bid") or selected.get("mark_price"), ONE)
        await self.ctx.submit_order(
            symbol=opt_symbol,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=bid_price,
            reference_price=bid_price,
            stop_loss_price=bid_price * Decimal("3"),
            market_type_override=MarketType.OPTION,
            metadata={"action": "sell_cash_secured_put", "strike": str(strike)},
        )
        self._active_put_symbol = opt_symbol
        self._active_put_qty = qty
        self._entry_premium = bid_price
        self.ctx.set_auxiliary_data("cash_secured_put_status", f"active:{opt_symbol}")

    def save_state(self) -> dict[str, Any]:
        return {
            "active_put_symbol": self._active_put_symbol,
            "active_put_qty": str(self._active_put_qty),
            "entry_premium": str(self._entry_premium),
        }

    def load_state(self, state: dict[str, Any]) -> None:
        raw_sym = state.get("active_put_symbol")
        self._active_put_symbol = str(raw_sym) if raw_sym else None
        self._active_put_qty = _as_decimal(state.get("active_put_qty"))
        self._entry_premium = _as_decimal(state.get("entry_premium"))


# ======================================================================
# 13. short_strangle_hedged 卖宽跨 + 永续 Delta 对冲
# ======================================================================
class ShortStrangleHedgedParams(BaseModel):
    """卖宽跨期权 + 永续动态 Delta 对冲策略参数 Schema。"""

    call_target_delta: Decimal = Field(
        default=Decimal("0.20"),
        ge=Decimal("0.05"),
        le=Decimal("0.45"),
        description="看涨端目标 Delta",
    )
    put_target_delta: Decimal = Field(
        default=Decimal("0.20"),
        ge=Decimal("0.05"),
        le=Decimal("0.45"),
        description="看跌端目标 Delta 绝对值",
    )
    min_dte_days: int = Field(default=14, ge=3, le=90, description="最短到期天数")
    max_dte_days: int = Field(default=45, ge=5, le=180, description="最长到期天数")
    delta_hedge_threshold: Decimal = Field(
        default=Decimal("0.05"),
        ge=Decimal("0.01"),
        le=Decimal("1.0"),
        description="触发永续合约对冲的净 Delta 阈值",
    )
    max_loss_pct: Decimal = Field(
        default=Decimal("8"),
        ge=Decimal("1"),
        le=Decimal("30"),
        description="策略组合最大亏损强制平仓线%",
    )
    contract_qty: Decimal = Field(default=Decimal("0.2"), gt=ZERO, description="单边期权卖出数量")
    hedge_symbol: str = Field(
        default="BTC/USDT:USDT", description="用于 Delta 对冲的 U 本位永续合约"
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="对冲下单步长")

    @model_validator(mode="after")
    def _validate_dte(self) -> "ShortStrangleHedgedParams":
        if self.min_dte_days > self.max_dte_days:
            raise ValueError("min_dte_days 不能大于 max_dte_days")
        return self


class ShortStrangleHedgedStrategy(BaseStrategy[ShortStrangleHedgedParams]):
    """short_strangle_hedged 卖宽跨 + 永续动态 Delta 中性对冲 + 强制最大亏损清仓。"""

    params_model = ShortStrangleHedgedParams
    metadata = StrategyMetadata(
        key="short_strangle_hedged",
        name="卖宽跨 + Delta 对冲",
        category="options",
        supported_markets=(MarketType.OPTION, MarketType.LINEAR_PERP),
        risk_level="high",
        min_capital_usdt=Decimal("2000"),
        suitable_regimes=("ranging", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "同时卖出虚值看涨与虚值看跌期权构建宽跨组合收割双边时间价值（Theta），"
            "实时聚合期权与永续总 Delta，一旦净 Delta 偏移超出阈值即用永续合约动态对冲至中性；"
            "触及最大亏损线时全腿强平。"
        ),
        applicable_market_zh="隐含波动率高于实际波动率、无剧烈跳空突破的盘整市场。",
        risk_warning_zh=(
            "卖出期权 Gamma 风险呈非线性放大，剧烈突破时对冲会产生滑点磨损；"
            "必须严格遵守 max_loss_pct 硬止损。"
        ),
        capital_advice_zh="建议资金 ≥ 2000 USDT，保持充足保证金冗余防止双腿波动触发爆仓。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "balanced",
            "strategy_params": ShortStrangleHedgedParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: ShortStrangleHedgedParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._call_symbol: str | None = None
        self._put_symbol: str | None = None
        self._leg_qty: Decimal = ZERO
        self._entry_call_price: Decimal = ZERO
        self._entry_put_price: Decimal = ZERO
        self._stopped_out: bool = False

    async def on_bar(self, event: BarEvent) -> None:
        chain = self.ctx.get_auxiliary_data("option_chain")
        if not isinstance(chain, list) or not chain:
            return

        if self._stopped_out:
            return

        # 1. 若尚未建仓，卖出虚值 Call + Put 构成宽跨
        if self._call_symbol is None or self._put_symbol is None:
            call_opt = _select_option_by_delta(
                chain,
                option_type="call",
                target_delta=self.params.call_target_delta,
                min_dte_days=self.params.min_dte_days,
                max_dte_days=self.params.max_dte_days,
            )
            put_opt = _select_option_by_delta(
                chain,
                option_type="put",
                target_delta=self.params.put_target_delta,
                min_dte_days=self.params.min_dte_days,
                max_dte_days=self.params.max_dte_days,
            )
            if call_opt is None or put_opt is None:
                return
            qty = _step_down(self.params.contract_qty, self.params.qty_step)
            if qty <= ZERO:
                return

            call_bid = _as_decimal(call_opt.get("bid") or call_opt.get("mark_price"), ONE)
            put_bid = _as_decimal(put_opt.get("bid") or put_opt.get("mark_price"), ONE)
            self._call_symbol = str(call_opt["symbol"])
            self._put_symbol = str(put_opt["symbol"])
            self._leg_qty = qty
            self._entry_call_price = call_bid
            self._entry_put_price = put_bid

            await self.ctx.submit_order(
                symbol=self._call_symbol,
                side=OrderSide.SELL,
                order_type=OrderType.LIMIT,
                quantity=qty,
                price=call_bid,
                reference_price=call_bid,
                stop_loss_price=call_bid * Decimal("4"),
                market_type_override=MarketType.OPTION,
                metadata={"leg": "short_call"},
            )
            await self.ctx.submit_order(
                symbol=self._put_symbol,
                side=OrderSide.SELL,
                order_type=OrderType.LIMIT,
                quantity=qty,
                price=put_bid,
                reference_price=put_bid,
                stop_loss_price=put_bid * Decimal("4"),
                market_type_override=MarketType.OPTION,
                metadata={"leg": "short_put"},
            )
            return

        # 2. 查找当前两腿期权实时报价与 Delta
        call_item = next((x for x in chain if x.get("symbol") == self._call_symbol), None)
        put_item = next((x for x in chain if x.get("symbol") == self._put_symbol), None)
        if call_item is None or put_item is None:
            return

        call_mark = _as_decimal(
            call_item.get("mark_price") or call_item.get("ask"), self._entry_call_price
        )
        put_mark = _as_decimal(
            put_item.get("mark_price") or put_item.get("ask"), self._entry_put_price
        )

        # 计算期权腿浮亏（卖出期权价格上涨即为亏损）
        option_pnl = (
            (self._entry_call_price - call_mark) + (self._entry_put_price - put_mark)
        ) * self._leg_qty
        max_loss_usdt = self.ctx.equity_usdt * self.params.max_loss_pct / HUNDRED
        if option_pnl <= -max_loss_usdt:
            await self.ctx.submit_order(
                symbol=self._call_symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=self._leg_qty,
                reference_price=call_mark,
                reduce_only=True,
                market_type_override=MarketType.OPTION,
                metadata={"action": "max_loss_exit"},
            )
            await self.ctx.submit_order(
                symbol=self._put_symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=self._leg_qty,
                reference_price=put_mark,
                reduce_only=True,
                market_type_override=MarketType.OPTION,
                metadata={"action": "max_loss_exit"},
            )
            hedge_sym = self.params.hedge_symbol
            if abs(self.ctx.get_position(hedge_sym)) > ZERO:
                await self.ctx.close_position(hedge_sym)
            self._call_symbol = None
            self._put_symbol = None
            self._leg_qty = ZERO
            self._stopped_out = True
            return

        # 3. 净 Delta 计算与永续对冲
        # Short Call Delta = -|delta_c| * qty; Short Put Delta = +|delta_p| * qty
        c_delta = abs(_as_decimal(call_item.get("delta")))
        p_delta = abs(_as_decimal(put_item.get("delta")))
        hedge_sym = self.params.hedge_symbol
        perp_pos = self.ctx.get_position(hedge_sym)
        net_delta = (-c_delta * self._leg_qty) + (p_delta * self._leg_qty) + perp_pos

        if abs(net_delta) >= self.params.delta_hedge_threshold:
            hedge_delta = _step_down(abs(net_delta), self.params.qty_step)
            if hedge_delta > ZERO:
                hedge_side = OrderSide.SELL if net_delta > ZERO else OrderSide.BUY
                sl_pct = Decimal("0.05")
                sl_price = (
                    event.close * (ONE - sl_pct)
                    if hedge_side == OrderSide.BUY
                    else event.close * (ONE + sl_pct)
                )
                await self.ctx.submit_order(
                    symbol=hedge_sym,
                    side=hedge_side,
                    order_type=OrderType.MARKET,
                    quantity=hedge_delta,
                    reference_price=event.close,
                    stop_loss_price=sl_price,
                    market_type_override=MarketType.LINEAR_PERP,
                    metadata={"action": "delta_hedge", "net_delta": str(net_delta)},
                )

    def save_state(self) -> dict[str, Any]:
        return {
            "call_symbol": self._call_symbol,
            "put_symbol": self._put_symbol,
            "leg_qty": str(self._leg_qty),
            "entry_call_price": str(self._entry_call_price),
            "entry_put_price": str(self._entry_put_price),
            "stopped_out": self._stopped_out,
        }

    def load_state(self, state: dict[str, Any]) -> None:
        self._call_symbol = str(state["call_symbol"]) if state.get("call_symbol") else None
        self._put_symbol = str(state["put_symbol"]) if state.get("put_symbol") else None
        self._leg_qty = _as_decimal(state.get("leg_qty"))
        self._entry_call_price = _as_decimal(state.get("entry_call_price"))
        self._entry_put_price = _as_decimal(state.get("entry_put_price"))
        self._stopped_out = bool(state.get("stopped_out", False))


# ======================================================================
# 14. basis_arbitrage 期现基差套利（交割合约）
# ======================================================================
class BasisArbitrageParams(BaseModel):
    """期现基差套利策略参数 Schema。"""

    open_annualized_basis_pct: Decimal = Field(
        default=Decimal("12"), ge=Decimal("1"), le=Decimal("100"), description="开仓年化基差阈值%"
    )
    close_annualized_basis_pct: Decimal = Field(
        default=Decimal("3"),
        ge=Decimal("-20"),
        le=Decimal("50"),
        description="基差收敛平仓年化阈值%",
    )
    exit_before_expiry_days: Decimal = Field(
        default=Decimal("2"),
        ge=Decimal("0.1"),
        le=Decimal("30"),
        description="交割日前提前平仓天数",
    )
    allocation_pct: Decimal = Field(
        default=Decimal("40"), ge=Decimal("5"), le=Decimal("90"), description="总资金配置占比%"
    )
    max_basis_adverse_pct: Decimal = Field(
        default=Decimal("5"),
        ge=Decimal("0.5"),
        le=Decimal("25"),
        description="单边基差走阔风控平仓阈值%",
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")

    @model_validator(mode="after")
    def _validate_basis(self) -> "BasisArbitrageParams":
        if self.close_annualized_basis_pct >= self.open_annualized_basis_pct:
            raise ValueError("close_annualized_basis_pct 必须小于 open_annualized_basis_pct")
        return self


class BasisArbitrageStrategy(BaseStrategy[BasisArbitrageParams]):
    """basis_arbitrage 期现基差套利（买入现货 + 卖出交割合约锁定无风险升水）。"""

    params_model = BasisArbitrageParams
    metadata = StrategyMetadata(
        key="basis_arbitrage",
        name="期现基差套利",
        category="arbitrage",
        supported_markets=(MarketType.SPOT, MarketType.DELIVERY),
        risk_level="low",
        min_capital_usdt=Decimal("500"),
        suitable_regimes=("trending", "high_volatility", "ranging"),
        allowed_trading_modes=(
            TradingMode.CONSERVATIVE,
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "当季度/次季交割合约相对现货出现高额正基差（年化 ≥ 开仓阈值）时，"
            "等额买入现货并做空交割合约锁定价差，持有至基差大幅收敛或临近交割时双腿平仓。"
        ),
        applicable_market_zh="牛市情绪高涨、远月交割合约长期处于高升水的市场环境。",
        risk_warning_zh=(
            "短期基差可能继续拉大导致合约腿出现浮亏，须控制杠杆并预留充足 USDT 保证金。"
        ),
        capital_advice_zh="建议资金 ≥ 1000 USDT，合约腿保证金占比建议 ≥ 40% 以抵御剧烈波动。",
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "conservative",
            "strategy_params": BasisArbitrageParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: BasisArbitrageParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._entry_basis_pct: Decimal | None = None

    async def on_bar(self, event: BarEvent) -> None:
        quote = self.ctx.get_auxiliary_data("delivery_quote")
        if not isinstance(quote, dict):
            return

        spot_symbol = str(quote.get("spot_symbol") or event.symbol)
        delivery_symbol = str(quote.get("delivery_symbol") or f"{event.symbol}:DELIVERY")
        spot_price = _as_decimal(quote.get("spot_price"), event.close)
        delivery_price = _as_decimal(quote.get("delivery_price"))
        dte_days = _as_decimal(quote.get("dte_days"))
        if spot_price <= ZERO or delivery_price <= ZERO or dte_days <= ZERO:
            return

        basis_pct = ((delivery_price - spot_price) / spot_price) * HUNDRED
        annualized_basis = basis_pct * (Decimal("365") / dte_days)

        spot_pos = self.ctx.get_position(spot_symbol)
        deliv_pos = self.ctx.get_position(delivery_symbol)
        is_open = spot_pos > ZERO and deliv_pos < ZERO

        if is_open:
            adverse = (
                self._entry_basis_pct is not None
                and (basis_pct - self._entry_basis_pct) >= self.params.max_basis_adverse_pct
            )
            should_close = (
                annualized_basis <= self.params.close_annualized_basis_pct
                or dte_days <= self.params.exit_before_expiry_days
                or adverse
            )
            if should_close:
                await self.ctx.submit_order(
                    symbol=spot_symbol,
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=spot_pos,
                    reference_price=spot_price,
                    reduce_only=True,
                    market_type_override=MarketType.SPOT,
                    metadata={"leg": "basis_spot_exit"},
                )
                await self.ctx.submit_order(
                    symbol=delivery_symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=abs(deliv_pos),
                    reference_price=delivery_price,
                    reduce_only=True,
                    market_type_override=MarketType.DELIVERY,
                    metadata={"leg": "basis_delivery_exit"},
                )
                self._entry_basis_pct = None
            return

        if (
            annualized_basis >= self.params.open_annualized_basis_pct
            and dte_days > self.params.exit_before_expiry_days
        ):
            leg_usdt = (self.ctx.equity_usdt * self.params.allocation_pct / HUNDRED) / Decimal("2")
            qty = _step_down(leg_usdt / spot_price, self.params.qty_step)
            if qty <= ZERO:
                return
            await self.ctx.submit_order(
                symbol=spot_symbol,
                side=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=spot_price,
                stop_loss_price=spot_price * Decimal("0.8"),
                market_type_override=MarketType.SPOT,
                metadata={"leg": "basis_spot_long", "ann_basis": str(annualized_basis)},
            )
            await self.ctx.submit_order(
                symbol=delivery_symbol,
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=qty,
                reference_price=delivery_price,
                stop_loss_price=delivery_price * Decimal("1.2"),
                market_type_override=MarketType.DELIVERY,
                metadata={"leg": "basis_delivery_short", "ann_basis": str(annualized_basis)},
            )
            self._entry_basis_pct = basis_pct


# ======================================================================
# 15. cross_exchange_arbitrage 跨交易所价差套利
# ======================================================================
class CrossExchangeArbitrageParams(BaseModel):
    """跨交易所价差套利策略参数 Schema（需绑定两个不同交易所）。"""

    primary_exchange: ExchangeId = Field(
        default=ExchangeId.OKX, description="主交易所（低买或高卖腿一）"
    )
    hedge_exchange: ExchangeId = Field(default=ExchangeId.BINANCE, description="对冲交易所（腿二）")
    min_net_spread_bps: Decimal = Field(
        default=Decimal("12"),
        ge=Decimal("1"),
        le=Decimal("500"),
        description="扣除手续费与滑点后最小净价差（bps）",
    )
    estimated_fee_bps: Decimal = Field(
        default=Decimal("5"), ge=ZERO, le=Decimal("50"), description="单边 Taker 手续费估计（bps）"
    )
    slippage_bps: Decimal = Field(
        default=Decimal("2"), ge=ZERO, le=Decimal("50"), description="单边滑点预留（bps）"
    )
    order_usdt: Decimal = Field(
        default=Decimal("300"),
        ge=Decimal("10"),
        le=Decimal("100000"),
        description="单次套利单腿名义金额 USDT",
    )
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")

    @model_validator(mode="after")
    def _validate_two_exchanges(self) -> "CrossExchangeArbitrageParams":
        if self.primary_exchange == self.hedge_exchange:
            raise ValueError("跨交易所套利必须选择两个不同的交易所")
        return self


class CrossExchangeArbitrageStrategy(BaseStrategy[CrossExchangeArbitrageParams]):
    """cross_exchange_arbitrage 跨交易所价差套利（双腿即时对冲）。"""

    params_model = CrossExchangeArbitrageParams
    metadata = StrategyMetadata(
        key="cross_exchange_arbitrage",
        name="跨交易所价差套利",
        category="arbitrage",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("600"),
        suitable_regimes=("high_volatility", "trending", "ranging"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "实时监听两个已绑定交易所的盘口买一卖一报价，扣除双边手续费与预估滑点后，"
            "当价差达到 min_net_spread_bps 时在低价所买入并同时在高价所卖出锁定利润。"
        ),
        applicable_market_zh="突发插针、交易所间流动性短期失衡或高波动放量阶段。",
        risk_warning_zh=(
            "必须在两家交易所预先留足现货/保证金以避免单腿敞口（Legging Risk），"
            "且不允许同所内自成交。"
        ),
        capital_advice_zh=(
            "需用户在账户中同时绑定两家不同交易所 API Key，建议双边各自留存 ≥ 300 USDT。"
        ),
        default_backtest_config={
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "symbol": "BTC/USDT",
            "timeframe": "1m",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "steady",
            "strategy_params": CrossExchangeArbitrageParams().model_dump(mode="json"),
        },
    )

    async def on_tick(self, event: TickEvent) -> None:
        await self._evaluate_spread(event.symbol)

    async def on_bar(self, event: BarEvent) -> None:
        await self._evaluate_spread(event.symbol)

    async def _evaluate_spread(self, symbol: str) -> None:
        bound = self.ctx.get_auxiliary_data("bound_exchanges")
        if not isinstance(bound, (list, tuple, set)):
            self.ctx.set_auxiliary_data("cross_arb_status", "missing_two_bound_exchanges")
            return

        bound_set = {str(ex).lower() for ex in bound}
        ex_a = self.params.primary_exchange.value
        ex_b = self.params.hedge_exchange.value
        if ex_a not in bound_set or ex_b not in bound_set:
            self.ctx.set_auxiliary_data("cross_arb_status", "requires_both_exchanges_bound")
            return

        quotes = self.ctx.get_auxiliary_data("exchange_quotes")
        if not isinstance(quotes, dict):
            return
        q_a = quotes.get(ex_a)
        q_b = quotes.get(ex_b)
        if not isinstance(q_a, dict) or not isinstance(q_b, dict):
            return

        ask_a = _as_decimal(q_a.get("ask"))
        bid_a = _as_decimal(q_a.get("bid"))
        ask_b = _as_decimal(q_b.get("ask"))
        bid_b = _as_decimal(q_b.get("bid"))
        if min(ask_a, bid_a, ask_b, bid_b) <= ZERO:
            return

        bps_scale = Decimal("10000")
        cost_bps = (self.params.estimated_fee_bps + self.params.slippage_bps) * Decimal("2")

        # 方向 1：A 买 B 卖；方向 2：B 买 A 卖
        net_ab = ((bid_b - ask_a) / ask_a) * bps_scale - cost_bps
        net_ba = ((bid_a - ask_b) / ask_b) * bps_scale - cost_bps

        if net_ab >= self.params.min_net_spread_bps and net_ab >= net_ba:
            buy_ex, sell_ex = self.params.primary_exchange, self.params.hedge_exchange
            buy_px, sell_px, net_bps = ask_a, bid_b, net_ab
        elif net_ba >= self.params.min_net_spread_bps:
            buy_ex, sell_ex = self.params.hedge_exchange, self.params.primary_exchange
            buy_px, sell_px, net_bps = ask_b, bid_a, net_ba
        else:
            return

        qty = _step_down(self.params.order_usdt / buy_px, self.params.qty_step)
        if qty <= ZERO:
            return

        await self.ctx.submit_order(
            symbol=symbol,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=buy_px,
            reference_price=buy_px,
            stop_loss_price=buy_px * Decimal("0.95"),
            exchange_override=buy_ex,
            metadata={"arb_leg": "buy_low", "net_bps": str(net_bps)},
        )
        await self.ctx.submit_order(
            symbol=symbol,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=qty,
            price=sell_px,
            reference_price=sell_px,
            stop_loss_price=sell_px * Decimal("1.05"),
            exchange_override=sell_ex,
            metadata={"arb_leg": "sell_high", "net_bps": str(net_bps)},
        )
        self.ctx.set_auxiliary_data("cross_arb_status", f"executed:{buy_ex.value}->{sell_ex.value}")


# ======================================================================
# 16. market_making Avellaneda-Stoikov 做市（专业版）
# ======================================================================
class MarketMakingParams(BaseModel):
    """Avellaneda-Stoikov 做市策略参数 Schema（专业版）。"""

    gamma: Decimal = Field(
        default=Decimal("0.10"),
        ge=Decimal("0.01"),
        le=Decimal("2.0"),
        description="库存风险厌恶系数 γ",
    )
    kappa: Decimal = Field(
        default=Decimal("1.50"),
        ge=Decimal("0.10"),
        le=Decimal("20.0"),
        description="订单流到达强度 κ",
    )
    horizon_hours: Decimal = Field(
        default=Decimal("1"), ge=Decimal("0.05"), le=Decimal("24"), description="时间跨度 τ（小时）"
    )
    base_volatility: Decimal = Field(
        default=Decimal("0.02"), ge=Decimal("0.001"), le=Decimal("0.5"), description="基础波动率 σ"
    )
    min_half_spread_bps: Decimal = Field(
        default=Decimal("4"),
        ge=Decimal("1"),
        le=Decimal("200"),
        description="最小半价差限制（bps）",
    )
    max_half_spread_bps: Decimal = Field(
        default=Decimal("80"),
        ge=Decimal("5"),
        le=Decimal("1000"),
        description="最大半价差限制（bps）",
    )
    quote_size: Decimal = Field(default=Decimal("0.05"), gt=ZERO, description="双边每次挂单数量")
    max_inventory: Decimal = Field(
        default=Decimal("0.5"), gt=ZERO, description="净库存上限（绝对值）"
    )
    tick_size: Decimal = Field(default=Decimal("0.1"), gt=ZERO, description="价格最小变动单位")
    qty_step: Decimal = Field(default=Decimal("0.001"), gt=ZERO, description="下单步长")
    order_usdt: Decimal | None = Field(default=None, gt=ZERO, description="单边挂单名义金额 USDT")

    @model_validator(mode="after")
    def _validate_spread_bounds(self) -> "MarketMakingParams":
        if self.min_half_spread_bps >= self.max_half_spread_bps:
            raise ValueError("min_half_spread_bps 必须小于 max_half_spread_bps")
        if self.quote_size > self.max_inventory:
            raise ValueError("quote_size 不能超过 max_inventory")
        return self


class MarketMakingStrategy(BaseStrategy[MarketMakingParams]):
    """market_making 专业版 Avellaneda-Stoikov 做市策略。"""

    params_model = MarketMakingParams
    metadata = StrategyMetadata(
        key="market_making",
        name="Avellaneda-Stoikov 做市（专业版）",
        category="market_making",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP),
        risk_level="high",
        min_capital_usdt=Decimal("2000"),
        suitable_regimes=("ranging", "low_volatility"),
        is_pro=True,
        allowed_trading_modes=(
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "基于经典 Avellaneda-Stoikov 做市模型，结合当前净库存 q、风险厌恶 γ 与波动率 σ "
            "计算保留价格 r = s - q·γ·σ²·τ·s，并推导最优买卖半价差，库存偏多时整体下移报价"
            "加速去库、逆向则上移报价，全程使用 Post-Only 挂单赚取买卖价差。"
        ),
        applicable_market_zh="高流动性、买卖盘活跃且拥有较低 Maker 费率甚至负费率返佣的市场。",
        risk_warning_zh=(
            "专业版高频策略！强单边突破会产生逆向选择（Adverse Selection）导致单边库存积压"
            "亏损，必须控制 max_inventory 并建议在低费率 VIP 账户下运行。"
        ),
        capital_advice_zh="建议资金 ≥ 2000 USDT，推荐搭配 Maker 0 费率或返佣等级。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "ETH/USDT:USDT",
            "timeframe": "1m",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "balanced",
            "strategy_params": MarketMakingParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: MarketMakingParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self.last_reservation_price: Decimal | None = None
        self.last_bid_price: Decimal | None = None
        self.last_ask_price: Decimal | None = None

    def compute_quotes(
        self, mid_price: Decimal, inventory: Decimal, sigma: Decimal
    ) -> tuple[Decimal, Decimal, Decimal]:
        """纯 Decimal 计算 Avellaneda-Stoikov 保留价格与最优买卖报价。"""
        tau = self.params.horizon_hours / Decimal("24")
        gamma = self.params.gamma
        kappa = self.params.kappa
        sigma_sq = sigma * sigma

        # 库存偏移：q_norm = q / q_max，q > 0 降低保留价促使卖单更容易成交
        q_norm = inventory / self.params.max_inventory
        skew_factor = q_norm * gamma * sigma_sq * tau
        reservation = mid_price * (ONE - skew_factor)

        # 最优相对半价差（使用 Decimal.ln 精确对数计算）
        ln_term = (ONE + gamma / kappa).ln()
        raw_half_rel = (gamma * sigma_sq * tau) / Decimal("2") + (ln_term / gamma) * Decimal(
            "0.0005"
        )
        raw_half_bps = raw_half_rel * Decimal("10000")
        clamped_half_bps = max(
            self.params.min_half_spread_bps,
            min(self.params.max_half_spread_bps, raw_half_bps),
        )
        half_spread = mid_price * (clamped_half_bps / Decimal("10000"))

        eff_tick = self.params.tick_size
        if mid_price > ZERO and eff_tick > mid_price * Decimal("0.005"):
            eff_tick = Decimal("0.00001") if mid_price < Decimal("1") else Decimal("0.001")
        bid_px = _tick_round(reservation - half_spread, eff_tick)
        ask_px = _tick_round(reservation + half_spread, eff_tick)
        return reservation, bid_px, ask_px

    async def on_orderbook(self, event: OrderBookEvent) -> None:
        if not event.bids or not event.asks:
            return
        best_bid = event.bids[0][0]
        best_ask = event.asks[0][0]
        if best_bid <= ZERO or best_ask <= ZERO:
            return
        mid = (best_bid + best_ask) / Decimal("2")
        await self._requote(event.symbol, mid)

    async def on_bar(self, event: BarEvent) -> None:
        if event.close <= ZERO:
            return
        await self._requote(event.symbol, event.close)

    async def _requote(self, symbol: str, mid_price: Decimal) -> None:
        inds = self.ctx.get_indicators(symbol)
        atr = inds.get("atr")
        sigma = (
            (atr / mid_price)
            if isinstance(atr, Decimal) and atr > ZERO and mid_price > ZERO
            else self.params.base_volatility
        )
        inventory = self.ctx.get_position(symbol)
        reservation, bid_px, ask_px = self.compute_quotes(mid_price, inventory, sigma)
        ob_live = self.ctx.get_orderbook(symbol)
        if ob_live is not None and ob_live.bids and ob_live.asks:
            ob_bid = ob_live.bids[0][0]
            ob_ask = ob_live.asks[0][0]
            if ob_bid > ZERO and ob_ask > ob_bid:
                eff_tick = self.params.tick_size
                if mid_price > ZERO and eff_tick > mid_price * Decimal("0.005"):
                    eff_tick = Decimal("0.00001") if mid_price < Decimal("1") else Decimal("0.001")
                mid_ob = (ob_bid + ob_ask) / Decimal("2")
                bid_px = _tick_round(min(bid_px, max(eff_tick, ob_ask - eff_tick), mid_ob * Decimal("1.008")), eff_tick)
                bid_px = max(bid_px, _tick_round(mid_ob * Decimal("0.990"), eff_tick))
                ask_px = _tick_round(max(ask_px, ob_bid + eff_tick, mid_ob * Decimal("0.992")), eff_tick)
                ask_px = min(ask_px, _tick_round(mid_ob * Decimal("1.010"), eff_tick))
                if ask_px <= bid_px:
                    ask_px = _tick_round(bid_px + eff_tick, eff_tick)
        self.last_reservation_price = reservation
        self.last_bid_price = bid_px
        self.last_ask_price = ask_px

        await self.ctx.cancel_all(symbol)
        raw_qty = (
            (self.params.order_usdt / mid_price)
            if (self.params.order_usdt is not None and self.params.order_usdt > ZERO and mid_price > ZERO)
            else self.params.quote_size
        )
        qty = _step_down(raw_qty, self.params.qty_step)
        if qty <= ZERO:
            return

        if inventory < self.params.max_inventory and bid_px > ZERO:
            await self.ctx.submit_order(
                symbol=symbol,
                side=OrderSide.BUY,
                order_type=OrderType.POST_ONLY,
                quantity=qty,
                price=bid_px,
                reference_price=mid_price,
                stop_loss_price=bid_px * Decimal("0.92"),
                metadata={"as_reservation": str(reservation)},
            )
        if inventory > -self.params.max_inventory and ask_px > bid_px:
            await self.ctx.submit_order(
                symbol=symbol,
                side=OrderSide.SELL,
                order_type=OrderType.POST_ONLY,
                quantity=qty,
                price=ask_px,
                reference_price=mid_price,
                stop_loss_price=ask_px * Decimal("1.08"),
                metadata={"as_reservation": str(reservation)},
            )


# ======================================================================
# 17. ai_regime_switcher AI 市场状态切换策略
# ======================================================================
RegimeType = Literal["trending", "ranging", "high_volatility", "low_volatility"]


class AiRegimeSwitcherParams(BaseModel):
    """AI 市场状态识别与子策略动态切换策略参数 Schema。"""

    adx_trend_threshold: Decimal = Field(
        default=Decimal("28"),
        ge=Decimal("15"),
        le=Decimal("60"),
        description="判定为趋势市(trending)的 ADX 阈值",
    )
    high_vol_atr_pct: Decimal = Field(
        default=Decimal("3.5"),
        ge=Decimal("1"),
        le=Decimal("20"),
        description="判定为高波动(high_volatility)的 ATR 占比%",
    )
    low_vol_bb_width_pct: Decimal = Field(
        default=Decimal("2.0"),
        ge=Decimal("0.3"),
        le=Decimal("10"),
        description="判定为低波动(low_volatility)的布林带宽%",
    )
    ai_confidence_threshold: Decimal = Field(
        default=Decimal("0.75"),
        ge=Decimal("0.5"),
        le=ONE,
        description="直接采纳 Lynx Council AI 状态切换的最小置信度",
    )
    position_pct: Decimal = Field(
        default=Decimal("15"),
        ge=Decimal("1"),
        le=Decimal("100"),
        description="单次子策略开仓资金比例%",
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("3"), ge=Decimal("0.5"), le=Decimal("20"), description="硬止损百分比%"
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单步长")


class AiRegimeSwitcherStrategy(BaseStrategy[AiRegimeSwitcherParams]):
    """ai_regime_switcher AI 状态识别切换器（趋势 / 震荡 / 高波动 / 低波动自适应调度）。"""

    params_model = AiRegimeSwitcherParams
    metadata = StrategyMetadata(
        key="ai_regime_switcher",
        name="AI 市场状态自适应切换",
        category="ai_driven",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("300"),
        suitable_regimes=("trending", "ranging", "high_volatility", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "结合 Lynx Council 多专家 AI 状态研判与本地 ADX、ATR%、布林带宽度实时诊断，"
            "将当前市场划分为趋势（trending）、震荡（ranging）、高波动（high_volatility）、"
            "低波动（low_volatility）四种状态并自动切换执行对应子策略。"
        ),
        applicable_market_zh="全天候多周期自动轮动行情（避免单因子策略在切换阶段大面积回撤）。",
        risk_warning_zh=(
            "市场状态转换瞬间指标存在滞后性；高波动模式会主动压低仓位甚至暂停开新仓，"
            "所有子策略下单同样受 Lynx Shield 硬风控约束。"
        ),
        capital_advice_zh="建议资金 ≥ 300 USDT，推荐在 AI 托管（ai_managed）或稳健模式下运行。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 730,
            "initial_capital_usdt": "10000",
            "trading_mode": "ai_managed",
            "strategy_params": AiRegimeSwitcherParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: AiRegimeSwitcherParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self.current_regime: RegimeType = "ranging"
        self.active_sub_strategy: str = "mean_reversion"
        self.regime_history: list[dict[str, str]] = []
        self._ai_override_regime: RegimeType | None = None

    def _switch_regime(self, new_regime: RegimeType, *, source: str) -> None:
        sub_map: dict[RegimeType, str] = {
            "trending": "trend_following",
            "ranging": "mean_reversion",
            "high_volatility": "capital_preservation",
            "low_volatility": "spot_grid",
        }
        if new_regime != self.current_regime:
            self.current_regime = new_regime
            self.active_sub_strategy = sub_map[new_regime]
            self.regime_history.append(
                {
                    "regime": new_regime,
                    "sub_strategy": self.active_sub_strategy,
                    "source": source,
                }
            )
            if len(self.regime_history) > 100:
                del self.regime_history[:-100]

    def _detect_regime_from_indicators(self, close: Decimal, inds: dict[str, Any]) -> RegimeType:
        atr = inds.get("atr")
        adx = inds.get("adx")
        bb = inds.get("bollinger")

        if isinstance(atr, Decimal) and close > ZERO:
            atr_pct = (atr / close) * HUNDRED
            if atr_pct >= self.params.high_vol_atr_pct:
                return "high_volatility"

        if isinstance(adx, Decimal) and adx >= self.params.adx_trend_threshold:
            return "trending"

        if bb is not None and bb.middle > ZERO:
            bb_width_pct = ((bb.upper - bb.lower) / bb.middle) * HUNDRED
            if bb_width_pct <= self.params.low_vol_bb_width_pct:
                return "low_volatility"

        return "ranging"

    async def on_ai_signal(self, event: AISignalEvent) -> None:
        regime_raw = str(event.metadata.get("regime", "")).lower()
        if event.confidence >= self.params.ai_confidence_threshold and regime_raw in (
            "trending",
            "ranging",
            "high_volatility",
            "low_volatility",
        ):
            regime_typed: RegimeType = regime_raw  # type: ignore[assignment]
            self._ai_override_regime = regime_typed
            self._switch_regime(regime_typed, source="lynx_council_ai")

    async def on_bar(self, event: BarEvent) -> None:
        inds = self.ctx.get_indicators(event.symbol)
        if self._ai_override_regime is not None:
            detected = self._ai_override_regime
            self._ai_override_regime = None
        else:
            detected = self._detect_regime_from_indicators(event.close, inds)
            self._switch_regime(detected, source="indicators")

        pos = self.ctx.get_position(event.symbol)
        qty = _step_down(
            (self.ctx.equity_usdt * self.params.position_pct / HUNDRED) / event.close,
            self.params.qty_step,
        )

        # 高波动防御模式：收缩敞口、不新开多单
        if self.current_regime == "high_volatility":
            if pos > ZERO:
                await self.ctx.close_position(event.symbol)
            return

        # 趋势模式：Supertrend / EMA 顺势跟踪
        if self.current_regime == "trending":
            ema_map = inds.get("ema") or {}
            st = inds.get("supertrend")
            ema_fast = ema_map.get(9)
            ema_slow = ema_map.get(21)
            bullish = (st is not None and st.direction == 1) or (
                isinstance(ema_fast, Decimal)
                and isinstance(ema_slow, Decimal)
                and ema_fast > ema_slow
            )
            bearish = (st is not None and st.direction == -1) or (
                isinstance(ema_fast, Decimal)
                and isinstance(ema_slow, Decimal)
                and ema_fast < ema_slow
            )
            if pos == ZERO and bullish and qty > ZERO:
                await self.ctx.submit_order(
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=qty,
                    reference_price=event.close,
                    stop_loss_price=event.close * (ONE - self.params.stop_loss_pct / HUNDRED),
                    ai_assisted=True,
                    metadata={"regime": self.current_regime, "sub": self.active_sub_strategy},
                )
            elif pos > ZERO and bearish:
                await self.ctx.close_position(event.symbol)
            return

        # 震荡 / 低波动模式：布林下轨买、中轨卖
        bb = inds.get("bollinger")
        rsi = inds.get("rsi")
        if bb is None:
            return
        if pos > ZERO and event.close >= bb.middle:
            await self.ctx.close_position(event.symbol)
            return
        if (
            pos == ZERO
            and qty > ZERO
            and event.close <= bb.lower
            and (not isinstance(rsi, Decimal) or rsi <= Decimal("38"))
        ):
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=qty,
                price=event.close,
                reference_price=event.close,
                stop_loss_price=event.close * (ONE - self.params.stop_loss_pct / HUNDRED),
                ai_assisted=True,
                metadata={"regime": self.current_regime, "sub": self.active_sub_strategy},
            )

    def save_state(self) -> dict[str, Any]:
        return {
            "current_regime": self.current_regime,
            "active_sub_strategy": self.active_sub_strategy,
            "regime_history": list(self.regime_history),
        }

    def load_state(self, state: dict[str, Any]) -> None:
        raw_regime = str(state.get("current_regime", "ranging"))
        if raw_regime in ("trending", "ranging", "high_volatility", "low_volatility"):
            self.current_regime = raw_regime  # type: ignore[assignment]
        self.active_sub_strategy = str(state.get("active_sub_strategy", "mean_reversion"))
        hist = state.get("regime_history")
        if isinstance(hist, list):
            self.regime_history = list(hist)
