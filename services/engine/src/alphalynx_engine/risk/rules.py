"""Lynx Shield 六层责任链风控规则引擎实现。

每条规则均严格实现 RiskRule 接口，返回 ALLOW / REDUCE(新数量/止损) / REJECT(原因)：
1. 订单级：基础校验、价格偏离(防胖手指)、单笔最大名义价值、滑点上限、精度对齐与最小下单额
2. 仓位级：开仓止损(支持 ATR 自动补充)、模式杠杆/极限约束/策略白名单、预估强平价距离
3. 机器人级：最大持仓数、最大加仓层数(马丁类)、连续亏损自动暂停、单日最大交易次数
4. 账户级：日亏损熔断、总回撤熔断(高水位线)、单笔风险%、账户总敞口与跨机器人同币种合并敞口
5. 平台级：全局紧急停止开关、交易所异常暂停、极端行情熔断(BTC 5 分钟涨跌幅)
6. 合规级：跨账户/跨机器人本地反自成交检测 + 交易所原生 STP 参数注入
"""

from abc import ABC, abstractmethod
from decimal import ROUND_DOWN, Decimal

from alphalynx_shared.enums import (
    EARN_SCHEME_PRESETS,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskEventSeverity,
    RiskRuleAction,
    TradingMode,
    VaultStatus,
)
from alphalynx_shared.types import HUNDRED, ONE, ZERO, ensure_utc, utc_now

from alphalynx_engine.risk.models import (
    OrderIntent,
    RestingOrderRef,
    RiskChainState,
    RiskRuleConfig,
    RuleVerdict,
)
from alphalynx_engine.vaults.manager import compute_drawdown_leverage_multiplier


def _exec_price(intent: OrderIntent) -> Decimal:
    return intent.price if intent.price is not None else intent.reference_price


def _align_to_step(value: Decimal, step: Decimal) -> Decimal:
    """按任意精度步长（支持 0.5 / 0.25 / 0.01 等）向下对齐取整。"""
    return ((value // step) * step).quantize(step.normalize())


def _cfg(state: RiskChainState) -> RiskRuleConfig:
    return state.context.config if state.context is not None else RiskRuleConfig()


class RiskRule(ABC):
    """风控责任链抽象规则基类。"""

    name: str

    @abstractmethod
    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        """评估当前下单状态，返回 ALLOW / REDUCE / REJECT 裁决。"""


# ======================================================================
# 1. 订单级规则
# ======================================================================
class OrderBasicSanityRule(RiskRule):
    """订单基础数值合法性校验（数量、杠杆、参考价格必须为正）。"""

    name = "order_basic_sanity"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.quantity <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="INVALID_QUANTITY",
                severity=RiskEventSeverity.WARNING,
                reason="下单数量必须大于 0",
            )
        if intent.leverage < ONE:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="INVALID_LEVERAGE",
                severity=RiskEventSeverity.WARNING,
                reason="杠杆倍数不能小于 1x",
            )
        if intent.reference_price <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="INVALID_REFERENCE_PRICE",
                severity=RiskEventSeverity.WARNING,
                reason="参考行情价格必须大于 0",
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="ORDER_SANITY_OK")


class PriceDeviationRule(RiskRule):
    """防胖手指规则：限价/条件单价格偏离最新行情超过 X% 时拒绝。"""

    name = "order_price_deviation"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.price is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="MARKET_ORDER_SKIP_DEV")
        if intent.price <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="INVALID_ORDER_PRICE",
                severity=RiskEventSeverity.WARNING,
                reason="委托价格必须大于 0",
            )
        mkt = state.context.market if state.context is not None else None
        anchor = (
            mkt.last_price
            if mkt is not None and mkt.last_price is not None and mkt.last_price > ZERO
            else intent.reference_price
        )
        dev_pct = (abs(intent.price - anchor) / anchor) * HUNDRED
        limit_pct = _cfg(state).max_price_deviation_pct
        if dev_pct > limit_pct:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="PRICE_DEVIATION_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"委托价格 {intent.price} 偏离最新价 {anchor} 达 {dev_pct:.2f}%，"
                    f"超过防胖手指阈值 {limit_pct:.2f}%"
                ),
                metrics={
                    "deviation_pct": format(dev_pct, "f"),
                    "max_deviation_pct": format(limit_pct, "f"),
                },
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="PRICE_DEVIATION_OK")


class MaxSingleNotionalRule(RiskRule):
    """单笔最大名义价值检查：超出上限时支持缩量 REDUCE，否则 REJECT。"""

    name = "order_max_single_notional"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_NOTIONAL")
        cfg = _cfg(state)
        max_notional = cfg.max_single_notional_usdt
        if max_notional is None or max_notional <= ZERO:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SINGLE_NOTIONAL_UNLIMITED")

        px = _exec_price(intent)
        notional = px * intent.quantity
        if notional <= max_notional:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SINGLE_NOTIONAL_OK")

        if cfg.allow_quantity_reduction and px > ZERO:
            reduced_qty = (max_notional / px).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
            if reduced_qty > ZERO:
                return RuleVerdict(
                    action=RiskRuleAction.REDUCE,
                    rule_code="SINGLE_NOTIONAL_REDUCED",
                    severity=RiskEventSeverity.WARNING,
                    reason=(
                        f"单笔名义价值 {notional:.2f}U 超过上限 {max_notional:.2f}U，"
                        f"风控已将数量缩减至 {reduced_qty}"
                    ),
                    new_quantity=reduced_qty,
                    metrics={
                        "original_notional": format(notional, "f"),
                        "max_notional": format(max_notional, "f"),
                    },
                )

        return RuleVerdict(
            action=RiskRuleAction.REJECT,
            rule_code="MAX_SINGLE_NOTIONAL_EXCEEDED",
            severity=RiskEventSeverity.WARNING,
            reason=f"单笔名义价值 {notional:.2f}U 超过上限 {max_notional:.2f}U",
        )


