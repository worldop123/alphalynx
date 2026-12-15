"""Lynx Shield 审计落库、平台级风控开关同步与实时告警通知服务。"""

import json
import uuid
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import RiskEvent, TradingModeConfig
from alphalynx_shared.enums import (
    CircuitBreakerAction,
    RiskDecision,
    RiskEventSeverity,
    TradingMode,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import (
    ChannelSequenceTracker,
    channel_for_admin,
    channel_for_user,
)
from alphalynx_engine.risk.models import (
    OrderIntent,
    PlatformRiskState,
    RiskEvaluationResult,
    RiskPolicy,
)

logger = get_logger(__name__)

PLATFORM_RISK_REDIS_KEY = "risk:platform:state"


def _to_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_DNS, raw)


def _to_optional_uuid(raw: str | None) -> uuid.UUID | None:
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


class PlatformRiskController:
    """平台级全局紧急停止、交易所异常暂停与极端行情熔断状态控制器（支持 Redis 同步）。"""

    def __init__(self, redis_client: Redis | None = None) -> None:
        self._redis = redis_client
        self._local = PlatformRiskState()

    def snapshot(self) -> PlatformRiskState:
        """返回本地缓存的平台风控状态快照（用于同步规则链）。"""
        return self._local

    async def refresh(self) -> PlatformRiskState:
        """从 Redis 拉取最新的后台风控状态（未配置 Redis 时返回本地快照）。"""
        if self._redis is None:
            return self._local
        raw = await self._redis.get(PLATFORM_RISK_REDIS_KEY)
        if not raw:
            return self._local
        text = raw.decode() if isinstance(raw, bytes) else str(raw)
        data: dict[str, Any] = json.loads(text)
        self._local = PlatformRiskState(
            global_emergency_stop=bool(data.get("global_emergency_stop", False)),
            paused_exchanges=frozenset(str(x) for x in data.get("paused_exchanges", [])),
            forbidden_symbols=frozenset(str(x).upper() for x in data.get("forbidden_symbols", [])),
            btc_5m_change_pct=Decimal(str(data.get("btc_5m_change_pct", "0"))),
            extreme_market_threshold_pct=Decimal(
                str(data.get("extreme_market_threshold_pct", "5"))
            ),
            emergency_stop_reason=str(data.get("emergency_stop_reason", "平台全局紧急停止已触发")),
        )
        return self._local

    async def _persist(self, state: PlatformRiskState) -> PlatformRiskState:
        self._local = state
        if self._redis is not None:
            payload = {
                "global_emergency_stop": state.global_emergency_stop,
                "paused_exchanges": sorted(state.paused_exchanges),
                "forbidden_symbols": sorted(state.forbidden_symbols),
                "btc_5m_change_pct": format(state.btc_5m_change_pct, "f"),
                "extreme_market_threshold_pct": format(state.extreme_market_threshold_pct, "f"),
                "emergency_stop_reason": state.emergency_stop_reason,
            }
            await self._redis.set(PLATFORM_RISK_REDIS_KEY, json.dumps(payload))
        return state

    async def set_global_emergency_stop(
        self, enabled: bool, *, reason: str = "后台触发全局紧急停止"
    ) -> PlatformRiskState:
        """开启或关闭全平台全局紧急停止开关。"""
        cur = self._local
        return await self._persist(
            PlatformRiskState(
                global_emergency_stop=enabled,
                paused_exchanges=cur.paused_exchanges,
                forbidden_symbols=cur.forbidden_symbols,
                btc_5m_change_pct=cur.btc_5m_change_pct,
                extreme_market_threshold_pct=cur.extreme_market_threshold_pct,
                emergency_stop_reason=reason if enabled else "正常",
            )
        )

    async def set_exchange_paused(self, exchange: str, paused: bool) -> PlatformRiskState:
        """标记或解除某交易所的异常暂停状态。"""
        cur = self._local
        ex_set = set(cur.paused_exchanges)
        if paused:
            ex_set.add(exchange.lower())
        else:
            ex_set.discard(exchange.lower())
        return await self._persist(
            PlatformRiskState(
                global_emergency_stop=cur.global_emergency_stop,
                paused_exchanges=frozenset(ex_set),
                forbidden_symbols=cur.forbidden_symbols,
                btc_5m_change_pct=cur.btc_5m_change_pct,
                extreme_market_threshold_pct=cur.extreme_market_threshold_pct,
                emergency_stop_reason=cur.emergency_stop_reason,
            )
        )

    async def sync_forbidden_symbols(self, symbols: set[str] | frozenset[str]) -> PlatformRiskState:
        """同步机会雷达质量过滤/下架/平台黑名单到风控禁止交易列表。"""
        cur = self._local
        normalized = frozenset(str(s).upper() for s in symbols)
        return await self._persist(
            PlatformRiskState(
                global_emergency_stop=cur.global_emergency_stop,
                paused_exchanges=cur.paused_exchanges,
                forbidden_symbols=normalized,
                btc_5m_change_pct=cur.btc_5m_change_pct,
                extreme_market_threshold_pct=cur.extreme_market_threshold_pct,
                emergency_stop_reason=cur.emergency_stop_reason,
            )
        )

    async def update_btc_5m_change(
        self,
        change_pct: Decimal,
        *,
        threshold_pct: Decimal | None = None,
    ) -> PlatformRiskState:
        """更新 BTC 5 分钟涨跌幅，触发或解除极端行情全平台熔断。"""
        cur = self._local
        return await self._persist(
            PlatformRiskState(
                global_emergency_stop=cur.global_emergency_stop,
                paused_exchanges=cur.paused_exchanges,
                forbidden_symbols=cur.forbidden_symbols,
                btc_5m_change_pct=change_pct,
                extreme_market_threshold_pct=(
                    threshold_pct if threshold_pct is not None else cur.extreme_market_threshold_pct
                ),
                emergency_stop_reason=cur.emergency_stop_reason,
            )
        )


