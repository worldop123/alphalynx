"""高精度 Decimal 精度取整与下单门槛校验工具（严禁 float 参与计算）。"""

from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from alphalynx_shared.enums import OrderSide
from alphalynx_shared.types import ZERO, to_decimal

from alphalynx_engine.exchanges.exceptions import InvalidPrecisionError, MinNotionalError
from alphalynx_engine.exchanges.types import MarketInfo, OrderRequest


def round_to_step(
    value: Decimal | int | str,
    step: Decimal | int | str,
    *,
    rounding: str = ROUND_DOWN,
) -> Decimal:
    """按任意正数步长 step（支持如 0.5、0.25、0.001）对数值取整。"""
    dec_value = to_decimal(value)
    dec_step = to_decimal(step)
    if dec_step <= ZERO:
        raise InvalidPrecisionError(f"精度步长必须大于 0，收到 {dec_step}")

    units = (dec_value / dec_step).to_integral_value(rounding=rounding)
    exponent = dec_step.normalize().as_tuple().exponent
    if isinstance(exponent, int) and exponent < 0:
        quant = Decimal(10) ** exponent
        return (units * dec_step).quantize(quant)
    return (units * dec_step).normalize()


def round_price_to_tick(
    price: Decimal | int | str,
    market: MarketInfo,
    *,
    side: OrderSide | None = None,
) -> Decimal:
    """按交易对 tick_size 对下单价格取整。

    买单默认向下取整以避免超预算；卖单默认向上取整以避免低于挂单底价。
    """
    dec_price = to_decimal(price)
    if dec_price <= ZERO:
        raise InvalidPrecisionError(f"{market.symbol} 委托价格必须大于 0")
    rounding = ROUND_CEILING if side == OrderSide.SELL else ROUND_DOWN
    rounded = round_to_step(dec_price, market.tick_size, rounding=rounding)
    if rounded <= ZERO:
        raise InvalidPrecisionError(
            f"{market.symbol} 取整后价格 {rounded} 无效 (tick_size={market.tick_size})"
        )
    return rounded


def round_amount_to_step(
    amount: Decimal | int | str,
    market: MarketInfo,
) -> Decimal:
    """按交易对 step_size 对下单数量向下取整，避免超出可用余额。"""
    dec_amount = to_decimal(amount)
    if dec_amount <= ZERO:
        raise InvalidPrecisionError(f"{market.symbol} 下单数量必须大于 0")
    return round_to_step(dec_amount, market.step_size, rounding=ROUND_DOWN)


def validate_and_format_order(
    request: OrderRequest,
    market: MarketInfo,
    *,
    exchange: str | None = None,
    reference_price: Decimal | None = None,
) -> tuple[Decimal, Decimal | None, Decimal | None]:
    """统一格式化下单数量/价格/触发价，并校最小下单量与最小名义价值。

    Returns:
        (formatted_amount, formatted_price, formatted_trigger_price)
    """
    formatted_amount = round_amount_to_step(request.amount, market)
    if formatted_amount <= ZERO:
        raise InvalidPrecisionError(
            f"{market.symbol} 下单数量 {request.amount} 按步长 {market.step_size} 取整后为 0",
            exchange=exchange,
        )

    if formatted_amount < market.min_amount:
        raise MinNotionalError(
            f"{market.symbol} 下单数量 {formatted_amount} 低于最小下单量 {market.min_amount}",
            exchange=exchange,
        )

    if market.max_amount is not None and formatted_amount > market.max_amount:
        raise InvalidPrecisionError(
            f"{market.symbol} 下单数量 {formatted_amount} 超过最大允许数量 {market.max_amount}",
            exchange=exchange,
        )

    formatted_price: Decimal | None = None
    if request.price is not None:
        formatted_price = round_price_to_tick(request.price, market, side=request.side)

    raw_trigger = request.trigger_price if request.trigger_price is not None else request.stop_price
    formatted_trigger: Decimal | None = None
    if raw_trigger is not None:
        formatted_trigger = round_price_to_tick(raw_trigger, market, side=request.side)

    effective_price = formatted_price or formatted_trigger or reference_price
    if effective_price is not None and market.min_notional > ZERO:
        notional = formatted_amount * effective_price * market.contract_size
        if notional < market.min_notional:
            raise MinNotionalError(
                f"{market.symbol} 订单名义价值 {notional} 低于最小下单额 {market.min_notional}",
                exchange=exchange,
            )

    return formatted_amount, formatted_price, formatted_trigger