class SlippageLimitRule(RiskRule):
    """订单预期滑点上限检查。"""

    name = "order_slippage_limit"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="NO_ORDERBOOK_SKIP_SLIPPAGE")
        intent = state.working_intent
        mkt = state.context.market
        cfg = state.context.config

        slippage_pct = mkt.expected_slippage_pct
        if slippage_pct is None:
            anchor = (
                mkt.last_price
                if mkt.last_price is not None and mkt.last_price > ZERO
                else intent.reference_price
            )
            if intent.order_type == OrderType.MARKET:
                fill_px = mkt.best_ask if intent.side == OrderSide.BUY else mkt.best_bid
                if fill_px is not None and fill_px > ZERO and anchor > ZERO:
                    slippage_pct = (abs(fill_px - anchor) / anchor) * HUNDRED
            elif intent.price is not None:
                # 限价吃单穿盘时计算相对参考价的预期滑点
                if (
                    intent.side == OrderSide.BUY
                    and mkt.best_ask is not None
                    and intent.price >= mkt.best_ask
                    and anchor > ZERO
                ):
                    slippage_pct = ((mkt.best_ask - anchor) / anchor) * HUNDRED
                elif (
                    intent.side == OrderSide.SELL
                    and mkt.best_bid is not None
                    and intent.price <= mkt.best_bid
                    and anchor > ZERO
                ):
                    slippage_pct = ((anchor - mkt.best_bid) / anchor) * HUNDRED

        if slippage_pct is not None and slippage_pct > cfg.max_slippage_pct:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="SLIPPAGE_LIMIT_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"预估滑点 {slippage_pct:.2f}% 超过上限 {cfg.max_slippage_pct:.2f}%，已拒绝下单"
                ),
                metrics={"slippage_pct": format(slippage_pct, "f")},
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SLIPPAGE_OK")


class PrecisionAndMinNotionalRule(RiskRule):
    """精度对齐（step/tick size 向下取整）及最小数量/最小名义价值校验。"""

    name = "order_precision_and_min_notional"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="NO_MARKET_SPEC")
        intent = state.working_intent
        mkt = state.context.market

        new_qty = intent.quantity
        new_price = intent.price
        changed = False

        if mkt.step_size is not None and mkt.step_size > ZERO:
            q_qty = _align_to_step(new_qty, mkt.step_size)
            if q_qty != new_qty:
                new_qty = q_qty
                changed = True

        if new_price is not None and mkt.tick_size is not None and mkt.tick_size > ZERO:
            q_px = _align_to_step(new_price, mkt.tick_size)
            if q_px != new_price:
                new_price = q_px
                changed = True

        if new_qty <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="PRECISION_ROUNDED_TO_ZERO",
                severity=RiskEventSeverity.WARNING,
                reason="按交易对步长精度取整后数量为 0，已拒绝下单",
            )
        if mkt.min_amount > ZERO and new_qty < mkt.min_amount:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="BELOW_MIN_AMOUNT",
                severity=RiskEventSeverity.WARNING,
                reason=f"取整后数量 {new_qty} 低于交易对最小下单量 {mkt.min_amount}",
            )

        px = new_price if new_price is not None else intent.reference_price
        notional = new_qty * px
        if mkt.min_notional > ZERO and notional < mkt.min_notional:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="BELOW_MIN_NOTIONAL",
                severity=RiskEventSeverity.WARNING,
                reason=f"下单名义价值 {notional:.4f}U 低于最小下单额 {mkt.min_notional}U",
            )

        if changed:
            return RuleVerdict(
                action=RiskRuleAction.REDUCE,
                rule_code="PRECISION_ALIGNED",
                severity=RiskEventSeverity.INFO,
                reason=f"已按 step_size/tick_size 自动对齐数量 {new_qty} 与价格 {new_price}",
                new_quantity=new_qty,
                new_price=new_price,
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="PRECISION_OK")


# ======================================================================
# 2. 仓位级规则
# ======================================================================
class StopLossRequiredRule(RiskRule):
    """开仓止损硬校验：开仓必须附带止损价，未附带且提供 ATR 时由系统自动补充。"""

    name = "position_stop_loss_required"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_SL")

        entry = _exec_price(intent)
        if intent.stop_loss_price is not None:
            if intent.stop_loss_price <= ZERO:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="INVALID_STOP_LOSS",
                    severity=RiskEventSeverity.WARNING,
                    reason="止损价格必须大于 0",
                )
            if intent.side == OrderSide.BUY and intent.stop_loss_price >= entry:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="INVALID_STOP_LOSS_DIRECTION",
                    severity=RiskEventSeverity.WARNING,
                    reason=f"多单止损价 {intent.stop_loss_price} 必须低于开仓价 {entry}",
                )
            if intent.side == OrderSide.SELL and intent.stop_loss_price <= entry:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="INVALID_STOP_LOSS_DIRECTION",
                    severity=RiskEventSeverity.WARNING,
                    reason=f"空单止损价 {intent.stop_loss_price} 必须高于开仓价 {entry}",
                )
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="STOP_LOSS_OK")

        # 未附带止损时尝试按 ATR 自动补充
        mkt = state.context.market if state.context is not None else None
        cfg = _cfg(state)
        if mkt is not None and mkt.atr is not None and mkt.atr > ZERO:
            dist = mkt.atr * cfg.atr_stop_multiplier
            auto_sl = entry - dist if intent.side == OrderSide.BUY else entry + dist
            if mkt.tick_size is not None and mkt.tick_size > ZERO:
                auto_sl = _align_to_step(auto_sl, mkt.tick_size)
            if auto_sl > ZERO:
                return RuleVerdict(
                    action=RiskRuleAction.REDUCE,
                    rule_code="STOP_LOSS_AUTO_ATR",
                    severity=RiskEventSeverity.INFO,
                    reason=(
                        f"未附带止损，系统已按 {cfg.atr_stop_multiplier}x ATR "
                        f"自动补充止损价 {auto_sl}"
                    ),
                    new_quantity=intent.quantity,
                    new_stop_loss_price=auto_sl,
                )

        if state.enforce_stop_loss:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="MISSING_STOP_LOSS",
                severity=RiskEventSeverity.WARNING,
                reason="开仓订单必须附带止损价格（或提供有效 ATR 由系统自动补充）",
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="STOP_LOSS_OPTIONAL_OK")


