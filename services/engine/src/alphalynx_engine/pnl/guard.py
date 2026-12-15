"""Lynx Guard 实时仓位守护：Decimal 未实现盈亏、强平距离计算与熔断推送。"""

from dataclasses import dataclass
from decimal import Decimal

from alphalynx_shared.enums import AccountEnvironment, OrderSide
from alphalynx_shared.types import HUNDRED, ZERO, to_utc_ms, utc_now

from alphalynx_engine.exchange_adapters.models import NormalizedPosition
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker, channel_for_user
from alphalynx_engine.risk.models import AccountRiskSnapshot, RiskPolicy


@dataclass(frozen=True, slots=True)
class PositionHealthMetrics:
    """单持仓实时健康度指标（全量 Decimal）。"""

    symbol: str
    side: OrderSide
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    liquidation_price: Decimal | None
    leverage: Decimal
    unrealized_pnl_usdt: Decimal
    roe_pct: Decimal
    liquidation_distance_pct: Decimal | None
    alert_level: str  # healthy | warning | critical


class LynxGuardService:
    """实时监控持仓强平距离、未实现盈亏与账户回撤，及时触发守护告警。"""

    def __init__(
        self,
        *,
        warning_liq_distance_pct: Decimal = Decimal("12"),
        critical_liq_distance_pct: Decimal = Decimal("5"),
    ) -> None:
        self._warning_dist = warning_liq_distance_pct
        self._critical_dist = critical_liq_distance_pct

    def evaluate_position(
        self,
        pos: NormalizedPosition,
        *,
        current_mark_price: Decimal | None = None,
    ) -> PositionHealthMetrics:
        """计算持仓实时未实现盈亏、ROE% 与距离强平价百分比。"""
        mark = current_mark_price if current_mark_price is not None else pos.mark_price
        if pos.side == OrderSide.BUY:
            upnl = (mark - pos.entry_price) * pos.quantity
        else:
            upnl = (pos.entry_price - mark) * pos.quantity

        margin = pos.margin_used
        if margin <= ZERO and pos.leverage > ZERO and pos.entry_price > ZERO:
            margin = (pos.entry_price * pos.quantity) / pos.leverage

        roe_pct = (upnl / margin) * HUNDRED if margin > ZERO else ZERO

        liq_dist: Decimal | None = None
        alert_level = "healthy"
        if pos.liquidation_price is not None and pos.liquidation_price > ZERO and mark > ZERO:
            liq_dist = (abs(mark - pos.liquidation_price) / mark) * HUNDRED
            if liq_dist <= self._critical_dist:
                alert_level = "critical"
            elif liq_dist <= self._warning_dist:
                alert_level = "warning"

        return PositionHealthMetrics(
            symbol=pos.symbol,
            side=pos.side,
            quantity=pos.quantity,
            entry_price=pos.entry_price,
            mark_price=mark,
            liquidation_price=pos.liquidation_price,
            leverage=pos.leverage,
            unrealized_pnl_usdt=upnl,
            roe_pct=roe_pct,
            liquidation_distance_pct=liq_dist,
            alert_level=alert_level,
        )

    async def publish_guard_snapshot(
        self,
        *,
        user_id: str,
        environment: AccountEnvironment,
        positions: list[NormalizedPosition],
        account: AccountRiskSnapshot,
        policy: RiskPolicy,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
    ) -> list[PositionHealthMetrics]:
        """计算并将持仓健康度与账户熔断预警实时推送至用户 Centrifugo 频道。"""
        metrics = [self.evaluate_position(p) for p in positions]
        now_ms = to_utc_ms(utc_now())
        channel = channel_for_user(user_id)

        await bus.publish(
            await seq_tracker.build_envelope(
                channel=channel,
                event_type="pnl_guard_update",
                environment=environment,
                event_ts_ms=now_ms,
                payload={
                    "positions": metrics,
                    "current_equity_usdt": account.current_equity_usdt,
                    "daily_loss_pct": account.daily_loss_pct,
                    "total_drawdown_pct": account.total_drawdown_pct,
                    "daily_loss_limit_pct": policy.daily_loss_limit_pct,
                    "max_drawdown_limit_pct": policy.max_drawdown_limit_pct,
                },
            )
        )

        # 检查是否触发强平临近告警或账户熔断
        critical_positions = [m for m in metrics if m.alert_level == "critical"]
        if (
            critical_positions
            or account.daily_loss_pct >= policy.daily_loss_limit_pct
            or account.total_drawdown_pct >= policy.max_drawdown_limit_pct
        ):
            await bus.publish(
                await seq_tracker.build_envelope(
                    channel=channel,
                    event_type="guard_alert",
                    environment=environment,
                    event_ts_ms=now_ms,
                    payload={
                        "critical_positions": critical_positions,
                        "daily_loss_breached": (
                            account.daily_loss_pct >= policy.daily_loss_limit_pct
                        ),
                        "drawdown_breached": (
                            account.total_drawdown_pct >= policy.max_drawdown_limit_pct
                        ),
                    },
                )
            )
        return metrics
