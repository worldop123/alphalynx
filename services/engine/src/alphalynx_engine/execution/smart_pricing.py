"""智能盘口定价与防滑点保护引擎（覆盖现货、永续合约与期权，实盘/模拟盘/影子盘统一生效）。

核心目标：
1. 防止盲目市价吃单导致“买入过高、卖出过低”的白亏滑点；
2. 窄幅/宽幅点差下优先按盘口 BBO 挂单省手续费或温和吃盘，紧急风控止损保留市价即时成交；
3. 限价/Post-Only 委托单强制约束在交易所安全限价带内，防止超价被拒或严重偏离成交价；
4. 配合运行时超时追价器，避免限价单长期悬空卡在委托簿中成交不了。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import MarketType, OrderSide, OrderType
from alphalynx_shared.types import HUNDRED, ONE, ZERO

from alphalynx_engine.core.events import OrderBookEvent
from alphalynx_engine.exchanges.types import OrderBookSnapshot
from alphalynx_engine.risk.models import OrderIntent

_BPS_DIV = Decimal("10000")


def _quantize_price(px: Decimal, tick: Decimal) -> Decimal:
    if tick <= ZERO:
        return px
    steps = (px / tick).quantize(Decimal("1"))
    res = (steps * tick).normalize()
    return res if res > ZERO else tick


def _infer_tick(best_bid: Decimal, best_ask: Decimal, explicit_tick: Decimal | None) -> Decimal:
    if explicit_tick is not None and explicit_tick > ZERO:
        return explicit_tick
    mid = (best_bid + best_ask) / Decimal("2")
    if mid <= ZERO:
        return Decimal("0.0001")
    if mid >= Decimal("10000"):
        return Decimal("0.1")
    if mid >= Decimal("100"):
        return Decimal("0.01")
    if mid >= Decimal("1"):
        return Decimal("0.001")
    if mid >= Decimal("0.05"):
        return Decimal("0.0001")
    return Decimal("0.00001")


def _extract_levels(
    orderbook: OrderBookEvent | OrderBookSnapshot | None,
) -> tuple[list[tuple[Decimal, Decimal]], list[tuple[Decimal, Decimal]]]:
    if orderbook is None:
        return [], []
    if isinstance(orderbook, OrderBookEvent):
        return list(orderbook.bids), list(orderbook.asks)
    bids = [(lv.price, lv.amount) for lv in orderbook.bids]
    asks = [(lv.price, lv.amount) for lv in orderbook.asks]
    return bids, asks


@dataclass(frozen=True, slots=True)
class SmartPricingDecision:
    """智能盘口定价结果。"""

    order_type: OrderType
    price: Decimal | None
    adjusted: bool
    reason_zh: str
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    spread_bps: Decimal | None = None


def compute_smart_order_pricing(
    intent: OrderIntent,
    *,
    orderbook: OrderBookEvent | OrderBookSnapshot | None,
    tick_size: Decimal | None = None,
    chase_attempt: int = 0,
    maker_spread_threshold_bps: Decimal = Decimal("5.0"),
    max_slippage_bps: Decimal = Decimal("30.0"),
) -> SmartPricingDecision:
    """结合实时盘口最优买卖价、深度与紧急度智能优化挂单价格与订单类型。"""
    meta: dict[str, Any] = dict(intent.metadata or {})
    if meta.get("disable_smart_pricing"):
        return SmartPricingDecision(
            order_type=intent.order_type,
            price=intent.price,
            adjusted=False,
            reason_zh="策略显式禁用智能改价",
        )
    if intent.order_type in {
        OrderType.STOP_MARKET,
        OrderType.TAKE_PROFIT_MARKET,
        OrderType.CONDITIONAL,
    }:
        return SmartPricingDecision(
            order_type=intent.order_type,
            price=intent.price,
            adjusted=False,
            reason_zh="条件触发单保持原参数",
        )

    bids, asks = _extract_levels(orderbook)
    if not bids or not asks:
        return SmartPricingDecision(
            order_type=intent.order_type,
            price=intent.price,
            adjusted=False,
            reason_zh="暂无实时盘口深度，沿用策略原报价",
        )

    best_bid = bids[0][0]
    best_ask = asks[0][0]
    if best_bid <= ZERO or best_ask <= ZERO or best_bid >= best_ask:
        return SmartPricingDecision(
            order_type=intent.order_type,
            price=intent.price,
            adjusted=False,
            reason_zh="盘口报价异常，保持原委托参数",
        )

    mid = (best_bid + best_ask) / Decimal("2")
    spread = best_ask - best_bid
    spread_bps = (spread / mid) * _BPS_DIV
    tick = _infer_tick(best_bid, best_ask, tick_size)

    reason_text = str(meta.get("reason") or meta.get("risk_reason") or "")
    is_emergency = bool(meta.get("urgent") or meta.get("emergency") or ("止损" in reason_text))
    is_buy = intent.side == OrderSide.BUY
    is_options = intent.market_type == MarketType.OPTION

    # 期权市场点差通常 30~800bps：严禁盲目市价吃单，按盘口中价/梯度追价
    if is_options:
        if intent.order_type == OrderType.POST_ONLY:
            if is_buy:
                raw_px = intent.price if intent.price is not None and intent.price > ZERO else best_bid
                improved = best_bid + tick if spread >= tick * Decimal("2") else best_bid
                target = min(best_ask - tick, max(best_bid, min(raw_px, improved)))
                target = _quantize_price(max(tick, target), tick)
                if target >= best_ask:
                    target = _quantize_price(max(tick, best_ask - tick), tick)
                return SmartPricingDecision(
                    order_type=OrderType.POST_ONLY,
                    price=target,
                    adjusted=(target != intent.price),
                    reason_zh=f"期权买单 Maker 贴买一温和抬价 {target} (点差 {spread_bps:.0f}bps)",
                    best_bid=best_bid,
                    best_ask=best_ask,
                    spread_bps=spread_bps,
                )
            raw_px = intent.price if intent.price is not None and intent.price > ZERO else best_ask
            improved = best_ask - tick if spread >= tick * Decimal("2") else best_ask
            target = max(best_bid + tick, min(best_ask, max(raw_px, improved)))
            target = _quantize_price(target, tick)
            if target <= best_bid:
                target = _quantize_price(best_bid + tick, tick)
            return SmartPricingDecision(
                order_type=OrderType.POST_ONLY,
                price=target,
                adjusted=(target != intent.price),
                reason_zh=f"期权卖单 Maker 贴卖一温和让价 {target} (点差 {spread_bps:.0f}bps)",
                best_bid=best_bid,
                best_ask=best_ask,
                spread_bps=spread_bps,
            )

        if is_emergency and chase_attempt >= 2:
            return SmartPricingDecision(
                order_type=OrderType.MARKET,
                price=mid,
                adjusted=(intent.order_type != OrderType.MARKET),
                reason_zh="期权紧急撤离追价第2次起用市价保证成交",
                best_bid=best_bid,
                best_ask=best_ask,
                spread_bps=spread_bps,
            )

        if chase_attempt == 0:
            opt_px = _quantize_price(mid, tick)
        elif chase_attempt == 1:
            opt_px = _quantize_price(((mid + best_ask) / Decimal("2")) if is_buy else ((best_bid + mid) / Decimal("2")), tick)
        else:
            opt_px = _quantize_price(best_ask if is_buy else best_bid, tick)

        if is_buy:
            opt_px = min(opt_px, _quantize_price(best_ask * Decimal("1.005"), tick))
        else:
            opt_px = max(opt_px, _quantize_price(best_bid * Decimal("0.995"), tick))
        return SmartPricingDecision(
            order_type=OrderType.LIMIT,
            price=opt_px,
            adjusted=(intent.order_type != OrderType.LIMIT or intent.price != opt_px),
            reason_zh=f"期权智能限价(追价#{chase_attempt}) 锚定 {opt_px} 规避宽点差({spread_bps:.0f}bps)滑点",
            best_bid=best_bid,
            best_ask=best_ask,
            spread_bps=spread_bps,
        )

    # 现货 / 永续合约：防买高卖低、Post-Only防越界、宽点差自动转Maker限价省费
    if intent.order_type == OrderType.MARKET:
        if is_emergency or chase_attempt >= 2:
            return SmartPricingDecision(
                order_type=OrderType.MARKET,
                price=intent.price or mid,
                adjusted=False,
                reason_zh="止损/高优先级追价保持市价立即成交",
                best_bid=best_bid,
                best_ask=best_ask,
                spread_bps=spread_bps,
            )

        # 检查前3档深度是否覆盖当前下单量 1.5 倍
        side_book = asks[:3] if is_buy else bids[:3]
        top_depth = sum((lv_sz for _lv_px, lv_sz in side_book), ZERO)
        thin_book = intent.quantity > ZERO and top_depth > ZERO and top_depth < intent.quantity * Decimal("1.5")

        if spread_bps >= maker_spread_threshold_bps:
            # 点差 >= 5bps：智能转为买一+1tick / 卖一-1tick 限价挂单，避免吃宽点差+省Maker手续费
            if is_buy:
                px = min(best_ask - tick, best_bid + tick) if spread >= tick * Decimal("2") else best_bid
            else:
                px = max(best_bid + tick, best_ask - tick) if spread >= tick * Decimal("2") else best_ask
            px = _quantize_price(max(tick, px), tick)
            return SmartPricingDecision(
                order_type=OrderType.LIMIT,
                price=px,
                adjusted=True,
                reason_zh=f"盘口点差 {spread_bps:.1f}bps 偏宽，市价智能转为限价 {px} 防买高/卖低并省 Maker 费",
                best_bid=best_bid,
                best_ask=best_ask,
                spread_bps=spread_bps,
            )

        if thin_book:
            # 盘口深度薄：转为带保护上限的对手价限价单，防止市价扫穿多层盘口
            cap = _quantize_price(
                (best_ask + tick) if is_buy else max(tick, best_bid - tick),
                tick,
            )
            return SmartPricingDecision(
                order_type=OrderType.LIMIT,
                price=cap,
                adjusted=True,
                reason_zh=f"最优三档深度偏薄({top_depth:.4f} < 1.5x量)，转保护限价 {cap} 防扫穿滑点",
                best_bid=best_bid,
                best_ask=best_ask,
                spread_bps=spread_bps,
            )

        return SmartPricingDecision(
            order_type=OrderType.MARKET,
            price=intent.price or mid,
            adjusted=False,
            reason_zh=f"盘口紧凑({spread_bps:.1f}bps)且深度充足，市价直达成交",
            best_bid=best_bid,
            best_ask=best_ask,
            spread_bps=spread_bps,
        )

    if intent.order_type == OrderType.POST_ONLY:
        band_low = _quantize_price(max(tick, mid * Decimal("0.988")), tick)
        band_high = _quantize_price(mid * Decimal("1.012"), tick)
        raw_px = intent.price if intent.price is not None and intent.price > ZERO else (best_bid if is_buy else best_ask)
        if is_buy:
            max_maker_bid = _quantize_price(max(tick, best_ask - tick), tick)
            target = min(raw_px, max_maker_bid, band_high)
            target = max(target, band_low)
            if target >= best_ask:
                target = _quantize_price(max(tick, best_bid), tick)
        else:
            min_maker_ask = _quantize_price(best_bid + tick, tick)
            target = max(raw_px, min_maker_ask, band_low)
            target = min(target, band_high)
            if target <= best_bid:
                target = _quantize_price(best_ask, tick)
        target = _quantize_price(max(tick, target), tick)
        return SmartPricingDecision(
            order_type=OrderType.POST_ONLY,
            price=target,
            adjusted=(target != intent.price),
            reason_zh=f"Post-Only 盘口安全钳位至 {target} (防穿仓/防51006限价拒单)",
            best_bid=best_bid,
            best_ask=best_ask,
            spread_bps=spread_bps,
        )

    # OrderType.LIMIT：防止“买入价远高于卖一”或“卖出价远低于买一”
    slip_factor = max_slippage_bps / _BPS_DIV
    band_low = _quantize_price(max(tick, mid * Decimal("0.988")), tick)
    band_high = _quantize_price(mid * Decimal("1.012"), tick)
    raw_px = intent.price if intent.price is not None and intent.price > ZERO else (best_bid if is_buy else best_ask)
    if intent.reduce_only and is_emergency and chase_attempt >= 1:
        return SmartPricingDecision(
            order_type=OrderType.MARKET,
            price=mid,
            adjusted=True,
            reason_zh="平仓/风控单追价升级为市价单确保立即平仓成交",
            best_bid=best_bid,
            best_ask=best_ask,
            spread_bps=spread_bps,
        )
    if chase_attempt >= 2:
        # 第2次及以上追价仍未成交（>90s）：直接锚定对手盘一档（买对卖一、卖对买一）完成撮合，避免无限挂空
        target = _quantize_price(best_ask if is_buy else best_bid, tick)
    elif chase_attempt == 1:
        # 第一次追价：主动向前挂到紧贴对手盘 1 tick，加快成交但不吃亏
        target = _quantize_price((best_ask - tick if spread >= tick * Decimal("2") else best_ask) if is_buy else (best_bid + tick if spread >= tick * Decimal("2") else best_bid), tick)
    else:
        if is_buy:
            max_buy = _quantize_price(min(band_high, best_ask * (ONE + slip_factor)), tick)
            target = min(raw_px, max_buy)
            target = max(target, band_low)
        else:
            min_sell = _quantize_price(max(band_low, best_bid * (ONE - slip_factor)), tick)
            target = max(raw_px, min_sell)
            target = min(target, band_high)
    target = _quantize_price(max(tick, target), tick)
    return SmartPricingDecision(
        order_type=OrderType.LIMIT,
        price=target,
        adjusted=(target != intent.price),
        reason_zh=f"限价单按实盘盘口智能校准至 {target} (买一 {best_bid} / 卖一 {best_ask})",
        best_bid=best_bid,
        best_ask=best_ask,
        spread_bps=spread_bps,
    )