class MaxLeverageAndModeRule(RiskRule):
    """模式杠杆上限、极限模式硬约束（≤200U+风险告知）与策略白名单检查。"""

    name = "position_mode_and_leverage"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_MODE")

        policy = state.policy
        account = state.account
        if policy.mode == TradingMode.EXTREME:
            if not policy.extreme_mode_enabled or not policy.extreme_risk_acknowledged:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="EXTREME_MODE_NOT_ACKNOWLEDGED",
                    severity=RiskEventSeverity.CRITICAL,
                    reason="极限模式默认关闭，必须显式启用并签署高风险告知书",
                )
            if account.current_equity_usdt > policy.max_extreme_equity_usdt:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="EXTREME_EQUITY_EXCEEDED",
                    severity=RiskEventSeverity.CRITICAL,
                    reason=(
                        f"极限模式仅限账户权益 ≤ {policy.max_extreme_equity_usdt}U，"
                        f"当前权益为 {account.current_equity_usdt}U"
                    ),
                )

        if (
            policy.allowed_strategies
            and intent.strategy_code
            and intent.strategy_code not in policy.allowed_strategies
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="STRATEGY_NOT_ALLOWED",
                severity=RiskEventSeverity.WARNING,
                reason=f"当前交易模式不允许运行策略 {intent.strategy_code}",
            )

        if intent.leverage > policy.max_leverage:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="MAX_LEVERAGE_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=f"请求杠杆 {intent.leverage}x 超过模式上限 {policy.max_leverage}x",
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="MODE_LEVERAGE_OK")


class LiquidationDistanceRule(RiskRule):
    """仓位级预估强平价距离检查：避免开仓即接近强平危险区。"""

    name = "position_liquidation_distance"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only or intent.market_type == MarketType.SPOT or intent.leverage <= ONE:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SPOT_OR_1X_SKIP_LIQ")

        entry = _exec_price(intent)
        mkt = state.context.market if state.context is not None else None
        cfg = _cfg(state)
        mmr = mkt.maint_margin_rate if mkt is not None else Decimal("0.005")

        if mkt is not None and mkt.estimated_liquidation_price is not None:
            est_liq = mkt.estimated_liquidation_price
        elif intent.side == OrderSide.BUY:
            est_liq = entry * max(ZERO, ONE - (ONE / intent.leverage) + mmr)
        else:
            est_liq = entry * (ONE + (ONE / intent.leverage) - mmr)

        dist_pct = (abs(entry - est_liq) / entry) * HUNDRED
        if dist_pct < cfg.min_liquidation_distance_pct:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="LIQUIDATION_DISTANCE_TOO_CLOSE",
                severity=RiskEventSeverity.CRITICAL,
                reason=(
                    f"预估强平价距离仅 {dist_pct:.2f}%，低于安全阈值 "
                    f"{cfg.min_liquidation_distance_pct:.2f}%"
                ),
                metrics={
                    "est_liq_price": format(est_liq, "f"),
                    "liq_distance_pct": format(dist_pct, "f"),
                },
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="LIQUIDATION_DISTANCE_OK")


# ======================================================================
# 3. 机器人级规则
# ======================================================================
class BotMaxPositionsRule(RiskRule):
    """机器人最大同时持仓币种数检查。"""

    name = "bot_max_positions"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_BOT_MAX_POS")
        cfg = state.context.config
        bot = state.context.bot
        if cfg.max_open_positions is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="BOT_MAX_POS_UNLIMITED")

        sym = state.working_intent.symbol
        existing_pos = bot.open_position_symbols.get(sym, ZERO)
        if existing_pos == ZERO and bot.open_positions_count >= cfg.max_open_positions:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="BOT_MAX_POSITIONS_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"机器人当前持仓数 {bot.open_positions_count} 已达上限 "
                    f"{cfg.max_open_positions}，禁止开立新币种仓位"
                ),
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="BOT_MAX_POS_OK")


class BotMaxAddLayersRule(RiskRule):
    """马丁/网格类同向加仓最大层数检查。"""

    name = "bot_max_add_layers"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_BOT_ADD_LAYERS")
        cfg = state.context.config
        bot = state.context.bot
        if cfg.max_add_layers is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="BOT_ADD_LAYERS_UNLIMITED")

        sym = state.working_intent.symbol
        pos = bot.open_position_symbols.get(sym, ZERO)
        is_same_side_add = (pos > ZERO and state.working_intent.side == OrderSide.BUY) or (
            pos < ZERO and state.working_intent.side == OrderSide.SELL
        )
        layers = bot.add_layers_by_symbol.get(sym, 0)
        if is_same_side_add and layers >= cfg.max_add_layers:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="BOT_MAX_ADD_LAYERS_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=f"{sym} 同向加仓已达最大层数 {cfg.max_add_layers}，禁止继续加仓",
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="BOT_ADD_LAYERS_OK")


