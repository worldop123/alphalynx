"""智能订单路由（SOR）与手续费优化引擎（全程使用 Decimal 与 Lynx Shield 硬风控校验）。"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import OrderSide
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ONE, ZERO

from alphalynx_engine.exchanges.types import OrderBookLevel
from alphalynx_engine.execution.router import ExecutionResult, ExecutionRouter
from alphalynx_engine.risk.models import OrderIntent, RiskApprovalToken


@dataclass(frozen=True, slots=True)
class VenueFeeSchedule:
    """交易所账户费率档位与平台币抵扣状态。"""

    exchange: str
    vip_tier: str = "VIP0"
    maker_fee_bps: Decimal = Decimal("2.0")
    taker_fee_bps: Decimal = Decimal("5.0")
    platform_token_discount_active: bool = False
    platform_token_discount_pct: Decimal = ZERO
    thirty_day_volume_usdt: Decimal = ZERO

    def effective_taker_bps(self) -> Decimal:
        """计算考虑平台币抵扣后的真实 Taker 费率（bps）。"""
        factor = ONE - (self.platform_token_discount_pct / HUNDRED)
        return max(ZERO, (self.taker_fee_bps * factor).quantize(Decimal("0.0001")))

    def effective_maker_bps(self) -> Decimal:
        """计算考虑平台币抵扣后的真实 Maker 费率（bps）。"""
        factor = ONE - (self.platform_token_discount_pct / HUNDRED)
        return max(ZERO, (self.maker_fee_bps * factor).quantize(Decimal("0.0001")))


@dataclass(frozen=True, slots=True)
class VenueRouteQuote:
    """单个交易所的实时盘口滑点 + 手续费净成本评估结果。"""

    exchange: str
    symbol: str
    side: OrderSide
    quantity: Decimal
    vwap_price: Decimal
    slippage_bps: Decimal
    fee_bps: Decimal
    estimated_fee_usdt: Decimal
    net_cost_usdt: Decimal
    eligible: bool = True
    reject_reason: str | None = None


@dataclass(frozen=True, slots=True)
class SmartRoutePlan:
    """多交易所智能路由比价方案（无需跨所转账，只在已有余额交易所择优下单）。"""

    symbol: str
    side: OrderSide
    quantity: Decimal
    selected_exchange: str
    selected_quote: VenueRouteQuote
    all_quotes: list[VenueRouteQuote] = field(default_factory=list)
    estimated_savings_usdt: Decimal = ZERO
    estimated_savings_bps: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class FillFeeRecord:
    """用于手续费统计的成交记录摘要。"""

    exchange: str
    is_maker: bool
    notional_usdt: Decimal
    fee_usdt: Decimal
    realized_pnl_usdt: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class FeeOptimizationReport:
    """手续费优化建议与 VIP 升级进度报告。"""

    exchange: str
    total_volume_usdt: Decimal
    total_fee_usdt: Decimal
    maker_ratio_pct: Decimal
    taker_ratio_pct: Decimal
    recommend_maker_first: bool
    platform_token_reminder: str | None
    current_vip_tier: str
    next_vip_tier: str
    next_vip_threshold_usdt: Decimal
    vip_progress_pct: Decimal
    remaining_volume_to_next_vip: Decimal
    estimated_bps_savings_at_next_vip: Decimal
    fee_to_equity_ratio_pct: Decimal
    high_fee_alert: bool
    alerts: list[str] = field(default_factory=list)


_DEFAULT_VIP_LADDER: dict[str, list[tuple[str, Decimal, Decimal]]] = {
    "binance": [
        ("VIP0", Decimal("0"), Decimal("5.0")),
        ("VIP1", Decimal("1000000"), Decimal("4.5")),
        ("VIP2", Decimal("5000000"), Decimal("4.0")),
        ("VIP3", Decimal("20000000"), Decimal("3.5")),
    ],
    "okx": [
        ("VIP0", Decimal("0"), Decimal("5.0")),
        ("VIP1", Decimal("5000000"), Decimal("4.0")),
        ("VIP2", Decimal("10000000"), Decimal("3.5")),
    ],
    "bybit": [
        ("VIP0", Decimal("0"), Decimal("5.5")),
        ("VIP1", Decimal("1000000"), Decimal("4.0")),
        ("VIP2", Decimal("5000000"), Decimal("3.5")),
    ],
}

_PLATFORM_TOKEN_TIPS: dict[str, tuple[str, str]] = {
    "binance": ("BNB", "开启 BNB 抵扣手续费可享现货约 25%、合约约 10% 手续费减免"),
    "okx": ("OKB", "提升 OKB 持仓等级可降低整体费率并提高 API 限频"),
    "bitget": ("BGB", "开启 BGB 抵扣现货手续费可享约 20% 折扣"),
    "gate": ("GT", "开启 Gate GT 点卡或积分抵扣可显著降低高频吃单成本"),
}

_BPS_DIVISOR = Decimal("10000")


def simulate_orderbook_vwap(
    levels: Sequence[OrderBookLevel],
    quantity: Decimal,
) -> tuple[Decimal | None, Decimal]:
    """按订单簿档位逐层吃单计算真实成交均价（VWAP）及相对最优档滑点（bps）。"""
    if quantity <= ZERO or not levels:
        return (None, ZERO)
    best_px = levels[0].price
    if best_px <= ZERO:
        return (None, ZERO)
    remaining = quantity
    notional_acc = ZERO
    for lvl in levels:
        if lvl.amount <= ZERO:
            continue
        take = min(remaining, lvl.amount)
        notional_acc += take * lvl.price
        remaining -= take
        if remaining <= ZERO:
            break
    if remaining > ZERO:
        return (None, ZERO)
    vwap = notional_acc / quantity
    slip_bps = (abs(vwap - best_px) / best_px) * _BPS_DIVISOR
    return (vwap, slip_bps.quantize(Decimal("0.01")))


class SmartOrderRouter:
    """多交易所智能路由（仅比较用户已持有对应资产/保证金的账户，不做跨所转账）。"""

    async def evaluate_best_route(
        self,
        *,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        adapters_with_fees: list[tuple[Any, VenueFeeSchedule, Decimal]],
        prefer_maker: bool = False,
    ) -> SmartRoutePlan:
        """并行采集已绑定交易所实时盘口，按滑点 + 手续费净成本选出最优下单场所。

        `adapters_with_fees` 每项为 `(adapter, fee_schedule, available_balance)`，
        其中买单比较可用计价币（如 USDT），卖单比较可用基础币余额；不足则自动排除。
        """
        if quantity <= ZERO:
            raise ValidationError("智能路由下单数量必须大于 0")
        if not adapters_with_fees:
            raise ValidationError("至少需要绑定一个可用交易所账户进行智能路由评估")

        quotes: list[VenueRouteQuote] = []
        for adapter, fee_sched, avail_bal in adapters_with_fees:
            ex = str(getattr(adapter, "exchange", fee_sched.exchange)).lower()
            book = await adapter.fetch_order_book(symbol, limit=20)
            levels = book.asks if side == OrderSide.BUY else book.bids
            vwap, slip_bps = simulate_orderbook_vwap(levels, quantity)
            if vwap is None:
                quotes.append(
                    VenueRouteQuote(
                        exchange=ex,
                        symbol=symbol,
                        side=side,
                        quantity=quantity,
                        vwap_price=ZERO,
                        slippage_bps=ZERO,
                        fee_bps=fee_sched.effective_taker_bps(),
                        estimated_fee_usdt=ZERO,
                        net_cost_usdt=ZERO,
                        eligible=False,
                        reject_reason="盘口深度不足以撮合指定数量",
                    )
                )
                continue

            gross_notional = (vwap * quantity).quantize(Decimal("0.0001"))
            req_bal = gross_notional if side == OrderSide.BUY else quantity
            if avail_bal < req_bal:
                quotes.append(
                    VenueRouteQuote(
                        exchange=ex,
                        symbol=symbol,
                        side=side,
                        quantity=quantity,
                        vwap_price=vwap.quantize(Decimal("0.0001")),
                        slippage_bps=slip_bps,
                        fee_bps=fee_sched.effective_taker_bps(),
                        estimated_fee_usdt=ZERO,
                        net_cost_usdt=gross_notional,
                        eligible=False,
                        reject_reason=(
                            f"该所可用余额 {avail_bal} 不足（需 {req_bal}），跳过以避免跨所划转"
                        ),
                    )
                )
                continue

            fee_bps = (
                fee_sched.effective_maker_bps()
                if prefer_maker
                else fee_sched.effective_taker_bps()
            )
            fee_usdt = (gross_notional * fee_bps / _BPS_DIVISOR).quantize(Decimal("0.0001"))
            # 买单净成本 = 名义价值 + 手续费；卖单以“越小越优”统一排序，即 -(净卖出所得)
            net_cost = (
                gross_notional + fee_usdt
                if side == OrderSide.BUY
                else -(gross_notional - fee_usdt)
            )
            quotes.append(
                VenueRouteQuote(
                    exchange=ex,
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    vwap_price=vwap.quantize(Decimal("0.0001")),
                    slippage_bps=slip_bps,
                    fee_bps=fee_bps,
                    estimated_fee_usdt=fee_usdt,
                    net_cost_usdt=net_cost.quantize(Decimal("0.0001")),
                    eligible=True,
                )
            )

        eligible = [q for q in quotes if q.eligible]
        if not eligible:
            reasons = "; ".join(f"{q.exchange}: {q.reject_reason}" for q in quotes)
            raise ValidationError(f"无满足余额与深度的可用交易所路由：{reasons}")

        eligible_sorted = sorted(eligible, key=lambda q: q.net_cost_usdt)
        best = eligible_sorted[0]
        worst = eligible_sorted[-1]
        savings_usdt = max(
            ZERO,
            (worst.net_cost_usdt - best.net_cost_usdt).quantize(Decimal("0.01")),
        )
        base_notional = best.vwap_price * quantity
        savings_bps = (
            ((savings_usdt / base_notional) * _BPS_DIVISOR).quantize(Decimal("0.01"))
            if base_notional > ZERO
            else ZERO
        )
        return SmartRoutePlan(
            symbol=symbol,
            side=side,
            quantity=quantity,
            selected_exchange=best.exchange,
            selected_quote=best,
            all_quotes=quotes,
            estimated_savings_usdt=savings_usdt,
            estimated_savings_bps=savings_bps,
        )

    async def execute_routed_order(
        self,
        *,
        execution_router: ExecutionRouter,
        intent: OrderIntent,
        risk_token: RiskApprovalToken,
        adapter: Any,
    ) -> ExecutionResult:
        """通过 ExecutionRouter 强制验签 Lynx Shield 令牌后再下达最优路由订单。"""
        return await execution_router.execute(
            intent,
            risk_token=risk_token,
            adapter=adapter,
        )


class FeeOptimizer:
    """手续费分析与优化引擎：Maker/Taker 统计、平台币抵扣、VIP 升级进度与高费占比预警。"""

    def analyze(
        self,
        *,
        schedule: VenueFeeSchedule,
        fills: list[FillFeeRecord],
        account_equity_usdt: Decimal,
        high_fee_equity_threshold_pct: Decimal = Decimal("1.5"),
    ) -> FeeOptimizationReport:
        ex = schedule.exchange.lower()
        total_vol = ZERO
        maker_vol = ZERO
        total_fee = ZERO
        for f in fills:
            total_vol += f.notional_usdt
            total_fee += f.fee_usdt
            if f.is_maker:
                maker_vol += f.notional_usdt

        maker_pct = (
            ((maker_vol / total_vol) * HUNDRED).quantize(Decimal("0.01"))
            if total_vol > ZERO
            else ZERO
        )
        taker_pct = (HUNDRED - maker_pct).quantize(Decimal("0.01")) if total_vol > ZERO else ZERO
        rec_maker_first = (
            taker_pct > Decimal("50")
            and schedule.effective_maker_bps() < schedule.effective_taker_bps()
        )

        token_tip: str | None = None
        if not schedule.platform_token_discount_active and ex in _PLATFORM_TOKEN_TIPS:
            _, tip = _PLATFORM_TOKEN_TIPS[ex]
            token_tip = tip

        ladder = _DEFAULT_VIP_LADDER.get(ex, _DEFAULT_VIP_LADDER["binance"])
        vol_30d = max(schedule.thirty_day_volume_usdt, total_vol)
        next_tier = ladder[-1][0]
        next_thresh = ladder[-1][1]
        next_bps = ladder[-1][2]
        cur_bps = ladder[0][2]
        for tier_name, thresh, taker_bps in ladder:
            if vol_30d < thresh:
                next_tier = tier_name
                next_thresh = thresh
                next_bps = taker_bps
                break
            cur_bps = taker_bps

        progress = (
            min(HUNDRED, ((vol_30d / next_thresh) * HUNDRED)).quantize(Decimal("0.01"))
            if next_thresh > ZERO
            else HUNDRED
        )
        remaining = max(ZERO, (next_thresh - vol_30d).quantize(Decimal("0.01")))
        bps_save = max(ZERO, (cur_bps - next_bps).quantize(Decimal("0.01")))

        fee_eq_ratio = (
            ((total_fee / account_equity_usdt) * HUNDRED).quantize(Decimal("0.01"))
            if account_equity_usdt > ZERO
            else ZERO
        )
        high_alert = fee_eq_ratio >= high_fee_equity_threshold_pct

        alerts: list[str] = []
        if rec_maker_first:
            alerts.append(
                f"当前 Taker 成交占比 {taker_pct}%，建议开启 Maker-First 智能挂单以节省吃单费率"
            )
        if token_tip:
            alerts.append(token_tip)
        if high_alert:
            alerts.append(
                f"高手续费占比预警：近期累计手续费占总权益 {fee_eq_ratio}% "
                f"（阈值 {high_fee_equity_threshold_pct}%），请检查策略换手率与费率档位"
            )

        return FeeOptimizationReport(
            exchange=ex,
            total_volume_usdt=total_vol.quantize(Decimal("0.01")),
            total_fee_usdt=total_fee.quantize(Decimal("0.0001")),
            maker_ratio_pct=maker_pct,
            taker_ratio_pct=taker_pct,
            recommend_maker_first=rec_maker_first,
            platform_token_reminder=token_tip,
            current_vip_tier=schedule.vip_tier,
            next_vip_tier=next_tier,
            next_vip_threshold_usdt=next_thresh,
            vip_progress_pct=progress,
            remaining_volume_to_next_vip=remaining,
            estimated_bps_savings_at_next_vip=bps_save,
            fee_to_equity_ratio_pct=fee_eq_ratio,
            high_fee_alert=high_alert,
            alerts=alerts,
        )
