"""订单统一执行路由器：强制验签 Lynx Shield 令牌后按环境分发（实盘/模拟盘/本地影子盘）。"""

from dataclasses import dataclass
from decimal import Decimal

from alphalynx_shared.enums import AccountEnvironment, OrderStatus
from alphalynx_shared.logging import bind_log_context, get_logger
from alphalynx_shared.types import to_utc_ms, utc_now

from alphalynx_engine.exchange_adapters.base import ExchangeAdapter
from alphalynx_engine.execution.shadow import ShadowFill, ShadowMatchingEngine
from alphalynx_engine.risk.models import OrderIntent, RiskApprovalToken
from alphalynx_engine.risk.shield import LynxShield

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """统一订单执行结果（屏蔽实盘与影子盘差异）。"""

    environment: AccountEnvironment
    is_simulated: bool
    order_id: str
    status: OrderStatus
    fill_price: Decimal | None = None
    filled_quantity: Decimal | None = None
    fee_usdt: Decimal | None = None
    shadow_fill: ShadowFill | None = None


class ExecutionRouter:
    """唯一允许触达交易所下单或影子撮合的执行入口。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        shadow_engine: ShadowMatchingEngine | None = None,
    ) -> None:
        self._shield = shield
        self._shadow = shadow_engine

    async def execute(
        self,
        intent: OrderIntent,
        *,
        risk_token: RiskApprovalToken | None,
        adapter: ExchangeAdapter | None = None,
        shadow_bid: Decimal | None = None,
        shadow_ask: Decimal | None = None,
    ) -> ExecutionResult:
        """强制验证 Lynx Shield 放行令牌后执行下单。"""
        # 铁律：任何路径绕过 Lynx Shield 均立即抛出 RiskTokenVerificationError
        self._shield.verify_token(risk_token, intent)

        with bind_log_context(user_id=intent.user_id, bot_id=intent.bot_id):
            if intent.environment == AccountEnvironment.SHADOW:
                if self._shadow is None:
                    raise RuntimeError("本地影子撮合引擎未初始化")
                bid = shadow_bid if shadow_bid is not None else intent.reference_price
                ask = shadow_ask if shadow_ask is not None else intent.reference_price
                status, fill, order_id = self._shadow.submit_order(
                    intent,
                    best_bid=bid,
                    best_ask=ask,
                    ts_ms=to_utc_ms(utc_now()),
                )
                logger.info(
                    "shadow_order_executed",
                    symbol=intent.symbol,
                    side=intent.side.value,
                    status=status.value,
                    order_id=order_id,
                )
                return ExecutionResult(
                    environment=AccountEnvironment.SHADOW,
                    is_simulated=True,
                    order_id=order_id,
                    status=status,
                    fill_price=fill.price if fill else None,
                    filled_quantity=fill.quantity if fill else None,
                    fee_usdt=fill.fee_usdt if fill else None,
                    shadow_fill=fill,
                )

            if adapter is None:
                raise RuntimeError("实盘/官方模拟盘下单必须提供 ExchangeAdapter")

            order = await adapter.place_order(
                symbol=intent.symbol,
                side=intent.side,
                order_type=intent.order_type,
                quantity=intent.quantity,
                price=intent.price,
                client_order_id=intent.intent_id,
                reduce_only=intent.reduce_only,
            )
            logger.info(
                "exchange_order_executed",
                exchange=intent.exchange.value,
                environment=intent.environment.value,
                symbol=intent.symbol,
                order_id=order.exchange_order_id,
                status=order.status.value,
            )
            return ExecutionResult(
                environment=intent.environment,
                is_simulated=(intent.environment != AccountEnvironment.LIVE),
                order_id=order.exchange_order_id,
                status=order.status,
                fill_price=order.avg_fill_price,
                filled_quantity=order.filled_quantity,
                fee_usdt=order.fee_amount,
            )