class DynamicPositionSafetyRule(RiskRule):
    """智能仓位安全红线：禁止无保护亏损加仓与浮亏加杠杆硬扛，金字塔加仓必须先推真保本止损。"""

    name = "bot_dynamic_position_safety"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_DYNAMIC_OK")

        meta = dict(intent.metadata or {})
        bot = state.context.bot if state.context is not None else None
        sym = intent.symbol
        pos = bot.open_position_symbols.get(sym, ZERO) if bot is not None else ZERO
        is_same_side_add = (pos > ZERO and intent.side == OrderSide.BUY) or (
            pos < ZERO and intent.side == OrderSide.SELL
        )
        net_pnl = (
            bot.open_position_net_pnl_by_symbol.get(sym)
            if bot is not None
            else None
        )
        if net_pnl is None and "net_pnl_usdt" in meta:
            net_pnl = Decimal(str(meta["net_pnl_usdt"]))

        # 1. 严禁浮亏同向摊平（仅专门策略 martingale_capped 在自身层数与总止损内例外）
        if is_same_side_add and net_pnl is not None and net_pnl < ZERO:
            if intent.strategy_code != "martingale_capped":
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="UNPROTECTED_LOSS_AVERAGING_FORBIDDEN",
                    severity=RiskEventSeverity.CRITICAL,
                    reason=(
                        f"{sym} 当前扣费后净浮亏 {net_pnl:.2f}U，智能仓位安全红线严禁在亏损状态自动加仓摊平成本"
                    ),
                )

        # 2. 金字塔浮盈加仓必须具备真实保本止损保护且净利 > 0
        if bool(meta.get("is_pyramid_add")):
            be_protected = bool(meta.get("breakeven_protected")) or (
                bot is not None and sym in bot.breakeven_protected_symbols
            )
            if not be_protected or (net_pnl is not None and net_pnl <= ZERO):
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="PYRAMID_WITHOUT_BREAKEVEN_FORBIDDEN",
                    severity=RiskEventSeverity.CRITICAL,
                    reason="浮盈金字塔加仓必须满足扣费净利>0且原仓位止损已推至真实保本价之上",
                )

        # 3. 严禁在持仓浮亏或刚止损时提高杠杆
        if meta.get("leverage_change_requested") == "increase":
            if not bool(meta.get("auto_increase_leverage_enabled")):
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="LEVERAGE_INCREASE_DISABLED",
                    severity=RiskEventSeverity.WARNING,
                    reason="安全限额加杠杆默认关闭，需用户主动开启后方可申请",
                )
            has_underwater = (net_pnl is not None and net_pnl < ZERO) or (
                bot is not None and any(v < ZERO for v in bot.open_position_net_pnl_by_symbol.values())
            )
            if has_underwater:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="LEVERAGE_INCREASE_DURING_LOSS_FORBIDDEN",
                    severity=RiskEventSeverity.CRITICAL,
                    reason="严禁在持仓浮亏状态上调杠杆释放保证金硬扛亏损",
                )
            if (bot is not None and bot.consecutive_losses > 0) or bool(meta.get("recently_stopped_out")):
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="LEVERAGE_INCREASE_POST_LOSS_FORBIDDEN",
                    severity=RiskEventSeverity.CRITICAL,
                    reason="近期发生止损或连亏后禁止上调杠杆",
                )

        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="DYNAMIC_POSITION_SAFETY_OK")


class BotConsecutiveLossesRule(RiskRule):
    """连续亏损 N 次后拒绝新开仓并标记自动暂停机器人。"""

    name = "bot_consecutive_losses"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_CONSECUTIVE_LOSS")
        cfg = state.context.config
        bot = state.context.bot
        if (
            cfg.max_consecutive_losses is not None
            and bot.consecutive_losses >= cfg.max_consecutive_losses
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="BOT_CONSECUTIVE_LOSSES_PAUSED",
                severity=RiskEventSeverity.CRITICAL,
                reason=(
                    f"机器人连续亏损 {bot.consecutive_losses} 次已达上限 "
                    f"{cfg.max_consecutive_losses}，已拒绝开仓并触发自动暂停"
                ),
                auto_pause_bot=True,
                metrics={"consecutive_losses": str(bot.consecutive_losses)},
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="BOT_CONSECUTIVE_LOSS_OK")


class BotMaxDailyTradesRule(RiskRule):
    """机器人单日最大交易次数限制。"""

    name = "bot_max_daily_trades"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_DAILY_TRADES")
        cfg = state.context.config
        bot = state.context.bot
        if cfg.max_daily_trades is not None and bot.daily_trades_count >= cfg.max_daily_trades:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="BOT_MAX_DAILY_TRADES_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"机器人今日交易次数 {bot.daily_trades_count} 已达上限 {cfg.max_daily_trades}"
                ),
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="BOT_DAILY_TRADES_OK")


# ======================================================================
# 4. 账户级规则
# ======================================================================
class DailyLossCircuitBreakerRule(RiskRule):
    """账户日亏损熔断（不可关闭）。"""

    name = "account_daily_loss_circuit_breaker"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_DAILY_CB")
        daily_loss = state.account.daily_loss_pct
        limit = state.policy.daily_loss_limit_pct
        if daily_loss >= limit:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="DAILY_LOSS_CIRCUIT_BREAKER",
                severity=RiskEventSeverity.CRITICAL,
                reason=(
                    f"当日亏损 {daily_loss:.2f}% 已触及日亏损熔断线 {limit:.2f}%，已禁止新开仓"
                ),
                circuit_break=True,
                metrics={"daily_loss_pct": format(daily_loss, "f")},
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="DAILY_LOSS_OK")


class MaxDrawdownCircuitBreakerRule(RiskRule):
    """账户权益高水位线总回撤熔断（不可关闭）。"""

    name = "account_max_drawdown_circuit_breaker"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_DD_CB")
        drawdown = state.account.total_drawdown_pct
        limit = state.policy.max_drawdown_limit_pct
        if drawdown >= limit:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="MAX_DRAWDOWN_CIRCUIT_BREAKER",
                severity=RiskEventSeverity.CRITICAL,
                reason=(f"总回撤 {drawdown:.2f}% 已触及总回撤熔断线 {limit:.2f}%，已禁止新开仓"),
                circuit_break=True,
                metrics={"total_drawdown_pct": format(drawdown, "f")},
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="MAX_DRAWDOWN_OK")


