"""回测高精度撮合模拟器与全量绩效指标引擎（1m精细撮合、滑点、资金费率、强平、全Decimal）。"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import MarketType, OrderSide, OrderStatus, OrderType
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_decimal

from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.execution.shadow import ShadowFill, ShadowPosition
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RestingOrderRef

_MS_PER_HOUR = Decimal("3600000")
_MS_PER_DAY = Decimal("86400000")
_DAYS_PER_YEAR = Decimal("365")


@dataclass(frozen=True, slots=True)
class EquityPoint:
    """净值与回撤曲线采样点（供 ECharts 展示）。"""

    timestamp_ms: int
    equity_usdt: Decimal
    drawdown_pct: Decimal


@dataclass(frozen=True, slots=True)
class DrawdownPoint:
    """回撤曲线采样点（含高水位与回撤持续时长）。"""

    timestamp_ms: int
    drawdown_pct: Decimal
    peak_equity_usdt: Decimal
    duration_hours: Decimal


@dataclass(frozen=True, slots=True)
class MonthlyReturnCell:
    """月度收益热力图单元格。"""

    year: int
    month: int
    label: str
    return_pct: Decimal


@dataclass(frozen=True, slots=True)
class BacktestTradeRecord:
    """完整一轮开平仓交易明细（含持仓时长、费用、资金费与强平标记）。"""

    trade_id: str
    symbol: str
    side: OrderSide
    quantity: Decimal
    entry_price: Decimal
    exit_price: Decimal
    entry_ts_ms: int
    exit_ts_ms: int
    holding_ms: int
    holding_hours: Decimal
    gross_pnl_usdt: Decimal
    fee_usdt: Decimal
    funding_usdt: Decimal
    net_pnl_usdt: Decimal
    return_pct: Decimal
    is_liquidation: bool = False


@dataclass(frozen=True, slots=True)
class FundingSettlementRecord:
    """单次历史资金费率结算流水。"""

    symbol: str
    timestamp_ms: int
    funding_rate: Decimal
    mark_price: Decimal
    position_qty: Decimal
    income_usdt: Decimal


@dataclass(frozen=True, slots=True)
class BacktestPerformanceMetrics:
    """回测完整量化指标汇总（全部使用 Decimal，杜绝 float 精度丢失）。"""

    initial_capital_usdt: Decimal
    final_equity_usdt: Decimal
    net_profit_usdt: Decimal
    total_return_pct: Decimal
    annualized_return_pct: Decimal
    max_drawdown_pct: Decimal
    max_drawdown_duration_bars: int
    max_drawdown_duration_hours: Decimal
    sharpe_ratio: Decimal
    sortino_ratio: Decimal
    calmar_ratio: Decimal
    win_rate_pct: Decimal
    profit_factor: Decimal
    avg_win_loss_ratio: Decimal
    total_trades: int
    closed_trades_count: int
    avg_holding_hours: Decimal
    total_fees_usdt: Decimal
    fee_ratio_pct: Decimal
    funding_income_usdt: Decimal
    liquidations_count: int


@dataclass(slots=True)
class _RestingLimitOrder:
    order_id: str
    intent: OrderIntent
    created_at_ms: int


@dataclass(slots=True)
class _OpenLotTracker:
    side: OrderSide
    quantity: Decimal
    entry_price: Decimal
    entry_ts_ms: int
    leverage: Decimal
    entry_fee_usdt: Decimal = ZERO
    accumulated_funding_usdt: Decimal = ZERO


class BacktestMatchingSimulator:
    """高保真回测撮合器（支持 1m 细粒度路径、动态滑点、历史资金费率结算与强平）。"""

    def __init__(
        self,
        *,
        initial_capital_usdt: Decimal,
        maker_fee_rate: Decimal = Decimal("0.0002"),
        taker_fee_rate: Decimal = Decimal("0.0005"),
        slippage_rate: Decimal = Decimal("0.0003"),
        volume_impact_coeff: Decimal = Decimal("0.05"),
        maint_margin_rate: Decimal = Decimal("0.005"),
        liquidation_fee_rate: Decimal = Decimal("0.005"),
    ) -> None:
        init_cap = to_decimal(initial_capital_usdt)
        self.cash_usdt: Decimal = init_cap
        self.initial_capital_usdt: Decimal = init_cap
        self.peak_equity_usdt: Decimal = init_cap
        self.daily_start_equity_usdt: Decimal = init_cap
        self.maker_fee_rate = to_decimal(maker_fee_rate)
        self.taker_fee_rate = to_decimal(taker_fee_rate)
        self.slippage_rate = to_decimal(slippage_rate)
        self.volume_impact_coeff = to_decimal(volume_impact_coeff)
        self.maint_margin_rate = to_decimal(maint_margin_rate)
        self.liquidation_fee_rate = to_decimal(liquidation_fee_rate)

        self.positions: dict[str, ShadowPosition] = {}
        self._lots: dict[str, _OpenLotTracker] = {}
        self.resting_orders: list[_RestingLimitOrder] = []
        self.fills: list[ShadowFill] = []
        self.trades: list[BacktestTradeRecord] = []
        self.funding_settlements: list[FundingSettlementRecord] = []

        self.realized_pnl_usdt: Decimal = ZERO
        self.total_fees_usdt: Decimal = ZERO
        self.total_funding_income_usdt: Decimal = ZERO
        self.liquidations_count: int = 0

    def get_resting_refs(self) -> tuple[RestingOrderRef, ...]:
        return tuple(
            RestingOrderRef(
                order_id=r.order_id,
                credential_id=r.intent.credential_id,
                user_id=r.intent.user_id,
                exchange=r.intent.exchange,
                bot_id=r.intent.bot_id,
                symbol=r.intent.symbol,
                side=r.intent.side,
                order_type=r.intent.order_type,
                price=r.intent.price,
            )
            for r in self.resting_orders
        )

    def _effective_taker_slippage(self, quantity: Decimal, bar: NormalizedKline | None) -> Decimal:
        """滑点模型：基础固定滑点 + 订单体量占 Bar 成交量冲击（纯 Decimal）。"""
        if bar is None or bar.volume <= ZERO:
            return self.slippage_rate
        part = min(ONE, quantity / bar.volume)
        return self.slippage_rate + (self.volume_impact_coeff * part)

    def submit_order(
        self,
        intent: OrderIntent,
        *,
        best_bid: Decimal,
        best_ask: Decimal,
        ts_ms: int,
        bar: NormalizedKline | None = None,
    ) -> tuple[OrderStatus, ShadowFill | None, str]:
        """提交已通过 LynxShield 审核的订单进入回测撮合。"""
        order_id = f"bt-ord-{uuid.uuid4().hex[:12]}"
        qty = to_decimal(intent.quantity)

        if intent.order_type == OrderType.MARKET:
            slip = self._effective_taker_slippage(qty, bar)
            raw_px = best_ask if intent.side == OrderSide.BUY else best_bid
            fill_px = (
                raw_px * (ONE + slip)
                if intent.side == OrderSide.BUY
                else raw_px * max(ZERO, ONE - slip)
            )
            fill = self._execute_fill(
                order_id=order_id,
                intent=intent,
                fill_price=fill_px,
                fill_qty=qty,
                is_taker=True,
                ts_ms=ts_ms,
            )
            return OrderStatus.FILLED, fill, order_id

        assert intent.price is not None and intent.price > ZERO
        limit_px = to_decimal(intent.price)
        crosses = (intent.side == OrderSide.BUY and limit_px >= best_ask) or (
            intent.side == OrderSide.SELL and limit_px <= best_bid
        )
        if intent.order_type == OrderType.POST_ONLY and crosses:
            return OrderStatus.REJECTED_BY_EXCHANGE, None, order_id

        if crosses:
            fill = self._execute_fill(
                order_id=order_id,
                intent=intent,
                fill_price=best_ask if intent.side == OrderSide.BUY else best_bid,
                fill_qty=qty,
                is_taker=True,
                ts_ms=ts_ms,
            )
            return OrderStatus.FILLED, fill, order_id

        self.resting_orders.append(
            _RestingLimitOrder(order_id=order_id, intent=intent, created_at_ms=ts_ms)
        )
        return OrderStatus.OPEN, None, order_id

    def _apply_trade_accounting(
        self,
        *,
        symbol: str,
        side: OrderSide,
        qty: Decimal,
        fill_price: Decimal,
        fee: Decimal,
        leverage: Decimal,
        ts_ms: int,
        is_liquidation: bool = False,
    ) -> Decimal:
        """更新持仓账本、已实现盈亏并生成完整的开平仓交易明细。"""
        pos = self.positions.setdefault(symbol, ShadowPosition(symbol=symbol))
        lot = self._lots.get(symbol)
        signed_delta = qty if side == OrderSide.BUY else -qty
        old_qty = pos.quantity
        new_qty = old_qty + signed_delta
        realized = ZERO

        if (
            old_qty == ZERO
            or (old_qty > ZERO and signed_delta > ZERO)
            or (old_qty < ZERO and signed_delta < ZERO)
        ):
            total_abs = abs(old_qty) + abs(signed_delta)
            weighted = (abs(old_qty) * pos.avg_entry_price) + (abs(signed_delta) * fill_price)
            pos.avg_entry_price = weighted / total_abs
            pos.quantity = new_qty
            if lot is None:
                self._lots[symbol] = _OpenLotTracker(
                    side=side,
                    quantity=abs(new_qty),
                    entry_price=pos.avg_entry_price,
                    entry_ts_ms=ts_ms,
                    leverage=leverage,
                    entry_fee_usdt=fee,
                )
            else:
                lot.quantity = abs(new_qty)
                lot.entry_price = pos.avg_entry_price
                lot.entry_fee_usdt += fee
        else:
            close_qty = min(abs(old_qty), abs(signed_delta))
            if old_qty > ZERO:
                realized = (fill_price - pos.avg_entry_price) * close_qty
                closed_side = OrderSide.BUY
            else:
                realized = (pos.avg_entry_price - fill_price) * close_qty
                closed_side = OrderSide.SELL

            entry_fee_share = ZERO
            funding_share = ZERO
            entry_ts = ts_ms
            if lot is not None and lot.quantity > ZERO:
                ratio = min(ONE, close_qty / lot.quantity)
                entry_fee_share = lot.entry_fee_usdt * ratio
                funding_share = lot.accumulated_funding_usdt * ratio
                entry_ts = lot.entry_ts_ms
                lot.entry_fee_usdt -= entry_fee_share
                lot.accumulated_funding_usdt -= funding_share
                lot.quantity -= close_qty

            hold_ms = max(0, ts_ms - entry_ts)
            total_trade_fee = entry_fee_share + fee
            net_pnl = realized - total_trade_fee + funding_share
            cost_basis = pos.avg_entry_price * close_qty
            ret_pct = (net_pnl / cost_basis) * HUNDRED if cost_basis > ZERO else ZERO
            self.trades.append(
                BacktestTradeRecord(
                    trade_id=f"bt-tr-{uuid.uuid4().hex[:10]}",
                    symbol=symbol,
                    side=closed_side,
                    quantity=close_qty,
                    entry_price=pos.avg_entry_price,
                    exit_price=fill_price,
                    entry_ts_ms=entry_ts,
                    exit_ts_ms=ts_ms,
                    holding_ms=hold_ms,
                    holding_hours=Decimal(hold_ms) / _MS_PER_HOUR,
                    gross_pnl_usdt=realized,
                    fee_usdt=total_trade_fee,
                    funding_usdt=funding_share,
                    net_pnl_usdt=net_pnl,
                    return_pct=ret_pct,
                    is_liquidation=is_liquidation,
                )
            )

            pos.quantity = new_qty
            if new_qty == ZERO:
                pos.avg_entry_price = ZERO
                self._lots.pop(symbol, None)
            elif (old_qty > ZERO and new_qty < ZERO) or (old_qty < ZERO and new_qty > ZERO):
                # 反手新开仓部分
                pos.avg_entry_price = fill_price
                self._lots[symbol] = _OpenLotTracker(
                    side=side,
                    quantity=abs(new_qty),
                    entry_price=fill_price,
                    entry_ts_ms=ts_ms,
                    leverage=leverage,
                    entry_fee_usdt=ZERO,
                )

        return realized

    def _execute_fill(
        self,
        *,
        order_id: str,
        intent: OrderIntent,
        fill_price: Decimal,
        fill_qty: Decimal,
        is_taker: bool,
        ts_ms: int,
        is_liquidation: bool = False,
    ) -> ShadowFill:
        rate = (
            self.liquidation_fee_rate
            if is_liquidation
            else (self.taker_fee_rate if is_taker else self.maker_fee_rate)
        )
        fee = fill_price * fill_qty * rate
        self.total_fees_usdt += fee
        self.cash_usdt -= fee

        realized = self._apply_trade_accounting(
            symbol=intent.symbol,
            side=intent.side,
            qty=fill_qty,
            fill_price=fill_price,
            fee=fee,
            leverage=intent.leverage,
            ts_ms=ts_ms,
            is_liquidation=is_liquidation,
        )
        self.realized_pnl_usdt += realized
        self.cash_usdt += realized

        fill = ShadowFill(
            fill_id=f"bt-fill-{uuid.uuid4().hex[:12]}",
            order_id=order_id,
            intent_id=intent.intent_id,
            symbol=intent.symbol,
            side=intent.side,
            price=fill_price,
            quantity=fill_qty,
            fee_usdt=fee,
            realized_pnl_usdt=realized,
            executed_at_ms=ts_ms,
        )
        self.fills.append(fill)
        return fill

    def _check_and_run_liquidation(self, bar: NormalizedKline) -> ShadowFill | None:
        """按杠杆与维持保证金率检查是否在本 K 线区间触及强平价。"""
        pos = self.positions.get(bar.symbol)
        lot = self._lots.get(bar.symbol)
        if pos is None or lot is None or pos.quantity == ZERO:
            return None
        if bar.market_type == MarketType.SPOT or lot.leverage <= ONE:
            return None

        entry = pos.avg_entry_price
        if entry <= ZERO:
            return None
        if pos.quantity > ZERO:
            liq_px = entry * max(ZERO, ONE - (ONE / lot.leverage) + self.maint_margin_rate)
            hit = bar.low <= liq_px
            close_side = OrderSide.SELL
        else:
            liq_px = entry * (ONE + (ONE / lot.leverage) - self.maint_margin_rate)
            hit = bar.high >= liq_px
            close_side = OrderSide.BUY

        if not hit:
            return None

        self.liquidations_count += 1
        # 强平时撤销该标的未成交挂单
        self.resting_orders = [r for r in self.resting_orders if r.intent.symbol != bar.symbol]
        liq_intent = OrderIntent(
            intent_id=f"liq-{uuid.uuid4().hex[:8]}",
            tenant_id="backtest",
            user_id="backtest",
            bot_id="backtest",
            credential_id="backtest",
            exchange=bar.exchange,
            environment=bar.environment,
            market_type=bar.market_type,
            symbol=bar.symbol,
            side=close_side,
            order_type=OrderType.MARKET,
            quantity=abs(pos.quantity),
            price=None,
            reference_price=liq_px,
            leverage=lot.leverage,
            reduce_only=True,
        )
        return self._execute_fill(
            order_id=f"bt-liq-{uuid.uuid4().hex[:8]}",
            intent=liq_intent,
            fill_price=liq_px,
            fill_qty=abs(pos.quantity),
            is_taker=True,
            ts_ms=bar.open_time_ms,
            is_liquidation=True,
        )

    def apply_funding_settlement(
        self,
        *,
        symbol: str,
        timestamp_ms: int,
        funding_rate: Decimal,
        mark_price: Decimal,
    ) -> FundingSettlementRecord | None:
        """按历史资金费率结算当前持仓的资金费用（正数=收入，负数=支付）。"""
        pos = self.positions.get(symbol)
        if pos is None or pos.quantity == ZERO or mark_price <= ZERO:
            return None
        income = -(pos.quantity * mark_price * funding_rate)
        self.cash_usdt += income
        self.total_funding_income_usdt += income
        lot = self._lots.get(symbol)
        if lot is not None:
            lot.accumulated_funding_usdt += income
        rec = FundingSettlementRecord(
            symbol=symbol,
            timestamp_ms=timestamp_ms,
            funding_rate=funding_rate,
            mark_price=mark_price,
            position_qty=pos.quantity,
            income_usdt=income,
        )
        self.funding_settlements.append(rec)
        return rec

    def step_bar(self, bar: NormalizedKline) -> list[ShadowFill]:
        """推进单根 K 线（主 Bar 或 1m 精细 Bar）：先检查强平，再撮合限价挂单。"""
        triggered: list[ShadowFill] = []
        liq_fill = self._check_and_run_liquidation(bar)
        if liq_fill is not None:
            triggered.append(liq_fill)

        remaining: list[_RestingLimitOrder] = []
        for resting in self.resting_orders:
            if resting.intent.symbol != bar.symbol or resting.intent.price is None:
                remaining.append(resting)
                continue
            limit_px = resting.intent.price
            hit = (resting.intent.side == OrderSide.BUY and bar.low <= limit_px) or (
                resting.intent.side == OrderSide.SELL and bar.high >= limit_px
            )
            if hit:
                triggered.append(
                    self._execute_fill(
                        order_id=resting.order_id,
                        intent=resting.intent,
                        fill_price=limit_px,
                        fill_qty=resting.intent.quantity,
                        is_taker=False,
                        ts_ms=bar.open_time_ms,
                    )
                )
            else:
                remaining.append(resting)
        self.resting_orders = remaining
        self._update_peak(bar.symbol, bar.close)
        return triggered

    def equity_usdt(self, mark_prices: dict[str, Decimal]) -> Decimal:
        unrealized = ZERO
        for sym, pos in self.positions.items():
            if pos.quantity != ZERO and sym in mark_prices:
                unrealized += pos.unrealized_pnl(mark_prices[sym])
        return self.cash_usdt + unrealized

    def _update_peak(self, symbol: str, mark_price: Decimal) -> None:
        eq = self.equity_usdt({symbol: mark_price})
        if eq > self.peak_equity_usdt:
            self.peak_equity_usdt = eq

    def reset_daily_baseline(self, mark_prices: dict[str, Decimal]) -> None:
        self.daily_start_equity_usdt = self.equity_usdt(mark_prices)

    def to_risk_snapshot(self, mark_prices: dict[str, Decimal]) -> AccountRiskSnapshot:
        eq = self.equity_usdt(mark_prices)
        if eq > self.peak_equity_usdt:
            self.peak_equity_usdt = eq
        return AccountRiskSnapshot(
            current_equity_usdt=eq,
            peak_equity_usdt=self.peak_equity_usdt,
            daily_start_equity_usdt=self.daily_start_equity_usdt,
            daily_pnl_usdt=eq - self.daily_start_equity_usdt,
        )


def _decimal_mean(values: list[Decimal]) -> Decimal:
    if not values:
        return ZERO
    return sum(values, ZERO) / Decimal(len(values))


def _decimal_sqrt(val: Decimal) -> Decimal:
    if val <= ZERO:
        return ZERO
    return val.sqrt()


def compute_backtest_metrics(
    *,
    simulator: BacktestMatchingSimulator,
    equity_curve: list[EquityPoint],
    drawdown_curve: list[DrawdownPoint],
) -> tuple[BacktestPerformanceMetrics, tuple[MonthlyReturnCell, ...]]:
    """根据完整净值曲线与交易明细计算全套 Decimal 量化绩效指标与月度热力图。"""
    init_cap = simulator.initial_capital_usdt
    final_eq = equity_curve[-1].equity_usdt if equity_curve else init_cap
    net_profit = final_eq - init_cap
    total_ret = (net_profit / init_cap) * HUNDRED if init_cap > ZERO else ZERO

    # 年化收益率与周期收益率分布
    start_ms = equity_curve[0].timestamp_ms
    end_ms = equity_curve[-1].timestamp_ms
    span_ms = max(end_ms - start_ms, 60_000)
    avg_step_ms = Decimal(span_ms) / Decimal(max(1, len(equity_curve) - 1))
    periods_per_year = (_DAYS_PER_YEAR * _MS_PER_DAY) / max(Decimal("1"), avg_step_ms)
    years = Decimal(span_ms) / (_DAYS_PER_YEAR * _MS_PER_DAY)

    if init_cap > ZERO and final_eq > ZERO and years > ZERO:
        ratio_flt = float(final_eq / init_cap)
        ann_ret = Decimal(str((ratio_flt ** (1.0 / float(years))) - 1.0)) * HUNDRED
    elif final_eq <= ZERO:
        ann_ret = Decimal("-100")
    else:
        ann_ret = ZERO

    # 最大回撤与持续时间（Bar 数 & 小时数）
    max_dd = ZERO
    max_dd_bars = 0
    max_dd_ms = 0
    peak_eq = init_cap
    peak_idx = 0
    peak_ts = start_ms
    for i, pt in enumerate(equity_curve):
        if pt.equity_usdt >= peak_eq:
            peak_eq = pt.equity_usdt
            peak_idx = i
            peak_ts = pt.timestamp_ms
        if pt.drawdown_pct > max_dd:
            max_dd = pt.drawdown_pct
        dur_bars = i - peak_idx
        dur_ms = max(0, pt.timestamp_ms - peak_ts)
        if pt.drawdown_pct > ZERO:
            max_dd_bars = max(max_dd_bars, dur_bars)
            max_dd_ms = max(max_dd_ms, dur_ms)
    max_dd_hours = Decimal(max_dd_ms) / _MS_PER_HOUR

    # 夏普比率 & 索提诺比率
    returns: list[Decimal] = []
    for i in range(1, len(equity_curve)):
        prev_eq = equity_curve[i - 1].equity_usdt
        cur_eq = equity_curve[i].equity_usdt
        if prev_eq > ZERO:
            returns.append((cur_eq - prev_eq) / prev_eq)
        else:
            returns.append(ZERO)

    mean_r = _decimal_mean(returns)
    sqrt_ppy = _decimal_sqrt(periods_per_year)
    if len(returns) >= 2:
        var = sum(((r - mean_r) ** 2 for r in returns), ZERO) / Decimal(len(returns) - 1)
        std = _decimal_sqrt(var)
        sharpe = (mean_r / std) * sqrt_ppy if std > ZERO else ZERO
        downside_sq = sum(((r**2) for r in returns if r < ZERO), ZERO) / Decimal(len(returns))
        downside_std = _decimal_sqrt(downside_sq)
        sortino = (
            (mean_r / downside_std) * sqrt_ppy
            if downside_std > ZERO
            else (sharpe if sharpe > ZERO else ZERO)
        )
    else:
        sharpe = ZERO
        sortino = ZERO

    calmar = ann_ret / max_dd if max_dd > ZERO else (Decimal("99.99") if ann_ret > ZERO else ZERO)

    # 交易级指标：胜率、盈亏比、平均持仓时间
    trades = simulator.trades
    wins = [t.net_pnl_usdt for t in trades if t.net_pnl_usdt > ZERO]
    losses = [abs(t.net_pnl_usdt) for t in trades if t.net_pnl_usdt < ZERO]
    win_rate = (Decimal(len(wins)) / Decimal(len(trades))) * HUNDRED if trades else ZERO
    gross_win = sum(wins, ZERO)
    gross_loss = sum(losses, ZERO)
    profit_factor = (
        gross_win / gross_loss
        if gross_loss > ZERO
        else (Decimal("99.99") if gross_win > ZERO else ZERO)
    )
    avg_win = _decimal_mean(wins)
    avg_loss = _decimal_mean(losses)
    avg_win_loss = (
        avg_win / avg_loss if avg_loss > ZERO else (Decimal("99.99") if avg_win > ZERO else ZERO)
    )
    avg_holding_hours = (
        sum((t.holding_hours for t in trades), ZERO) / Decimal(len(trades)) if trades else ZERO
    )
    fee_ratio_pct = (simulator.total_fees_usdt / init_cap) * HUNDRED if init_cap > ZERO else ZERO

    # 月度收益热力图
    by_month: dict[tuple[int, int], list[EquityPoint]] = {}
    for pt in equity_curve:
        dt = datetime.fromtimestamp(pt.timestamp_ms / 1000, tz=UTC)
        by_month.setdefault((dt.year, dt.month), []).append(pt)
    monthly: list[MonthlyReturnCell] = []
    prev_month_end = init_cap
    for y, m in sorted(by_month.keys()):
        pts = by_month[(y, m)]
        end_eq = pts[-1].equity_usdt
        m_ret = (
            ((end_eq - prev_month_end) / prev_month_end) * HUNDRED
            if prev_month_end > ZERO
            else ZERO
        )
        monthly.append(
            MonthlyReturnCell(
                year=y,
                month=m,
                label=f"{y:04d}-{m:02d}",
                return_pct=m_ret.quantize(Decimal("0.0001")),
            )
        )
        prev_month_end = end_eq

    _ = drawdown_curve
    metrics = BacktestPerformanceMetrics(
        initial_capital_usdt=init_cap,
        final_equity_usdt=final_eq,
        net_profit_usdt=net_profit,
        total_return_pct=total_ret,
        annualized_return_pct=ann_ret,
        max_drawdown_pct=max_dd,
        max_drawdown_duration_bars=max_dd_bars,
        max_drawdown_duration_hours=max_dd_hours,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        win_rate_pct=win_rate,
        profit_factor=profit_factor,
        avg_win_loss_ratio=avg_win_loss,
        total_trades=len(simulator.fills),
        closed_trades_count=len(trades),
        avg_holding_hours=avg_holding_hours,
        total_fees_usdt=simulator.total_fees_usdt,
        fee_ratio_pct=fee_ratio_pct,
        funding_income_usdt=simulator.total_funding_income_usdt,
        liquidations_count=simulator.liquidations_count,
    )
    return metrics, tuple(monthly)


def serialize_backtest_payload(
    *,
    metrics: BacktestPerformanceMetrics,
    equity_curve: tuple[EquityPoint, ...],
    drawdown_curve: tuple[DrawdownPoint, ...],
    monthly_returns: tuple[MonthlyReturnCell, ...],
    trades: tuple[BacktestTradeRecord, ...],
    robustness: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """将完整回测报告序列化为 JSON 安全字典供持久化与前端可视化展示。"""
    return {
        "metrics": {
            "initial_capital_usdt": format(metrics.initial_capital_usdt, "f"),
            "final_equity_usdt": format(metrics.final_equity_usdt, "f"),
            "net_profit_usdt": format(metrics.net_profit_usdt, "f"),
            "total_return_pct": format(metrics.total_return_pct, "f"),
            "annualized_return_pct": format(metrics.annualized_return_pct, "f"),
            "max_drawdown_pct": format(metrics.max_drawdown_pct, "f"),
            "max_drawdown_duration_bars": metrics.max_drawdown_duration_bars,
            "max_drawdown_duration_hours": format(metrics.max_drawdown_duration_hours, "f"),
            "sharpe_ratio": format(metrics.sharpe_ratio, "f"),
            "sortino_ratio": format(metrics.sortino_ratio, "f"),
            "calmar_ratio": format(metrics.calmar_ratio, "f"),
            "win_rate_pct": format(metrics.win_rate_pct, "f"),
            "profit_factor": format(metrics.profit_factor, "f"),
            "avg_win_loss_ratio": format(metrics.avg_win_loss_ratio, "f"),
            "total_trades": metrics.total_trades,
            "closed_trades_count": metrics.closed_trades_count,
            "avg_holding_hours": format(metrics.avg_holding_hours, "f"),
            "total_fees_usdt": format(metrics.total_fees_usdt, "f"),
            "fee_ratio_pct": format(metrics.fee_ratio_pct, "f"),
            "funding_income_usdt": format(metrics.funding_income_usdt, "f"),
            "liquidations_count": metrics.liquidations_count,
        },
        "equity_curve": [
            {
                "timestamp_ms": pt.timestamp_ms,
                "equity_usdt": format(pt.equity_usdt, "f"),
                "drawdown_pct": format(pt.drawdown_pct, "f"),
            }
            for pt in equity_curve
        ],
        "drawdown_curve": [
            {
                "timestamp_ms": pt.timestamp_ms,
                "drawdown_pct": format(pt.drawdown_pct, "f"),
                "peak_equity_usdt": format(pt.peak_equity_usdt, "f"),
                "duration_hours": format(pt.duration_hours, "f"),
            }
            for pt in drawdown_curve
        ],
        "monthly_returns": [
            {
                "year": c.year,
                "month": c.month,
                "label": c.label,
                "return_pct": format(c.return_pct, "f"),
            }
            for c in monthly_returns
        ],
        "trades": [
            {
                "trade_id": t.trade_id,
                "symbol": t.symbol,
                "side": t.side.value,
                "quantity": format(t.quantity, "f"),
                "entry_price": format(t.entry_price, "f"),
                "exit_price": format(t.exit_price, "f"),
                "entry_ts_ms": t.entry_ts_ms,
                "exit_ts_ms": t.exit_ts_ms,
                "holding_hours": format(t.holding_hours, "f"),
                "gross_pnl_usdt": format(t.gross_pnl_usdt, "f"),
                "fee_usdt": format(t.fee_usdt, "f"),
                "funding_usdt": format(t.funding_usdt, "f"),
                "net_pnl_usdt": format(t.net_pnl_usdt, "f"),
                "return_pct": format(t.return_pct, "f"),
                "is_liquidation": t.is_liquidation,
            }
            for t in trades
        ],
        "robustness": robustness or {},
    }