async def load_risk_policy_from_db(
    session: AsyncSession,
    mode: TradingMode,
    *,
    extreme_mode_enabled: bool = False,
    extreme_risk_acknowledged: bool = False,
) -> RiskPolicy:
    """从 trading_modes 配置表加载最新后台调整参数并构建 RiskPolicy。"""
    row = await session.scalar(
        select(TradingModeConfig).where(TradingModeConfig.mode == mode.value)
    )
    if row is None:
        return RiskPolicy.from_mode(
            mode,
            extreme_mode_enabled=extreme_mode_enabled,
            extreme_risk_acknowledged=extreme_risk_acknowledged,
        )

    action = CircuitBreakerAction(row.circuit_breaker_action)
    return RiskPolicy(
        mode=mode,
        max_leverage=row.max_leverage,
        risk_per_trade_pct=row.risk_per_trade_pct,
        daily_loss_limit_pct=row.daily_loss_limit_pct,
        max_drawdown_limit_pct=row.max_drawdown_limit_pct,
        allowed_strategies=tuple(row.allowed_strategies or ()),
        is_circuit_breaker_enabled=True,
        extreme_mode_enabled=(extreme_mode_enabled if mode == TradingMode.EXTREME else False),
        extreme_risk_acknowledged=(
            extreme_risk_acknowledged if mode == TradingMode.EXTREME else False
        ),
        max_extreme_equity_usdt=row.max_equity_usdt or Decimal("200"),
        circuit_breaker_action=action,
    )


class RiskAuditService:
    """将每一笔风控决策持久化写入 risk_events 表，并推送实时通知。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        bus: RedisEventBus | None = None,
        seq_tracker: ChannelSequenceTracker | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._bus = bus
        self._seq_tracker = seq_tracker or ChannelSequenceTracker()

    async def record_decision(
        self,
        intent: OrderIntent,
        result: RiskEvaluationResult,
        *,
        order_id: str | None = None,
        session: AsyncSession | None = None,
    ) -> RiskEvent | None:
        """持久化风控决策（ALLOW / REDUCE / REJECT / CIRCUIT_BREAK）并触发实时通知。"""
        action = (
            "reduce"
            if result.was_reduced and result.approved
            else ("allow" if result.approved else "reject")
        )
        final_qty = (
            result.adjusted_intent.quantity
            if result.adjusted_intent is not None
            else intent.quantity
        )
        context_payload: dict[str, Any] = {
            "intent_id": intent.intent_id,
            "exchange": intent.exchange.value,
            "environment": intent.environment.value,
            "side": intent.side.value,
            "order_type": intent.order_type.value,
            "ai_assisted": intent.ai_assisted,
            "was_reduced": result.was_reduced,
            "auto_pause_bot": result.auto_pause_bot,
            "metrics": dict(result.metrics),
            "stp_params": dict(result.stp_params),
            "applied_rules": [
                {
                    "rule": tr.rule_name,
                    "action": tr.action.value,
                    "code": tr.rule_code,
                    "before_qty": format(tr.before_quantity, "f"),
                    "after_qty": format(tr.after_quantity, "f"),
                }
                for tr in result.applied_rules
            ],
        }

        notified = False
        if self._bus is not None:
            now_ms = to_utc_ms(utc_now())
            notify_payload: dict[str, Any] = {
                "bot_id": intent.bot_id,
                "symbol": intent.symbol,
                "rule_code": result.rule_code,
                "decision": result.decision.value,
                "action": action,
                "severity": result.severity.value,
                "reason": result.reason,
                "original_quantity": format(intent.quantity, "f"),
                "adjusted_quantity": format(final_qty, "f"),
                "auto_pause_bot": result.auto_pause_bot,
            }
            user_ch = channel_for_user(intent.user_id)
            await self._bus.publish(
                await self._seq_tracker.build_envelope(
                    channel=user_ch,
                    event_type="risk_event",
                    environment=intent.environment,
                    event_ts_ms=now_ms,
                    payload=notify_payload,
                )
            )
            if (
                result.severity == RiskEventSeverity.CRITICAL
                or result.decision == RiskDecision.CIRCUIT_BREAK
                or not result.approved
            ):
                await self._bus.publish(
                    await self._seq_tracker.build_envelope(
                        channel=channel_for_admin("risk"),
                        event_type="admin_risk_alert",
                        environment=intent.environment,
                        event_ts_ms=now_ms,
                        payload={"user_id": intent.user_id, **notify_payload},
                    )
                )
            notified = True

        row = RiskEvent(
            tenant_id=_to_uuid(intent.tenant_id),
            user_id=_to_uuid(intent.user_id),
            bot_id=_to_optional_uuid(intent.bot_id),
            order_id=_to_optional_uuid(order_id),
            symbol=intent.symbol,
            action=action,
            original_quantity=intent.quantity,
            adjusted_quantity=final_qty if result.approved else ZERO,
            notified=notified,
            rule_code=result.rule_code,
            decision=result.decision.value,
            severity=result.severity.value,
            reason=result.reason,
            context_json=context_payload,
            occurred_at=utc_now(),
        )

        if session is not None:
            session.add(row)
            await session.flush()
            return row

        if self._session_factory is not None:
            async with self._session_factory() as own_session, own_session.begin():
                own_session.add(row)
                await own_session.flush()
            return row

        logger.info(
            "risk_event_recorded_in_memory",
            rule_code=result.rule_code,
            decision=result.decision.value,
            action=action,
            notified=notified,
        )
        return row