class SingleTradeRiskRule(RiskRule):
    """单笔风险敞口检查：超限时按配置选择缩量 REDUCE 或直接 REJECT。"""

    name = "account_single_trade_risk"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_RISK_PCT")

        equity = state.account.current_equity_usdt
        if equity <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="INSUFFICIENT_EQUITY",
                severity=RiskEventSeverity.WARNING,
                reason="账户可用权益必须大于 0",
            )

        px = _exec_price(intent)
        notional = px * intent.quantity
        if intent.stop_loss_price is not None and intent.stop_loss_price > ZERO:
            unit_risk = abs(px - intent.stop_loss_price)
        else:
            unit_risk = px / intent.leverage
        risk_usdt = unit_risk * intent.quantity
        max_risk_usdt = (equity * state.policy.risk_per_trade_pct) / HUNDRED

        if risk_usdt <= max_risk_usdt:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SINGLE_TRADE_RISK_OK")

        cfg = _cfg(state)
        if cfg.allow_risk_reduction and unit_risk > ZERO:
            reduced_qty = (max_risk_usdt / unit_risk).quantize(
                Decimal("0.00000001"), rounding=ROUND_DOWN
            )
            if reduced_qty > ZERO:
                return RuleVerdict(
                    action=RiskRuleAction.REDUCE,
                    rule_code="SINGLE_TRADE_RISK_REDUCED",
                    severity=RiskEventSeverity.WARNING,
                    reason=(
                        f"单笔风险 {risk_usdt:.2f}U 超限 {max_risk_usdt:.2f}U，"
                        f"已缩量至 {reduced_qty}"
                    ),
                    new_quantity=reduced_qty,
                    metrics={
                        "estimated_risk_usdt": format(risk_usdt, "f"),
                        "max_risk_usdt": format(max_risk_usdt, "f"),
                        "notional_usdt": format(notional, "f"),
                    },
                )

        return RuleVerdict(
            action=RiskRuleAction.REJECT,
            rule_code="SINGLE_TRADE_RISK_EXCEEDED",
            severity=RiskEventSeverity.WARNING,
            reason=(
                f"单笔风险敞口 {risk_usdt:.4f}U 超过模式上限 {max_risk_usdt:.4f}U "
                f"({state.policy.risk_per_trade_pct}%)"
            ),
            metrics={
                "estimated_risk_usdt": format(risk_usdt, "f"),
                "max_risk_usdt": format(max_risk_usdt, "f"),
            },
        )


class AccountExposureRule(RiskRule):
    """账户总敞口上限与跨机器人同币种合并敞口限制。"""

    name = "account_merged_exposure"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_EXPOSURE_CHECK")

        intent = state.working_intent
        cfg = state.context.config
        exp = state.context.exposure
        px = _exec_price(intent)
        order_notional = px * intent.quantity

        # 1. 同账户多机器人同币种合并敞口
        if cfg.max_symbol_exposure_usdt is not None:
            cur_sym = exp.merged_symbol_exposure_usdt
            if cur_sym + order_notional > cfg.max_symbol_exposure_usdt:
                room = cfg.max_symbol_exposure_usdt - cur_sym
                if cfg.allow_quantity_reduction and room > ZERO and px > ZERO:
                    reduced_qty = (room / px).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
                    if reduced_qty > ZERO:
                        return RuleVerdict(
                            action=RiskRuleAction.REDUCE,
                            rule_code="CROSS_BOT_SYMBOL_EXPOSURE_REDUCED",
                            severity=RiskEventSeverity.WARNING,
                            reason=(
                                f"同账户多机器人合并 {intent.symbol} 敞口将超限，"
                                f"已将本单缩量至 {reduced_qty}"
                            ),
                            new_quantity=reduced_qty,
                        )
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="CROSS_BOT_SYMBOL_EXPOSURE_EXCEEDED",
                    severity=RiskEventSeverity.CRITICAL,
                    reason=(
                        f"同账户多机器人合并 {intent.symbol} 敞口 "
                        f"({cur_sym + order_notional:.2f}U) "
                        f"超过上限 {cfg.max_symbol_exposure_usdt:.2f}U"
                    ),
                )

        # 2. 账户总敞口上限
        if cfg.max_total_exposure_usdt is not None:
            cur_tot = exp.total_exposure_usdt
            if cur_tot + order_notional > cfg.max_total_exposure_usdt:
                room = cfg.max_total_exposure_usdt - cur_tot
                if cfg.allow_quantity_reduction and room > ZERO and px > ZERO:
                    reduced_qty = (room / px).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
                    if reduced_qty > ZERO:
                        return RuleVerdict(
                            action=RiskRuleAction.REDUCE,
                            rule_code="ACCOUNT_TOTAL_EXPOSURE_REDUCED",
                            severity=RiskEventSeverity.WARNING,
                            reason=f"账户总敞口将超限，已将本单缩量至 {reduced_qty}",
                            new_quantity=reduced_qty,
                        )
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="ACCOUNT_TOTAL_EXPOSURE_EXCEEDED",
                    severity=RiskEventSeverity.CRITICAL,
                    reason=(
                        f"账户总敞口 ({cur_tot + order_notional:.2f}U) "
                        f"超过上限 {cfg.max_total_exposure_usdt:.2f}U"
                    ),
                )

        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="EXPOSURE_OK")


# ======================================================================
# 5. 平台级规则
# ======================================================================
class GlobalEmergencyStopRule(RiskRule):
    """平台级全局紧急停止开关（后台管理端可实时启停）。"""

    name = "platform_global_emergency_stop"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="NO_PLATFORM_STATE")
        plat = state.context.platform
        if plat.global_emergency_stop:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="PLATFORM_GLOBAL_EMERGENCY_STOP",
                severity=RiskEventSeverity.CRITICAL,
                reason=plat.emergency_stop_reason,
                circuit_break=True,
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="GLOBAL_EMERGENCY_STOP_OFF")


class ExchangePausedRule(RiskRule):
    """交易所异常状态拦截：当某交易所被平台标记异常暂停时拒绝下单。"""

    name = "platform_exchange_health"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="NO_EXCHANGE_HEALTH")
        ex_name = state.working_intent.exchange.value
        if ex_name in state.context.platform.paused_exchanges:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="PLATFORM_EXCHANGE_PAUSED",
                severity=RiskEventSeverity.CRITICAL,
                reason=f"交易所 {ex_name} 处于异常维护暂停状态，暂禁提交订单",
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="EXCHANGE_HEALTHY")


class ForbiddenSymbolRule(RiskRule):
    """质量过滤/下架/平台黑名单禁交易标的拦截规则（允许 reduce_only 平仓）。"""

    name = "platform_forbidden_symbol"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_FORBIDDEN_CHECK")
        forbidden = state.context.platform.forbidden_symbols
        sym = state.working_intent.symbol.upper()
        ex_sym = f"{state.working_intent.exchange.value.lower()}:{sym}"
        if sym in forbidden or ex_sym in forbidden:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="PLATFORM_FORBIDDEN_SYMBOL",
                severity=RiskEventSeverity.CRITICAL,
                reason=f"标的 {state.working_intent.symbol} 已被雷达质量过滤或风控黑名单禁止开仓",
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SYMBOL_PERMITTED")


class ExtremeMarketCircuitRule(RiskRule):
    """极端行情全平台熔断（如 BTC 5 分钟涨跌幅超阈值时全平台禁止开新仓）。"""

    name = "platform_extreme_market_circuit"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        if state.context is None or state.working_intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="SKIP_EXTREME_MKT")
        plat = state.context.platform
        move = abs(plat.btc_5m_change_pct)
        if plat.extreme_market_threshold_pct > ZERO and move >= plat.extreme_market_threshold_pct:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="PLATFORM_EXTREME_MARKET_CIRCUIT_BREAK",
                severity=RiskEventSeverity.CRITICAL,
                reason=(
                    f"BTC 5 分钟剧烈波动 {plat.btc_5m_change_pct:+.2f}% 已达全平台熔断线 "
                    f"±{plat.extreme_market_threshold_pct:.2f}%，全平台禁止开新仓"
                ),
                circuit_break=True,
                metrics={"btc_5m_change_pct": format(plat.btc_5m_change_pct, "f")},
            )
        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="MARKET_VOLATILITY_NORMAL")


# ======================================================================
# 6. 合规级规则
# ======================================================================
def _build_exchange_stp_params(exchange: ExchangeId, stp_mode: str) -> dict[str, str]:
    """根据交易所适配器映射官方 Self-Trade Prevention 参数。"""
    if exchange == ExchangeId.OKX:
        return {"stpMode": stp_mode}
    if exchange == ExchangeId.BINANCE:
        mapping = {
            "cancel_maker": "EXPIRE_MAKER",
            "cancel_taker": "EXPIRE_TAKER",
            "cancel_both": "EXPIRE_BOTH",
        }
        return {"selfTradePreventionMode": mapping.get(stp_mode, "EXPIRE_MAKER")}
    return {"stpMode": stp_mode}


def _orders_cross_price(intent: OrderIntent, other: RestingOrderRef) -> bool:
    if intent.side == other.side:
        return False
    if (
        intent.order_type == OrderType.MARKET
        or other.order_type == OrderType.MARKET
        or intent.price is None
        or other.price is None
    ):
        return True
    if intent.side == OrderSide.BUY and intent.price >= other.price:
        return True
    return bool(intent.side == OrderSide.SELL and intent.price <= other.price)


class SelfTradePreventionRule(RiskRule):
    """合规级反自成交检测（同账户及同用户跨账户/跨机器人检测 + 注入交易所 STP 参数）。"""

    name = "compliance_self_trade_prevention"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        cfg = _cfg(state)
        all_orders: list[RestingOrderRef] = list(state.resting_orders)
        if state.context is not None and cfg.check_cross_account_self_trade:
            all_orders.extend(state.context.cross_account_orders)

        for order in all_orders:
            if order.symbol != intent.symbol:
                continue
            if order.exchange is not None and order.exchange != intent.exchange:
                continue
            same_cred = order.credential_id == intent.credential_id
            same_user_cross_acct = (
                cfg.check_cross_account_self_trade
                and order.user_id is not None
                and order.user_id == intent.user_id
            )
            if not (same_cred or same_user_cross_acct):
                continue
            if _orders_cross_price(intent, order):
                scope = "同账户" if same_cred else "同用户跨账户/跨机器人"
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="SELF_TRADE_PREVENTED",
                    severity=RiskEventSeverity.CRITICAL,
                    reason=(
                        f"检测到{scope}同标的反向挂单穿价冲突（订单 {order.order_id}），"
                        "已拦截潜在自成交/对敲行为"
                    ),
                    metrics={"conflicting_order_id": order.order_id, "scope": scope},
                )

        stp_params = _build_exchange_stp_params(intent.exchange, cfg.stp_mode)
        return RuleVerdict(
            action=RiskRuleAction.ALLOW,
            rule_code="SELF_TRADE_CHECK_PASSED",
            stp_params=stp_params,
        )


class EarnSchemePolicyRule(RiskRule):
    """8 大赚U方案与资金仓隔离硬风控规则（冷静期/回撤阶梯/保险箱/L0-L4 物理边界）。"""

    name = "vault_and_earn_scheme_guard"

    def evaluate(self, state: RiskChainState) -> RuleVerdict:
        intent = state.working_intent
        if intent.reduce_only:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="REDUCE_ONLY_SKIP_SCHEME")

        vault = state.context.vault if state.context is not None else None
        if vault is None:
            return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="NO_VAULT_CONTEXT")

        spec = EARN_SCHEME_PRESETS[vault.scheme_code]
        now_dt = utc_now()

        if vault.status == VaultStatus.COOLING_DOWN or (
            vault.cooldown_until is not None and now_dt < ensure_utc(vault.cooldown_until)
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_IN_COOLDOWN",
                severity=RiskEventSeverity.CRITICAL,
                circuit_break=True,
                auto_pause_bot=True,
                reason="资金仓处于冷静期锁定状态，禁止一切开新仓或加仓操作",
            )

        if spec.requires_risk_disclosure and not vault.risk_acknowledged:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="L4_RISK_DISCLOSURE_REQUIRED",
                severity=RiskEventSeverity.CRITICAL,
                reason=f"{spec.label_zh} 必须先签署高风险告知确认",
            )

        if (
            spec.max_equity_usdt is not None
            and vault.current_equity_usdt > spec.max_equity_usdt
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_SCHEME_EQUITY_EXCEEDED",
                severity=RiskEventSeverity.CRITICAL,
                reason=(
                    f"{spec.label_zh} 物理隔离权益上限为 {spec.max_equity_usdt}U，"
                    f"当前为 {vault.current_equity_usdt}U"
                ),
            )

        if vault.daily_loss_pct >= spec.daily_loss_limit_pct:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_DAILY_LOSS_CIRCUIT_BREAKER",
                severity=RiskEventSeverity.CRITICAL,
                circuit_break=True,
                auto_pause_bot=True,
                reason=(
                    f"{spec.label_zh} 日亏损 {vault.daily_loss_pct:.2f}% 触及方案熔断上限 "
                    f"{spec.daily_loss_limit_pct}%"
                ),
            )

        dd_pct = vault.drawdown_pct
        if dd_pct >= spec.max_drawdown_limit_pct:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_MAX_DRAWDOWN_CIRCUIT_BREAKER",
                severity=RiskEventSeverity.CRITICAL,
                circuit_break=True,
                auto_pause_bot=True,
                reason=(
                    f"{spec.label_zh} 总回撤 {dd_pct:.2f}% 触及方案熔断上限 "
                    f"{spec.max_drawdown_limit_pct}%"
                ),
            )

        dd_mult = compute_drawdown_leverage_multiplier(dd_pct)
        if dd_mult <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_DRAWDOWN_CLOSE_ONLY",
                severity=RiskEventSeverity.CRITICAL,
                circuit_break=True,
                auto_pause_bot=True,
                reason=(
                    f"资金仓回撤达 {dd_pct:.2f}%（>=30% 阶梯阈值），触发只允许平仓硬保护"
                ),
            )

        eff_max_lev = max(ONE, min(spec.max_leverage, state.policy.max_leverage) * dd_mult)
        if intent.leverage > eff_max_lev:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_DRAWDOWN_LEVERAGE_CAPPED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"受方案与回撤阶梯约束（当前回撤 {dd_pct:.2f}%），"
                    f"最大允许杠杆降至 {eff_max_lev}x，请求杠杆 {intent.leverage}x 被拒绝"
                ),
            )

        if spec.spot_only and (intent.market_type != MarketType.SPOT or intent.leverage > ONE):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="SCHEME_SPOT_ONLY",
                severity=RiskEventSeverity.WARNING,
                reason=f"{spec.label_zh} 严格限定仅做 1x 现货交易",
            )

        if spec.whitelist_only and not vault.is_whitelist_symbol:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="SCHEME_WHITELIST_ONLY",
                severity=RiskEventSeverity.WARNING,
                reason=f"{spec.label_zh} 仅允许主流高流动性白名单币池",
            )

        if spec.option_buyer_only and (
            intent.market_type != MarketType.OPTION or intent.side != OrderSide.BUY
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="L4_OPTION_BUYER_ONLY",
                severity=RiskEventSeverity.CRITICAL,
                reason="期权彩票型子模式严格限制仅作期权买方（Buy Option），绝不允许裸卖期权",
            )

        if spec.forbid_loss_averaging and vault.existing_symbol_unrealized_pnl_usdt < ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="L4_LOSS_AVERAGING_FORBIDDEN",
                severity=RiskEventSeverity.CRITICAL,
                reason="L4 浮盈滚仓严格禁止亏损加仓（当前标的存在未实现浮亏）",
            )

        if spec.zero_directional_net_exposure:
            if intent.leverage > ONE:
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="L0_NO_LEVERAGE",
                    severity=RiskEventSeverity.CRITICAL,
                    reason="L0 零杠杆固收宝严禁使用任何杠杆",
                )
            if vault.current_net_exposure_pct > ZERO and not intent.metadata.get("hedged_leg"):
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="L0_ZERO_NET_EXPOSURE",
                    severity=RiskEventSeverity.CRITICAL,
                    reason="L0 零杠杆固收宝禁止任何净方向性暴露",
                )
            if (
                spec.max_option_delta is not None
                and vault.option_delta is not None
                and abs(vault.option_delta) > spec.max_option_delta
            ):
                return RuleVerdict(
                    action=RiskRuleAction.REJECT,
                    rule_code="L0_OPTION_DELTA_EXCEEDED",
                    severity=RiskEventSeverity.WARNING,
                    reason=f"L0 备兑看涨期权 Delta 须 ≤ {spec.max_option_delta}",
                )

        if (
            spec.max_net_exposure_deviation_pct is not None
            and not spec.zero_directional_net_exposure
            and vault.current_net_exposure_pct > spec.max_net_exposure_deviation_pct
            and not intent.metadata.get("hedged_leg")
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="SCHEME_NET_EXPOSURE_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"{spec.label_zh} 净敞口偏差 {vault.current_net_exposure_pct}% "
                    f"超出上限 {spec.max_net_exposure_deviation_pct}%"
                ),
            )

        if (
            spec.min_liquidation_distance_pct is not None
            and vault.liquidation_distance_pct is not None
            and vault.liquidation_distance_pct < spec.min_liquidation_distance_pct
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="SCHEME_LIQUIDATION_DISTANCE_LOW",
                severity=RiskEventSeverity.CRITICAL,
                reason=(
                    f"{spec.label_zh} 要求强平预警距离 ≥ {spec.min_liquidation_distance_pct}%，"
                    f"当前仅 {vault.liquidation_distance_pct}%"
                ),
            )

        if (
            spec.max_symbol_weight_pct is not None
            and vault.current_symbol_weight_pct > spec.max_symbol_weight_pct
        ):
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="SCHEME_SYMBOL_WEIGHT_EXCEEDED",
                severity=RiskEventSeverity.WARNING,
                reason=(
                    f"{spec.label_zh} 单币最大仓位占比上限为 {spec.max_symbol_weight_pct}%，"
                    f"当前已达 {vault.current_symbol_weight_pct}%"
                ),
            )

        usable_budget = max(ZERO, vault.available_budget_usdt * vault.safety_cushion_ratio)
        if usable_budget <= ZERO:
            return RuleVerdict(
                action=RiskRuleAction.REJECT,
                rule_code="VAULT_BUDGET_EXHAUSTED",
                severity=RiskEventSeverity.CRITICAL,
                reason="资金仓可用预算为 0（利润保险箱锁定额度不可动用）",
            )

        px = _exec_price(intent)
        if px > ZERO:
            req_margin = (intent.quantity * px) / max(ONE, intent.leverage)
            if req_margin > usable_budget:
                if not _cfg(state).allow_quantity_reduction:
                    return RuleVerdict(
                        action=RiskRuleAction.REJECT,
                        rule_code="VAULT_BUDGET_INSUFFICIENT",
                        severity=RiskEventSeverity.WARNING,
                        reason=f"所需保证金 {req_margin}U 超出资金仓可用预算 {usable_budget}U",
                    )
                reduced_qty = ((usable_budget * max(ONE, intent.leverage)) / px).quantize(
                    Decimal("0.00000001"), rounding=ROUND_DOWN
                )
                if reduced_qty <= ZERO:
                    return RuleVerdict(
                        action=RiskRuleAction.REJECT,
                        rule_code="VAULT_BUDGET_INSUFFICIENT",
                        severity=RiskEventSeverity.WARNING,
                        reason="安全垫/保险箱隔离后可用预算不足最小下单数量",
                    )
                return RuleVerdict(
                    action=RiskRuleAction.REDUCE,
                    rule_code="VAULT_BUDGET_REDUCED",
                    severity=RiskEventSeverity.INFO,
                    reason=(
                        f"受安全垫系数 {vault.safety_cushion_ratio} 与保险箱隔离预算 "
                        f"{usable_budget}U 约束，下单量自动缩减至 {reduced_qty}"
                    ),
                    new_quantity=reduced_qty,
                )

        return RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="EARN_SCHEME_POLICY_OK")


class RiskRuleChain:
    """责任链编排器：按平台->合规->订单->仓位->机器人->账户顺序执行，支持 REDUCE 修改订单。"""

    def __init__(self, rules: list[RiskRule] | None = None) -> None:
        self.rules: list[RiskRule] = rules if rules is not None else self.default_rules()

    @staticmethod
    def default_rules() -> list[RiskRule]:
        return [
            # 1. 平台级紧急拦截
            GlobalEmergencyStopRule(),
            ExchangePausedRule(),
            ForbiddenSymbolRule(),
            ExtremeMarketCircuitRule(),
            # 2. 订单基础与防自成交合规（对开仓与平仓均先确保无对敲）
            OrderBasicSanityRule(),
            SelfTradePreventionRule(),
            # 3. 订单级精细检查
            PriceDeviationRule(),
            SlippageLimitRule(),
            MaxSingleNotionalRule(),
            # 4. 仓位级与资金仓方案保护级
            MaxLeverageAndModeRule(),
            EarnSchemePolicyRule(),
            StopLossRequiredRule(),
            LiquidationDistanceRule(),
            # 5. 机器人级
            BotMaxPositionsRule(),
            BotMaxAddLayersRule(),
            DynamicPositionSafetyRule(),
            BotConsecutiveLossesRule(),
            BotMaxDailyTradesRule(),
            # 6. 账户级
            DailyLossCircuitBreakerRule(),
            MaxDrawdownCircuitBreakerRule(),
            AccountExposureRule(),
            SingleTradeRiskRule(),
            # 7. 最终精度与最小下单额收敛（确保任何 REDUCE 缩量后依然对齐精度与最小额）
            PrecisionAndMinNotionalRule(),
        ]

    def run(self, state: RiskChainState) -> RuleVerdict:
        """按顺序执行全部规则；任一规则 REJECT 立即终止，REDUCE 则更新意图继续传递。"""
        last_verdict = RuleVerdict(action=RiskRuleAction.ALLOW, rule_code="RISK_CHECKS_PASSED")
        for rule in self.rules:
            verdict = rule.evaluate(state)
            state.apply_verdict(rule.name, verdict)
            if verdict.action == RiskRuleAction.REJECT:
                return verdict
            last_verdict = verdict
        return last_verdict
