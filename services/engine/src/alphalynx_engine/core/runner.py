"""多 worker 机器人运行时引擎：分片调度、心跳接管、启动对账、幽灵仓位检测与控制指令消费。"""

import asyncio
import contextlib
import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import (
    AiDecisionRecord,
    Bot,
    BotEvent,
    BotFill,
    BotLog,
    BotOrder,
    ExchangeAccount,
    ExchangeCredential,
    NotificationRecord,
    RiskEvent,
    TerminalOrderRecord,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    RiskEventSeverity,
)
from alphalynx_shared.logging import bind_log_context, get_logger
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_decimal, to_utc_ms, utc_now
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.core.events import (
    AISignalEvent,
    BarEvent,
    FillEvent,
    FundingEvent,
    OrderBookEvent,
    OrderUpdateEvent,
    StrategyEvent,
    TickEvent,
    TimerEvent,
)
from alphalynx_engine.core.execution_gateway import (
    BotExecutionGateway,
    GatewayDispatchOutcome,
    ShadowPaperBroker,
)
from alphalynx_engine.core.pnl_tracker import BotPnlTracker
from alphalynx_engine.ssot import (
    classify_order_source,
    detect_bot_external_conflicts,
    fetch_account_bills_compat,
    fetch_all_open_orders_compat,
    normalize_fee_to_usdt,
    symbol_match_key,
)
from alphalynx_engine.core.registry import StrategyRegistry, get_strategy_registry
from alphalynx_engine.core.state_machine import BotStateMachine
from alphalynx_engine.core.strategy import BaseStrategy, CoreStrategyContext
from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_engine.realtime.events import channel_for_bot, channel_for_user
from alphalynx_engine.realtime.normalizer import EventNormalizer
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RiskEvaluationContext,
    RiskEvaluationResult,
    RiskPolicy,
    RiskRuleConfig,
)
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.streams.pool_manager import ConsistentHashRing, RedisDistributedLock

logger = get_logger(__name__)

BOT_COMMAND_STREAM = "alphalynx:bot:commands"


class BotControlCommand(BaseModel):
    """通过 Redis Streams 下发的机器人控制指令。"""

    command_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    bot_id: str = Field(min_length=1)
    action: str = Field(pattern="^(start|pause|stop|update_params|emergency_close)$")
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="control_command")
    issued_at_ms: int = Field(default_factory=lambda: to_utc_ms(utc_now()))


async def publish_bot_command(
    redis_client: Redis,
    command: BotControlCommand,
    *,
    stream_key: str = BOT_COMMAND_STREAM,
) -> str:
    """将控制指令写入 Redis Streams 供目标 BotRunner worker 消费。"""
    entry_id = await redis_client.xadd(
        stream_key,
        {"command": command.model_dump_json()},
        maxlen=20000,
        approximate=True,
    )
    return entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)


def _resolve_active_status(bot: Bot, env: AccountEnvironment) -> BotStatus:
    """根据运行环境与模式决定启动或恢复后的目标运行状态（paper/running）。"""
    sim_envs = {
        AccountEnvironment.DEMO,
        AccountEnvironment.TESTNET,
        AccountEnvironment.SHADOW,
    }
    return BotStatus.PAPER if env in sim_envs and bot.mode == "paper" else BotStatus.RUNNING


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    """机器人启动或运行期对账报告（含双层账本修复与外部手动冲突检测）。"""

    bot_id: str
    order_diffs: int
    missing_fills_recovered: int
    bills_applied: int = 0
    ghost_positions_detected: tuple[str, ...] = ()
    conflicts_detected: tuple[str, ...] = ()
    repaired_positions: int = 0
    paused_for_conflict: bool = False


@dataclass(slots=True)
class BotInstanceRuntime:
    """单个托管中机器人的完整运行上下文、策略实例、风控网关与盈亏账本。"""

    bot: Bot
    strategy: BaseStrategy[Any]
    ctx: CoreStrategyContext
    gateway: BotExecutionGateway
    pnl_tracker: BotPnlTracker
    policy: RiskPolicy
    environment: AccountEnvironment
    adapter: ExchangeAdapter | None = None
    shadow_broker: ShadowPaperBroker | None = None
    day_start_equity: Decimal = ZERO
    peak_equity: Decimal = ZERO
    _session_factory: async_sessionmaker[AsyncSession] | None = None
    _normalizer: EventNormalizer | None = None
    _pending_outcomes: list[GatewayDispatchOutcome] = field(default_factory=list)
    _active_tp_sl: dict[str, tuple[Decimal | None, Decimal | None]] = field(default_factory=dict)
    _last_entry_ms: dict[str, int] = field(default_factory=dict)
    _closing_symbols: set[str] = field(default_factory=set)
    _last_thought_logged: dict[str, tuple[str, float]] = field(default_factory=dict)
    _order_chase_counts: dict[str, int] = field(default_factory=dict)

    def build_risk_snapshot(self) -> AccountRiskSnapshot:
        """基于最新实时权益生成风控检查账户快照。"""
        eq = self.pnl_tracker.equity_usdt
        if eq > self.peak_equity:
            self.peak_equity = eq
        daily_start = self.day_start_equity or self.pnl_tracker.allocated_capital
        peak = self.peak_equity or self.pnl_tracker.allocated_capital
        return AccountRiskSnapshot(
            current_equity_usdt=eq,
            peak_equity_usdt=peak,
            daily_start_equity_usdt=daily_start,
            daily_pnl_usdt=eq - daily_start,
        )

    async def handle_submitted_intent(self, intent: OrderIntent) -> GatewayDispatchOutcome:
        """策略提交下单意图的唯一回调：强制过 Lynx Shield、执行并持久化订单/成交。"""
        # 严禁平仓越界影响到用户手工持仓：reduce_only 严格钳位在本机器人自有持仓数量内
        if intent.reduce_only and intent.quantity > ZERO:
            own_pos_abs = abs(self.ctx.get_position(intent.symbol))
            if own_pos_abs <= ZERO:
                out = GatewayDispatchOutcome(
                    approved=False,
                    risk_result=RiskEvaluationResult(
                        decision=RiskDecision.REJECTED,
                        rule_code="BOT_ALREADY_FLAT",
                        severity=RiskEventSeverity.INFO,
                        reason="本机器人自有持仓已归零，已跳过平仓指令以隔离保护外部手工仓位",
                        adjusted_intent=intent,
                    ),
                    order_event=None,
                    fill_event=None,
                )
                self._pending_outcomes.append(out)
                return out
            if intent.quantity > own_pos_abs:
                intent = replace(intent, quantity=own_pos_abs)
        # 预算硬上限保护：禁止单个机器人（尤其现货定投/网格或小资金实盘）超配占用共享钱包资金
        if not intent.reduce_only and intent.reference_price > ZERO and intent.quantity > ZERO:
            is_spot_mkt = str(self.bot.market_type or "").strip().lower() == "spot"
            eq_now = self.pnl_tracker.equity_usdt
            max_cap = eq_now if eq_now > ZERO else self.pnl_tracker.allocated_capital
            cur_sym_qty = self.ctx.get_position(intent.symbol)
            is_increasing_pos = (
                cur_sym_qty == ZERO
                or (cur_sym_qty > ZERO and intent.side == OrderSide.BUY)
                or (cur_sym_qty < ZERO and intent.side == OrderSide.SELL)
            )
            if is_increasing_pos and max_cap > ZERO:
                open_notional = ZERO
                for sym_k, bk in self.pnl_tracker.positions.items():
                    if bk.signed_qty == ZERO:
                        continue
                    px_ref = bk.mark_price if bk.mark_price > ZERO else bk.avg_entry_price
                    if px_ref > ZERO:
                        open_notional += abs(bk.signed_qty) * px_ref
                if is_spot_mkt and intent.side == OrderSide.BUY:
                    budget_limit = max_cap
                else:
                    eff_lev = max(ONE, self.ctx.leverage, intent.leverage)
                    budget_limit = max_cap * eff_lev
                new_notional = intent.quantity * intent.reference_price
                if open_notional + new_notional > budget_limit * Decimal("1.02"):
                    reason = (
                        f"超出机器人预算敞口上限（已占用 ${open_notional:.2f} + 本单 ${new_notional:.2f} > "
                        f"上限 ${budget_limit:.2f}），已拦截加仓"
                    )
                    await self._write_log("WARNING", f"{intent.symbol} {reason}")
                    out = GatewayDispatchOutcome(
                        approved=False,
                        risk_result=RiskEvaluationResult(
                            decision=RiskDecision.REJECTED,
                            rule_code="BOT_BUDGET_CAP_EXCEEDED",
                            severity=RiskEventSeverity.WARNING,
                            reason=reason,
                            adjusted_intent=intent,
                        ),
                        order_event=None,
                        fill_event=None,
                    )
                    self._pending_outcomes.append(out)
                    return out
        # 若策略未显式给出止损价，但策略参数已配置 stop_loss_pct，则自动补全止损价以精确核算单笔风险
        if (
            not intent.reduce_only
            and intent.stop_loss_price is None
            and intent.reference_price > ZERO
        ):
            sp_map = self.bot.strategy_params or {}
            raw_sl_pct = sp_map.get("stop_loss_pct") if sp_map.get("stop_loss_pct") is not None else sp_map.get("probe_stop_loss_pct")
            if raw_sl_pct is not None:
                try:
                    sl_pct = to_decimal(raw_sl_pct)
                except Exception:
                    sl_pct = ZERO
                if ZERO < sl_pct < Decimal("50"):
                    if intent.side == OrderSide.BUY:
                        auto_sl = intent.reference_price * (ONE - sl_pct / HUNDRED)
                    else:
                        auto_sl = intent.reference_price * (ONE + sl_pct / HUNDRED)
                    if auto_sl > ZERO:
                        intent = replace(intent, stop_loss_price=auto_sl)
        resting = self.shadow_broker.get_resting_refs() if self.shadow_broker is not None else ()
        cached_ob = self.ctx.get_orderbook(intent.symbol)
        risk_ctx = RiskEvaluationContext(
            config=RiskRuleConfig(
                allow_quantity_reduction=True,
                allow_risk_reduction=True,
            )
        )
        try:
            outcome = await self.gateway.execute_intent(
                intent,
                account=self.build_risk_snapshot(),
                resting_orders=resting,
                risk_context=risk_ctx,
                orderbook=cached_ob,
            )
        except Exception as exc:  # noqa: BLE001
            err_l = str(exc).lower()
            if intent.reduce_only and (
                "51169" in err_l
                or "don't have any positions" in err_l
                or "reduceonly" in err_l
                or "reduce-only" in err_l
            ):
                bk = self.pnl_tracker.positions.get(intent.symbol)
                if bk is not None:
                    bk.signed_qty = ZERO
                    bk.avg_entry_price = ZERO
                self._sync_ctx_positions()
                self._active_tp_sl.pop(intent.symbol, None)
                await self._write_log(
                    "INFO",
                    f"{intent.symbol} 交易所已无持仓，已自动清除本地陈旧仓位记录并恢复空仓",
                )
                return GatewayDispatchOutcome(
                    approved=False,
                    risk_result=RiskEvaluationResult(
                        decision=RiskDecision.REJECTED,
                        rule_code="EXCHANGE_ALREADY_FLAT",
                        severity=RiskEventSeverity.INFO,
                        reason="交易所该方向已无持仓，跳过重复平仓",
                    ),
                    is_simulated=(self.environment != AccountEnvironment.LIVE),
                )
            raise
        self._pending_outcomes.append(outcome)

        if not outcome.approved:
            if outcome.risk_result.decision == RiskDecision.CIRCUIT_BREAK:
                if self.environment != AccountEnvironment.LIVE:
                    # 模拟盘/测试网训练永不停止：记录事件后自动重置回撤基线并继续运行喂数
                    base_eq = max(self.pnl_tracker.equity_usdt, self.bot.allocated_equity_usdt or Decimal("100"))
                    self.day_start_equity = base_eq
                    self.peak_equity = base_eq
                    self.pnl_tracker.peak_equity_usdt = base_eq
                    await self._write_log(
                        "WARNING",
                        f"模拟盘训练保护触发({outcome.risk_result.reason})，已自动重置回撤基线并继续运行以持续训练模型",
                    )
                else:
                    async with self._open_session() as session:
                        await BotStateMachine.transition(
                            self.bot,
                            BotStatus.CIRCUIT_BROKEN,
                            reason=f"触发 Lynx Shield 风控熔断: {outcome.risk_result.reason}",
                            session=session,
                        )
                    await self._write_log(
                        "ERROR",
                        f"风控熔断触发已停止机器人: {outcome.risk_result.reason}",
                    )
            elif outcome.risk_result.auto_pause_bot:
                if self.environment != AccountEnvironment.LIVE:
                    base_eq = max(self.pnl_tracker.equity_usdt, self.bot.allocated_equity_usdt or Decimal("100"))
                    self.day_start_equity = base_eq
                    self.peak_equity = base_eq
                    self.pnl_tracker.peak_equity_usdt = base_eq
                    if getattr(self.strategy, "_reflection", None) and isinstance(self.strategy._reflection, dict):
                        self.strategy._reflection["loss_streak"] = 0
                    await self._write_log(
                        "WARNING",
                        f"模拟盘连亏保护触发({outcome.risk_result.reason})，已自动重置连亏计数并继续运行喂数",
                    )
                else:
                    async with self._open_session() as session:
                        if BotStateMachine.can_transition(self.bot.status, BotStatus.PAUSED):
                            await BotStateMachine.transition(
                                self.bot,
                                BotStatus.PAUSED,
                                reason=f"风控连续亏损触发自动暂停: {outcome.risk_result.reason}",
                                session=session,
                            )
                    await self._write_log(
                        "WARNING",
                        f"连续亏损触发机器人自动暂停 ({intent.symbol}): {outcome.risk_result.reason}",
                    )
            else:
                await self._write_log(
                    "WARNING",
                    f"风控拒绝下单 ({intent.symbol}): {outcome.risk_result.reason}",
                )
            return outcome

        if outcome.order_event is not None:
            adjusted_meta = (
                outcome.risk_result.adjusted_intent.metadata
                if outcome.risk_result.adjusted_intent
                else intent.metadata
            ) or {}
            smart_note = str(adjusted_meta.get("smart_pricing_reason") or "").strip()
            if smart_note:
                await self._write_log("INFO", f"[{intent.symbol}] {smart_note}")
            await self._persist_order_and_fill(outcome.order_event, outcome.fill_event)
            if not intent.reduce_only and self.ctx.get_position(intent.symbol) != ZERO:
                self._last_entry_ms[intent.symbol] = outcome.order_event.ts_ms or to_utc_ms(utc_now())
                raw_tp = (intent.metadata or {}).get("take_profit_price")
                tp_val = Decimal(str(raw_tp)) if raw_tp else None
                sl_val = outcome.risk_result.adjusted_intent.stop_loss_price if outcome.risk_result.adjusted_intent else intent.stop_loss_price
                if sl_val is not None or tp_val is not None:
                    self._active_tp_sl[intent.symbol] = (sl_val, tp_val)
            elif intent.reduce_only and self.ctx.get_position(intent.symbol) == ZERO:
                self._active_tp_sl.pop(intent.symbol, None)
                self._last_entry_ms.pop(intent.symbol, None)
        return outcome

    @contextlib.asynccontextmanager
    async def _open_session(self) -> Any:
        if self._session_factory is None:
            yield None
            return
        async with self._session_factory() as session, session.begin():
            yield session

    async def _write_log(
        self,
        level: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> None:
        if self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                session.add(
                    BotLog(
                        tenant_id=self.bot.tenant_id,
                        user_id=self.bot.user_id,
                        bot_id=self.bot.id,
                        level=level,
                        logger_name="bot_runner",
                        message=message,
                        context_json=dict(context or {}),
                        logged_at=utc_now(),
                    )
                )

    async def _persist_order_and_fill(
        self,
        order_ev: OrderUpdateEvent,
        fill_ev: FillEvent | None,
    ) -> None:
        order_db_id: uuid.UUID | None = None
        if self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                order_row = await self.pnl_tracker.persist_order(session, order_ev)
                order_db_id = order_row.id

        await self.strategy.on_order_update(order_ev)

        if fill_ev is not None:
            self._order_chase_counts.pop(fill_ev.symbol, None)
            realized = self.pnl_tracker.apply_fill(fill_ev)
            final_fill = FillEvent(
                trade_id=fill_ev.trade_id,
                order_id=fill_ev.order_id,
                client_order_id=fill_ev.client_order_id,
                symbol=fill_ev.symbol,
                side=fill_ev.side,
                price=fill_ev.price,
                amount=fill_ev.amount,
                fee=fill_ev.fee,
                fee_currency=fill_ev.fee_currency,
                realized_pnl=realized,
                ts_ms=fill_ev.ts_ms,
            )
            if self._session_factory is not None:
                async with self._session_factory() as session, session.begin():
                    await self.pnl_tracker.persist_fill(
                        session, final_fill, order_db_id=order_db_id
                    )
                    await self.pnl_tracker.persist_snapshot_and_bot_stats(session)
            self._sync_ctx_positions()
            await self.strategy.on_fill(final_fill)

        await self.persist_strategy_state()
        if self._normalizer is not None:
            await self._normalizer.emit(
                event_type="bot_order_update",
                exchange=self.bot.exchange,
                env=self.environment,
                channel=channel_for_bot(str(self.bot.id)),
                payload={
                    "order_id": order_ev.order_id,
                    "symbol": order_ev.symbol,
                    "status": order_ev.status,
                    "filled": str(order_ev.filled),
                    "equity_usdt": str(self.pnl_tracker.equity_usdt),
                    "return_pct": str(self.pnl_tracker.return_pct),
                },
                exchange_ts=order_ev.ts_ms or to_utc_ms(utc_now()),
                user_id=str(self.bot.user_id),
                bot_id=str(self.bot.id),
                symbol=order_ev.symbol,
            )

    def _sync_ctx_positions(self) -> None:
        positions = {sym: book.signed_qty for sym, book in self.pnl_tracker.positions.items()}
        entries = {sym: book.avg_entry_price for sym, book in self.pnl_tracker.positions.items()}
        self.ctx.sync_account_state(
            equity_usdt=self.pnl_tracker.equity_usdt,
            balances={"USDT": self.pnl_tracker.equity_usdt},
            positions=positions,
            avg_entry_prices=entries,
        )

    async def persist_strategy_state(self) -> None:
        """持久化策略 save_state() 到 bots.strategy_state_json。"""
        saved = self.strategy.save_state()
        self.bot.strategy_state_json = saved
        if self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                row = await session.scalar(select(Bot).where(Bot.id == self.bot.id))
                if row is not None:
                    row.strategy_state_json = saved

    async def dispatch_event(self, event: StrategyEvent) -> list[GatewayDispatchOutcome]:
        """将 8 类标准事件分发至策略生命周期与影子盘撮合器。"""
        if self.bot.status not in {BotStatus.RUNNING.value, BotStatus.PAPER.value}:
            return []
        self._pending_outcomes.clear()
        with bind_log_context(user_id=str(self.bot.user_id), bot_id=str(self.bot.id)):
            if isinstance(event, BarEvent):
                self.ctx.ingest_bar(event)
                self.pnl_tracker.on_mark_price(event.symbol, event.close)
                if self.shadow_broker is not None:
                    matched = self.shadow_broker.on_market_price(
                        symbol=event.symbol,
                        high=event.high,
                        low=event.low,
                        ts_ms=event.open_time_ms,
                    )
                    for ord_ev, fill_ev in matched:
                        await self._persist_order_and_fill(ord_ev, fill_ev)
                await self.strategy.on_bar(event)
                refl = getattr(self.strategy, "_reflection", None)
                if isinstance(refl, dict):
                    pending_ai = refl.pop("pending_ai_decision", None)
                    if isinstance(pending_ai, dict) and self._session_factory is not None:
                        try:
                            reason_txt = str(pending_ai.get("reason_zh") or "")
                            sum_raw = json.dumps(pending_ai, ensure_ascii=False, sort_keys=True)
                            sum_hash = hashlib.sha256(sum_raw.encode("utf-8")).hexdigest()
                            async with self._session_factory() as session, session.begin():
                                session.add(
                                    AiDecisionRecord(
                                        tenant_id=self.bot.tenant_id,
                                        user_id=self.bot.user_id,
                                        bot_id=self.bot.id,
                                        symbol=str(pending_ai.get("symbol") or event.symbol),
                                        timeframe=event.timeframe,
                                        regime=str(pending_ai.get("regime") or "range")[:24],
                                        action=str(pending_ai.get("action") or "hold")[:24],
                                        confidence=to_decimal(pending_ai.get("confidence") or 0),
                                        summary_hash=sum_hash,
                                        input_summary_json={
                                            "close_px": pending_ai.get("close_px"),
                                            "signal_score": pending_ai.get("signal_score"),
                                            "expected_bps": pending_ai.get("expected_bps"),
                                            "prob_up": pending_ai.get("prob_up"),
                                            "ret_4_pct": pending_ai.get("ret_4_pct"),
                                            "ret_24_pct": pending_ai.get("ret_24_pct"),
                                        },
                                        expert_opinions_json=[
                                            {
                                                "expert": "DeepSeek Live Primary",
                                                "action": pending_ai.get("action"),
                                                "confidence": pending_ai.get("confidence"),
                                                "reason": reason_txt,
                                            },
                                            {
                                                "expert": "Local Quant Auxiliary",
                                                "signal_score": pending_ai.get("signal_score"),
                                                "expected_bps": pending_ai.get("expected_bps"),
                                                "prob_up": pending_ai.get("prob_up"),
                                            },
                                        ],
                                        final_decision_json=pending_ai,
                                        prompt_versions_json={"deepseek": "live-primary-v2"},
                                        risk_decision="advisory",
                                        risk_reason=reason_txt,
                                        fallback_triggered=False,
                                    )
                                )
                        except Exception as exc:
                            logger.warning(
                                "persist_ai_decision_failed",
                                bot_id=str(self.bot.id),
                                error=str(exc),
                            )
                    thought = str(refl.get("last_thought_zh") or "").strip()
                    if thought:
                        import time as _t

                        now_mono = _t.monotonic()
                        prev_t, prev_ts = self._last_thought_logged.get(event.symbol, ("", 0.0))
                        if thought != prev_t or (now_mono - prev_ts) >= 300.0:
                            self._last_thought_logged[event.symbol] = (thought, now_mono)
                            await self._write_log("INFO", f"[{event.symbol}] {thought}")
                            await self.persist_strategy_state()

            elif isinstance(event, TickEvent):
                self.ctx.ingest_tick(event)
                self.pnl_tracker.on_mark_price(event.symbol, event.last)
                if self.shadow_broker is not None:
                    matched = self.shadow_broker.on_market_price(
                        symbol=event.symbol,
                        high=event.last,
                        low=event.last,
                        bid=event.bid,
                        ask=event.ask,
                        ts_ms=event.ts_ms,
                    )
                    for ord_ev, fill_ev in matched:
                        await self._persist_order_and_fill(ord_ev, fill_ev)
                await self.strategy.on_tick(event)
                # 运行时级硬止损/止盈巡检保护：覆盖未重写 on_tick 的全部策略，防止扛单扩大亏损
                pos_qty = self.ctx.get_position(event.symbol)
                tp_sl = self._active_tp_sl.get(event.symbol)
                opened_ms = self._last_entry_ms.get(event.symbol, 0)
                same_dispatch_window = opened_ms > 0 and (event.ts_ms - opened_ms) < 5000
                if (
                    pos_qty != ZERO
                    and tp_sl is not None
                    and event.last > ZERO
                    and event.symbol not in self._closing_symbols
                    and not same_dispatch_window
                ):
                    sl_px, tp_px = tp_sl
                    hit_reason: str | None = None
                    if pos_qty > ZERO:
                        if sl_px is not None and sl_px > ZERO and event.last <= sl_px:
                            hit_reason = f"触发多单实时止损 ({event.last} <= {sl_px})"
                        elif tp_px is not None and tp_px > ZERO and event.last >= tp_px:
                            hit_reason = f"触发多单实时止盈 ({event.last} >= {tp_px})"
                    else:
                        if sl_px is not None and sl_px > ZERO and event.last >= sl_px:
                            hit_reason = f"触发空单实时止损 ({event.last} >= {sl_px})"
                        elif tp_px is not None and tp_px > ZERO and event.last <= tp_px:
                            hit_reason = f"触发空单实时止盈 ({event.last} <= {tp_px})"
                    if hit_reason is not None:
                        self._closing_symbols.add(event.symbol)
                        try:
                            await self.ctx.close_position(event.symbol, urgent=True, reason=hit_reason)
                            self._active_tp_sl.pop(event.symbol, None)
                            await self._write_log("INFO", f"{event.symbol} {hit_reason}")
                        finally:
                            self._closing_symbols.discard(event.symbol)

            elif isinstance(event, OrderBookEvent):
                self.ctx.ingest_orderbook(event)
                await self.strategy.on_orderbook(event)

            elif isinstance(event, FundingEvent):
                self.ctx.ingest_funding(event)
                if event.mark_price is not None:
                    self.pnl_tracker.on_mark_price(event.symbol, event.mark_price)
                    if self.shadow_broker is not None:
                        fee = self.shadow_broker.apply_funding_rate(
                            symbol=event.symbol,
                            funding_rate=event.funding_rate,
                            mark_price=event.mark_price,
                        )
                        if fee != ZERO:
                            self.pnl_tracker.on_funding_fee(fee)
                await self.strategy.on_funding(event)

            elif isinstance(event, OrderUpdateEvent):
                await self._persist_order_and_fill(event, None)

            elif isinstance(event, FillEvent):
                await self._persist_order_and_fill(
                    OrderUpdateEvent(
                        order_id=event.order_id,
                        client_order_id=event.client_order_id,
                        symbol=event.symbol,
                        side=event.side,
                        order_type="market",
                        status="filled",
                        amount=event.amount,
                        filled=event.amount,
                        average_price=event.price,
                        ts_ms=event.ts_ms,
                    ),
                    event,
                )

            elif isinstance(event, TimerEvent):
                await self.strategy.on_timer(event)
                if self._session_factory is not None:
                    async with self._session_factory() as session, session.begin():
                        await self.pnl_tracker.persist_snapshot_and_bot_stats(session)

            elif isinstance(event, AISignalEvent):
                await self.strategy.on_ai_signal(event)

        return list(self._pending_outcomes)

    async def emergency_close_all(self, *, reason: str) -> list[GatewayDispatchOutcome]:
        """紧急平仓：撤消挂单并以 reduce_only 市价全平全部持仓（仍受风控审计）。"""
        await self.gateway.cancel_all(None)
        outcomes: list[GatewayDispatchOutcome] = []
        for sym, book in list(self.pnl_tracker.positions.items()):
            if book.signed_qty == ZERO:
                continue
            out = await self.ctx.close_position(sym)
            if isinstance(out, GatewayDispatchOutcome):
                outcomes.append(out)

        if self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                await BotStateMachine.transition(
                    self.bot,
                    BotStatus.STOPPED,
                    reason=f"紧急平仓触发: {reason}",
                    session=session,
                )
                session.add(
                    BotEvent(
                        tenant_id=self.bot.tenant_id,
                        user_id=self.bot.user_id,
                        bot_id=self.bot.id,
                        event_type="emergency_close",
                        reason=reason,
                        payload_json={"closed_orders": len(outcomes)},
                        occurred_at=utc_now(),
                    )
                )
        await self.strategy.on_stop()
        return outcomes


class BotWorkerManager:
    """多进程分布式机器人运行时管理器：分片、心跳接管、启动对账与控制指令消费。"""

    def __init__(
        self,
        *,
        worker_id: str,
        redis_client: Redis,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        decryptor: EngineAccountDecryptor | None = None,
        registry: StrategyRegistry | None = None,
        normalizer: EventNormalizer | None = None,
        shield: LynxShield | None = None,
        heartbeat_ttl_seconds: int = 15,
        lock_ttl_seconds: int = 15,
        adapter_override: ExchangeAdapter | None = None,
    ) -> None:
        self.worker_id = worker_id
        self._redis = redis_client
        self._session_factory = session_factory
        self._decryptor = decryptor
        self._registry = registry or get_strategy_registry()
        self._normalizer = normalizer
        self._shield = shield or LynxShield(signing_secret=secrets.token_urlsafe(32))
        self._heartbeat_ttl = heartbeat_ttl_seconds
        self._lock_ttl = lock_ttl_seconds
        self._adapter_override = adapter_override

        self._active_workers: list[str] = [worker_id]
        self._ring = ConsistentHashRing([worker_id])
        self._runtimes: dict[str, BotInstanceRuntime] = {}
        self._locks: dict[str, RedisDistributedLock] = {}
        self._shared_adapters: dict[str, ExchangeAdapter] = {}
        self._cmd_cursor = "0-0"

    async def _release_adapter_if_unused(self, adapter: ExchangeAdapter | None) -> None:
        if adapter is None or self._adapter_override is not None:
            return
        for rt in self._runtimes.values():
            if rt.adapter is adapter:
                return
        for k, cached in list(self._shared_adapters.items()):
            if cached is adapter:
                self._shared_adapters.pop(k, None)
        with contextlib.suppress(Exception):
            await adapter.close()

    @staticmethod
    def _account_scope_key(bot: Bot) -> str:
        acct = getattr(bot, "exchange_account_id", None)
        if acct is not None:
            return f"acct:{acct}"
        cred = getattr(bot, "credential_id", None)
        if cred is not None:
            return f"cred:{cred}"
        return f"user:{bot.user_id}:{bot.exchange}:{bot.environment}"

    # ------------------------------------------------------------------
    # 心跳与崩溃接管
    # ------------------------------------------------------------------
    async def beat_heartbeat(self) -> None:
        """向 Redis 注册并刷新当前 worker 心跳；过期未续期即判定崩溃并由其他 worker 接管。"""
        await self._redis.set(
            f"bot:worker:heartbeat:{self.worker_id}",
            str(to_utc_ms(utc_now())),
            ex=self._heartbeat_ttl,
        )
        raw_members = await self._redis.get("bot:workers:list")
        members: list[str] = []
        if raw_members is not None:
            txt = raw_members.decode() if isinstance(raw_members, bytes) else str(raw_members)
            members = list(json.loads(txt))
        if self.worker_id not in members:
            members.append(self.worker_id)
            await self._redis.set("bot:workers:list", json.dumps(sorted(set(members))))

    async def refresh_cluster_workers(self) -> list[str]:
        """探测集群所有存活 worker，剔除心跳超时崩溃节点并重建一致性哈希环。"""
        raw_members = await self._redis.get("bot:workers:list")
        candidates: list[str] = [self.worker_id]
        if raw_members is not None:
            txt = raw_members.decode() if isinstance(raw_members, bytes) else str(raw_members)
            candidates = list(set(json.loads(txt)) | {self.worker_id})

        alive: list[str] = []
        for wid in sorted(candidates):
            hb = await self._redis.get(f"bot:worker:heartbeat:{wid}")
            if hb is not None or wid == self.worker_id:
                alive.append(wid)

        if alive != self._active_workers:
            self._active_workers = alive
            self._ring = ConsistentHashRing(alive)
            await self._redis.set("bot:workers:list", json.dumps(alive))
        return alive

    def owns_bot(self, bot_id: str) -> bool:
        return self._ring.get_node(bot_id) == self.worker_id

    def get_runtime(self, bot_id: str) -> BotInstanceRuntime | None:
        return self._runtimes.get(bot_id)

    # ------------------------------------------------------------------
    # 启动/恢复对账与“幽灵仓位”检测
    # ------------------------------------------------------------------
    async def _reconcile_single_bot_truth(
        self,
        runtime: BotInstanceRuntime,
        *,
        pause_on_conflict: bool = True,
        account_snapshot_cache: dict[str, tuple[list[Any], list[Any], list[Any], list[Any], dict[str, Any]]] | None = None,
    ) -> ReconcileReport:
        """基于交易所唯一数据源执行双层账本对账：归因成交/账单 + 外部手动冲突拦截（共享同账户单轮快照缓存降载）。"""
        bot_id = str(runtime.bot.id)
        if runtime.environment == AccountEnvironment.SHADOW or runtime.adapter is None:
            return ReconcileReport(bot_id=bot_id, order_diffs=0, missing_fills_recovered=0)

        scope_key = self._account_scope_key(runtime.bot)
        cached_snap = account_snapshot_cache.get(scope_key) if account_snapshot_cache is not None else None
        is_spot_bot = str(runtime.bot.market_type or "").strip().lower() == "spot"
        if cached_snap is not None:
            ex_orders, ex_positions, ex_trades, ex_bills, markets_map = cached_snap
        else:
            ex_orders, ex_positions, ex_trades, ex_bills = await asyncio.gather(
                fetch_all_open_orders_compat(runtime.adapter),
                runtime.adapter.fetch_positions(),
                runtime.adapter.fetch_my_trades(limit=100),
                fetch_account_bills_compat(runtime.adapter, limit=100),
            )
            markets_map = {}
            if hasattr(runtime.adapter, "load_markets"):
                with contextlib.suppress(Exception):
                    loaded = await runtime.adapter.load_markets()
                    if isinstance(loaded, dict):
                        markets_map = loaded
            if account_snapshot_cache is not None:
                account_snapshot_cache[scope_key] = (
                    ex_orders,
                    ex_positions,
                    ex_trades,
                    ex_bills,
                    markets_map,
                )

        def _ct_mult(sym: str) -> Decimal:
            if is_spot_bot or not markets_map:
                return ONE
            mkt = markets_map.get(sym)
            if mkt is not None and getattr(mkt, "contract_size", ONE) > ZERO:
                return Decimal(str(mkt.contract_size))
            return ONE

        tracked_symbols = set(runtime.bot.symbols_json or ([runtime.bot.symbol] if runtime.bot.symbol else []))
        tracked_symbols.update(s for s in runtime.ctx.symbols if s)
        tracked_symbols.update(s for s in runtime.pnl_tracker.positions if s)
        if self._session_factory is not None:
            with contextlib.suppress(Exception):
                async with self._session_factory() as pre_sess:
                    hist_syms = (
                        await pre_sess.scalars(
                            select(BotOrder.symbol).where(BotOrder.bot_id == runtime.bot.id).distinct()
                        )
                    ).all()
                    tracked_symbols.update(s for s in hist_syms if s)
        tracked_keys = {symbol_match_key(s) for s in tracked_symbols}
        bot_prefix = "".join(ch for ch in bot_id if ch.isalnum())[:10]
        bot_prefix_map = {bot_prefix: bot_id}

        order_diffs = 0
        fills_recovered = 0
        bills_applied = 0
        ghosts: list[str] = []
        conflicts_found: list[str] = []
        repaired_pos = 0
        paused_for_conflict = False

        if self._session_factory is not None:
            async with self._session_factory() as session, session.begin():
                # 1. 对账机器人归属的活跃挂单（外部手动单不混入 BotOrder，留在账户真相层）
                local_open = (
                    await session.scalars(
                        select(BotOrder).where(
                            BotOrder.bot_id == runtime.bot.id,
                            BotOrder.status.in_(["open", "submitted", "new", "live", "partially_filled"]),
                        )
                    )
                ).all()
                bot_known_order_ids = {
                    o.exchange_order_id for o in local_open if o.exchange_order_id
                }
                all_bot_orders = (
                    await session.scalars(select(BotOrder).where(BotOrder.bot_id == runtime.bot.id))
                ).all()
                all_bot_order_ids = {
                    o.exchange_order_id for o in all_bot_orders if o.exchange_order_id
                }
                ex_order_ids = {o.order_id for o in ex_orders}
                bot_open_exchange_orders: list[Any] = []

                for lo in local_open:
                    if lo.exchange_order_id and lo.exchange_order_id not in ex_order_ids:
                        order_diffs += 1
                        settled_status = "reconciled_closed"
                        if hasattr(runtime.adapter, "fetch_order"):
                            with contextlib.suppress(Exception):
                                settled = await runtime.adapter.fetch_order(
                                    lo.exchange_order_id,
                                    lo.symbol,
                                    client_order_id=lo.client_order_id,
                                )
                                st_s = str(getattr(settled, "status", "") or "").lower()
                                filled_d = getattr(settled, "filled", ZERO) or ZERO
                                avg_d = getattr(settled, "average_price", None)
                                if st_s in {"closed", "filled"} and filled_d > ZERO:
                                    settled_status = "filled"
                                elif st_s in {"canceled", "cancelled", "rejected", "expired"}:
                                    settled_status = "canceled"
                                if filled_d > ZERO:
                                    lo.filled = filled_d * _ct_mult(lo.symbol)
                                if avg_d is not None and avg_d > ZERO:
                                    lo.avg_price = avg_d
                        lo.status = settled_status

                for eo in ex_orders:
                    if symbol_match_key(eo.symbol) not in tracked_keys:
                        continue
                    attr = classify_order_source(
                        eo.client_order_id, bot_id_by_prefix=bot_prefix_map
                    )
                    if attr.source_kind == "bot" and attr.bot_id != bot_id:
                        continue
                    belongs_to_bot = (
                        attr.bot_id == bot_id
                        or eo.order_id in bot_known_order_ids
                        or eo.order_id in all_bot_order_ids
                    )
                    if not belongs_to_bot:
                        continue
                    if str(eo.status).lower() in {"open", "partially_filled"}:
                        bot_open_exchange_orders.append(eo)
                    all_bot_order_ids.add(eo.order_id)
                    found = await session.scalar(
                        select(BotOrder).where(
                            BotOrder.bot_id == runtime.bot.id,
                            BotOrder.exchange_order_id == eo.order_id,
                        )
                    )
                    if found is None:
                        order_diffs += 1
                        await runtime.pnl_tracker.persist_order(
                            session,
                            OrderUpdateEvent(
                                order_id=eo.order_id,
                                client_order_id=eo.client_order_id,
                                symbol=eo.symbol,
                                side=eo.side,
                                order_type=eo.order_type,
                                status=eo.status,
                                amount=eo.amount,
                                filled=eo.filled,
                                price=eo.price,
                                average_price=eo.average_price,
                                ts_ms=to_utc_ms(eo.updated_at),
                            ),
                        )

                # 2. 仅依据所属机器人订单的真实成交与费用归因更新 BotPnlTracker
                matching_trades: list[tuple[Any, str]] = []
                seen_tr_ids_batch: set[str] = set()
                for tr in ex_trades:
                    if symbol_match_key(tr.symbol) not in tracked_keys:
                        continue
                    raw_dict = tr.raw or {}
                    info_dict = raw_dict.get("info") if isinstance(raw_dict.get("info"), dict) else {}
                    raw_cid = str(
                        raw_dict.get("clientOrderId")
                        or raw_dict.get("clOrdId")
                        or info_dict.get("clOrdId")
                        or ""
                    )
                    attr = classify_order_source(raw_cid or None, bot_id_by_prefix=bot_prefix_map)
                    if attr.source_kind == "bot" and attr.bot_id != bot_id:
                        continue
                    if attr.bot_id != bot_id and tr.order_id not in all_bot_order_ids:
                        continue
                    if tr.trade_id and tr.trade_id in seen_tr_ids_batch:
                        continue
                    if tr.trade_id:
                        seen_tr_ids_batch.add(tr.trade_id)
                    matching_trades.append((tr, raw_cid))

                trades_by_order: dict[str, list[tuple[Any, str]]] = {}
                for tr, raw_cid in matching_trades:
                    if tr.order_id:
                        trades_by_order.setdefault(tr.order_id, []).append((tr, raw_cid))

                handled_prov_orders: set[str] = set()
                defer_prov_orders: set[str] = set()
                for ord_id, grp in trades_by_order.items():
                    provisional_fill = await session.scalar(
                        select(BotFill).where(
                            BotFill.bot_id == runtime.bot.id,
                            BotFill.exchange_trade_id == f"ordfill:{ord_id}",
                        )
                    )
                    if provisional_fill is None:
                        continue
                    prov_amt = provisional_fill.amount or ZERO
                    sum_grp_amt = sum((t.amount * _ct_mult(t.symbol) for t, _ in grp), ZERO)
                    if sum_grp_amt + Decimal("1e-8") < prov_amt:
                        defer_prov_orders.add(ord_id)
                        continue
                    handled_prov_orders.add(ord_id)
                    t0, _cid0 = grp[0]
                    t0_base = t0.amount * _ct_mult(t0.symbol)
                    old_prov_fee = provisional_fill.fee or ZERO
                    old_prov_fee_ccy = provisional_fill.fee_currency or "USDT"
                    old_prov_rpnl = provisional_fill.realized_pnl or ZERO
                    has_ex_rpnl = any(
                        Decimal(str((t.raw or {}).get("realizedPnl") or "0")) != ZERO for t, _ in grp
                    )
                    t0_rpnl = (
                        Decimal(str((t0.raw or {}).get("realizedPnl") or "0"))
                        if has_ex_rpnl
                        else (
                            (old_prov_rpnl * t0_base / sum_grp_amt)
                            if sum_grp_amt > ZERO
                            else old_prov_rpnl
                        )
                    )
                    provisional_fill.exchange_trade_id = t0.trade_id
                    provisional_fill.amount = t0_base
                    provisional_fill.price = t0.price
                    if t0.fee > ZERO:
                        provisional_fill.fee = t0.fee
                    if t0.fee_currency:
                        provisional_fill.fee_currency = t0.fee_currency
                    provisional_fill.realized_pnl = t0_rpnl
                    provisional_fill.executed_at = t0.timestamp
                    runtime.pnl_tracker._seen_trade_ids.add(t0.trade_id)

                    total_real_fee_usdt = sum(
                        (
                            normalize_fee_to_usdt(
                                t.fee, t.fee_currency, runtime.pnl_tracker.asset_prices_usdt
                            )
                            for t, _ in grp
                        ),
                        ZERO,
                    )
                    old_fee_usdt = normalize_fee_to_usdt(
                        old_prov_fee,
                        old_prov_fee_ccy,
                        runtime.pnl_tracker.asset_prices_usdt,
                    )
                    if total_real_fee_usdt > old_fee_usdt:
                        runtime.pnl_tracker.total_fees += total_real_fee_usdt - old_fee_usdt

                    for sub_t, _sub_cid in grp[1:]:
                        existing_sub = await session.scalar(
                            select(BotFill).where(
                                BotFill.bot_id == runtime.bot.id,
                                BotFill.exchange_trade_id == sub_t.trade_id,
                            )
                        )
                        if existing_sub is None:
                            sub_base = sub_t.amount * _ct_mult(sub_t.symbol)
                            sub_rpnl = (
                                Decimal(str((sub_t.raw or {}).get("realizedPnl") or "0"))
                                if has_ex_rpnl
                                else (
                                    (old_prov_rpnl * sub_base / sum_grp_amt)
                                    if sum_grp_amt > ZERO
                                    else ZERO
                                )
                            )
                            session.add(
                                BotFill(
                                    tenant_id=runtime.bot.tenant_id,
                                    user_id=runtime.bot.user_id,
                                    order_id=provisional_fill.order_id,
                                    bot_id=runtime.bot.id,
                                    exchange_trade_id=sub_t.trade_id,
                                    exchange=runtime.bot.exchange,
                                    symbol=sub_t.symbol,
                                    side=sub_t.side.value,
                                    price=sub_t.price,
                                    amount=sub_base,
                                    fee=sub_t.fee,
                                    fee_currency=sub_t.fee_currency,
                                    realized_pnl=sub_rpnl,
                                    funding_fee=ZERO,
                                    executed_at=sub_t.timestamp,
                                )
                            )
                        runtime.pnl_tracker._seen_trade_ids.add(sub_t.trade_id)

                    excess_qty = sum_grp_amt - prov_amt
                    if excess_qty > Decimal("1e-8") and sum_grp_amt > ZERO:
                        avg_px = (
                            sum(((t.amount * _ct_mult(t.symbol)) * t.price for t, _ in grp), ZERO)
                            / sum_grp_amt
                        )
                        runtime.pnl_tracker.apply_fill(
                            FillEvent(
                                trade_id="",
                                order_id="",
                                client_order_id=None,
                                symbol=t0.symbol,
                                side=t0.side,
                                price=avg_px,
                                amount=excess_qty,
                                fee=ZERO,
                                fee_currency=t0.fee_currency,
                                realized_pnl=ZERO,
                                ts_ms=to_utc_ms(t0.timestamp),
                            )
                        )
                    await session.flush()

                for tr, raw_cid in matching_trades:
                    if tr.order_id and (
                        tr.order_id in handled_prov_orders or tr.order_id in defer_prov_orders
                    ):
                        continue
                    existing_fill = await session.scalar(
                        select(BotFill).where(
                            BotFill.bot_id == runtime.bot.id,
                            BotFill.exchange_trade_id == tr.trade_id,
                        )
                    )
                    if existing_fill is not None:
                        runtime.pnl_tracker._seen_trade_ids.add(tr.trade_id)
                        continue
                    fills_recovered += 1
                    fill_ev = FillEvent(
                        trade_id=tr.trade_id,
                        order_id=tr.order_id,
                        client_order_id=raw_cid or None,
                        symbol=tr.symbol,
                        side=tr.side,
                        price=tr.price,
                        amount=tr.amount * _ct_mult(tr.symbol),
                        fee=tr.fee,
                        fee_currency=tr.fee_currency,
                        realized_pnl=Decimal(str((tr.raw or {}).get("realizedPnl") or "0")),
                        ts_ms=to_utc_ms(tr.timestamp),
                    )
                    realized = runtime.pnl_tracker.apply_fill(fill_ev)
                    final_fill = FillEvent(
                        trade_id=fill_ev.trade_id,
                        order_id=fill_ev.order_id,
                        client_order_id=fill_ev.client_order_id,
                        symbol=fill_ev.symbol,
                        side=fill_ev.side,
                        price=fill_ev.price,
                        amount=fill_ev.amount,
                        fee=fill_ev.fee,
                        fee_currency=fill_ev.fee_currency,
                        realized_pnl=realized,
                        ts_ms=fill_ev.ts_ms,
                    )
                    await runtime.pnl_tracker.persist_fill(session, final_fill)
                    await session.flush()

                # 3. 同步非交易类真实流水（资金费、清算、ADL、交割、返佣）
                for bill in ex_bills:
                    if bill.symbol and symbol_match_key(bill.symbol) not in tracked_keys:
                        continue
                    if runtime.pnl_tracker.apply_ledger_bill(
                        bill_id=bill.bill_id,
                        bill_type=bill.bill_type,
                        amount=bill.amount,
                        currency=bill.currency,
                    ):
                        bills_applied += 1

                is_spot_bot = str(runtime.bot.market_type or "").strip().lower() == "spot"

                # 4. 检测外部手动操作持仓冲突（例如在交易所 App 手动平仓或反向开仓；仅适用于合约/衍生品仓位，Spot 持仓不走 fetch_positions 对账）
                if not is_spot_bot:
                    # 同一账户（净持仓模式）下可能同时运行多个同币种机器人：先扣除兄弟机器人持仓再判断外部冲突
                    sibling_pos_by_key: dict[str, Decimal] = {}
                    my_acct_scope = self._account_scope_key(runtime.bot)
                    loaded_sib_ids: set[str] = {bot_id}
                    for sib_id, sib_rt in self._runtimes.items():
                        if sib_id == bot_id:
                            continue
                        if sib_rt.bot.status not in {BotStatus.RUNNING.value, BotStatus.PAPER.value}:
                            continue
                        if self._account_scope_key(sib_rt.bot) != my_acct_scope:
                            continue
                        loaded_sib_ids.add(sib_id)
                        for s_sym, s_bk in sib_rt.pnl_tracker.positions.items():
                            if s_bk.signed_qty != ZERO:
                                sk = symbol_match_key(s_sym)
                                sibling_pos_by_key[sk] = sibling_pos_by_key.get(sk, ZERO) + s_bk.signed_qty

                    # 启动期按顺序加载时，尚未加载进 _runtimes 的同账户活跃兄弟机器人在 DB 中的净持仓也必须计入，防止先启动的多币种机器人误吞其仓位
                    db_sibs = (
                        await session.scalars(
                            select(Bot).where(
                                Bot.user_id == runtime.bot.user_id,
                                Bot.exchange == runtime.bot.exchange,
                                Bot.environment == runtime.bot.environment,
                                Bot.status.in_([BotStatus.RUNNING.value, BotStatus.PAPER.value]),
                                Bot.id != runtime.bot.id,
                            )
                        )
                    ).all()
                    unloaded_sibs = [
                        sb
                        for sb in db_sibs
                        if str(sb.id) not in loaded_sib_ids
                        and self._account_scope_key(sb) == my_acct_scope
                    ]
                    if unloaded_sibs:
                        unloaded_map = {sb.id: sb for sb in unloaded_sibs}
                        sib_fills = (
                            await session.scalars(
                                select(BotFill)
                                .where(BotFill.bot_id.in_(list(unloaded_map.keys())))
                                .order_by(BotFill.executed_at.asc(), BotFill.created_at.asc())
                            )
                        ).all()
                        sib_net_by_key: dict[tuple[uuid.UUID, str], Decimal] = {}
                        for sf_row in sib_fills:
                            sb = unloaded_map[sf_row.bot_id]
                            sb_cutoff = int(
                                (sb.strategy_state_json or {}).get("_reconciled_fills_before_ms") or 0
                            )
                            if sb_cutoff > 0 and to_utc_ms(sf_row.executed_at) <= sb_cutoff:
                                continue
                            sk = symbol_match_key(sf_row.symbol)
                            delta = sf_row.amount if str(sf_row.side).lower() == "buy" else -sf_row.amount
                            sib_net_by_key[(sf_row.bot_id, sk)] = (
                                sib_net_by_key.get((sf_row.bot_id, sk), ZERO) + delta
                            )
                        for (_sbid, sk), net_q in sib_net_by_key.items():
                            if net_q != ZERO:
                                sibling_pos_by_key[sk] = sibling_pos_by_key.get(sk, ZERO) + net_q

                    ex_pos_dicts: list[dict[str, Any]] = []
                    for pos in ex_positions:
                        pk = symbol_match_key(pos.symbol)
                        if pk not in tracked_keys:
                            continue
                        base_contracts = pos.contracts * _ct_mult(pos.symbol)
                        signed_ex = base_contracts if pos.side.lower() in {"long", "buy"} else -base_contracts
                        sib_qty = sibling_pos_by_key.get(pk, ZERO)
                        effective_for_bot = signed_ex - sib_qty
                        ex_pos_dicts.append(
                            {
                                "symbol": pos.symbol,
                                "signed_qty": effective_for_bot,
                            }
                        )
                    # 若兄弟机器人恰好净持仓抵消（交易所净值为0）也必须正确扣除兄弟持仓得出机器人理论真实敞口
                    seen_ex_keys = {symbol_match_key(d["symbol"]) for d in ex_pos_dicts}
                    for raw_sym in runtime.pnl_tracker.positions:
                        rk = symbol_match_key(raw_sym)
                        if rk in tracked_keys and rk not in seen_ex_keys and sibling_pos_by_key.get(rk, ZERO) != ZERO:
                            ex_pos_dicts.append(
                                {
                                    "symbol": raw_sym,
                                    "signed_qty": -sibling_pos_by_key[rk],
                                }
                            )

                    bot_pos_map = {
                        sym: bk.signed_qty
                        for sym, bk in runtime.pnl_tracker.positions.items()
                        if symbol_match_key(sym) in tracked_keys
                    }
                    conflicts = detect_bot_external_conflicts(
                        bot_id=bot_id,
                        bot_positions=bot_pos_map,
                        exchange_positions=ex_pos_dicts,
                    )
                    for cf in conflicts:
                        conflicts_found.append(cf.symbol)
                        ghosts.append(cf.symbol)
                        repaired_pos += 1
                        book = runtime.pnl_tracker.positions.get(cf.symbol)
                        if book is not None:
                            book.signed_qty = cf.clamped_signed_qty
                            if cf.clamped_signed_qty == ZERO:
                                book.avg_entry_price = ZERO
                        session.add(
                            RiskEvent(
                                tenant_id=runtime.bot.tenant_id,
                                user_id=runtime.bot.user_id,
                                bot_id=runtime.bot.id,
                                symbol=cf.symbol,
                                action="pause",
                                rule_code="reconciliation_mismatch",
                                decision="paused",
                                severity="critical",
                                reason=cf.reason,
                                context_json={
                                    "conflict_kind": cf.conflict_kind,
                                    "expected_qty": str(cf.expected_signed_qty),
                                    "exchange_qty": str(cf.exchange_signed_qty),
                                },
                                occurred_at=utc_now(),
                            )
                        )
                        session.add(
                            NotificationRecord(
                                tenant_id=runtime.bot.tenant_id,
                                user_id=runtime.bot.user_id,
                                channel="web_push",
                                event_type="reconciliation_mismatch",
                                title=f"外部手动操作导致持仓冲突 · {cf.symbol}",
                                body=f"{cf.reason}。系统已依据交易所真实仓位重算机器人状态并采取保护性措施。",
                                dedup_key=f"reconcile_mismatch:{runtime.bot.id}:{cf.symbol}",
                                sent_at=utc_now(),
                            )
                        )

                    if conflicts and pause_on_conflict:
                        db_bot = await session.scalar(select(Bot).where(Bot.id == runtime.bot.id))
                        target_bot = db_bot or runtime.bot
                        if all(cf.clamped_signed_qty == ZERO for cf in conflicts):
                            next_state = dict(target_bot.strategy_state_json or {})
                            next_state["_reconciled_fills_before_ms"] = to_utc_ms(utc_now())
                            target_bot.strategy_state_json = next_state
                        if BotStateMachine.can_transition(target_bot.status, BotStatus.PAUSED):
                            await BotStateMachine.transition(
                                target_bot,
                                BotStatus.PAUSED,
                                reason="reconciliation_mismatch: 检测到外部手动平仓或持仓冲突，已保护性暂停",
                                session=session,
                            )
                            runtime.bot.status = target_bot.status
                            paused_for_conflict = True

                # 5. 崩溃孤儿仓位精准恢复：严格要求本机器人历史上曾对该标的发过单 (pk in own_order_keys)，
                # 绝不把用户在交易所 App 手动下的仓位当作“幽灵仓位”接管！
                if not is_spot_bot and not paused_for_conflict:
                    ex_pos_map: dict[str, Decimal] = {}
                    ex_entry_map: dict[str, Decimal] = {}
                    for pos in ex_positions:
                        if symbol_match_key(pos.symbol) not in tracked_keys:
                            continue
                        base_contracts = pos.contracts * _ct_mult(pos.symbol)
                        signed = (
                            base_contracts if pos.side.lower() in {"long", "buy"} else -base_contracts
                        )
                        ex_pos_map[pos.symbol] = ex_pos_map.get(pos.symbol, ZERO) + signed
                        ex_entry_map[pos.symbol] = pos.entry_price
                    own_order_keys = {symbol_match_key(o.symbol) for o in all_bot_orders}
                    shared_primary_sib_keys = {
                        symbol_match_key(sb.symbol or "")
                        for sb in db_sibs
                        if sb.symbol
                    }
                    for sym, ex_qty in ex_pos_map.items():
                        pk = symbol_match_key(sym)
                        if pk not in own_order_keys:
                            continue
                        if pk in shared_primary_sib_keys and pk not in own_order_keys:
                            continue
                        sib_claimed = sibling_pos_by_key.get(pk, ZERO)
                        if sib_claimed != ZERO:
                            continue
                        local_book = runtime.pnl_tracker.positions.get(sym)
                        local_qty = local_book.signed_qty if local_book else ZERO
                        if local_qty == ZERO and ex_qty != ZERO:
                            ghosts.append(sym)
                            repaired_pos += 1
                            book = runtime.pnl_tracker.positions.setdefault(sym, _make_book(sym))
                            book.signed_qty = ex_qty
                            book.avg_entry_price = ex_entry_map.get(sym, book.avg_entry_price)
                            if sym not in runtime.ctx.symbols:
                                runtime.ctx.symbols.append(sym)

                await runtime.pnl_tracker.persist_snapshot_and_bot_stats(session)

                if conflicts_found or ghosts or order_diffs > 0 or fills_recovered > 0 or bills_applied > 0:
                    msg = (
                        f"对账同步: order_diffs={order_diffs}, fills_recovered={fills_recovered}, "
                        f"bills_applied={bills_applied}, ghost_positions={ghosts}, conflicts={conflicts_found}"
                    )
                    ev_type = (
                        "reconciliation_mismatch"
                        if conflicts_found
                        else ("ghost_position_detected" if ghosts else "reconcile_diff")
                    )
                    session.add(
                        BotEvent(
                            tenant_id=runtime.bot.tenant_id,
                            user_id=runtime.bot.user_id,
                            bot_id=runtime.bot.id,
                            event_type=ev_type,
                            reason=msg,
                            payload_json={
                                "order_diffs": order_diffs,
                                "fills_recovered": fills_recovered,
                                "bills_applied": bills_applied,
                                "ghost_positions": ghosts,
                                "conflicts": conflicts_found,
                            },
                            occurred_at=utc_now(),
                        )
                    )
                    session.add(
                        BotLog(
                            tenant_id=runtime.bot.tenant_id,
                            user_id=runtime.bot.user_id,
                            bot_id=runtime.bot.id,
                            level="ERROR" if conflicts_found else ("WARNING" if ghosts else "INFO"),
                            logger_name="bot_reconciler",
                            message=msg,
                            context_json={"conflicts": conflicts_found, "ghost_positions": ghosts},
                            logged_at=utc_now(),
                        )
                    )
                    if runtime._normalizer is not None:
                        await runtime._normalizer.emit(
                            event_type=ev_type,
                            exchange=runtime.bot.exchange,
                            env=runtime.environment,
                            channel=channel_for_user(str(runtime.bot.user_id)),
                            payload={
                                "bot_id": bot_id,
                                "ghost_positions": ghosts,
                                "conflicts": conflicts_found,
                                "order_diffs": order_diffs,
                                "fills_recovered": fills_recovered,
                                "bills_applied": bills_applied,
                                "paused_for_conflict": paused_for_conflict,
                            },
                            user_id=str(runtime.bot.user_id),
                            bot_id=bot_id,
                        )
                runtime._sync_ctx_positions()
                runtime.ctx.set_open_orders_snapshot(bot_open_exchange_orders)

        if bot_open_exchange_orders and not paused_for_conflict:
            await self._chase_stale_bot_orders(runtime, bot_open_exchange_orders)

        return ReconcileReport(
            bot_id=bot_id,
            order_diffs=order_diffs,
            missing_fills_recovered=fills_recovered,
            bills_applied=bills_applied,
            ghost_positions_detected=tuple(ghosts),
            conflicts_detected=tuple(conflicts_found),
            repaired_positions=repaired_pos,
            paused_for_conflict=paused_for_conflict,
        )

    async def _chase_stale_bot_orders(
        self,
        runtime: BotInstanceRuntime,
        open_orders: list[Any],
    ) -> int:
        """超时委托自动撤单追价：避免限价单长期悬空卡在委托簿中错失行情或无法平仓。"""
        if runtime.adapter is None or runtime.environment == AccountEnvironment.SHADOW:
            return 0
        strat_code = str(runtime.bot.strategy_code or "").strip().lower()
        if strat_code in {"grid_trading", "market_making", "dca_accumulator"}:
            return 0

        now_ms = to_utc_ms(utc_now())
        chased = 0
        for eo in open_orders:
            created_ms = to_utc_ms(eo.created_at)
            age_ms = max(0, now_ms - created_ms)
            ttl_ms = 15_000 if eo.reduce_only else 45_000
            if age_ms < ttl_ms:
                continue
            rem_contracts = eo.remaining if eo.remaining > ZERO else (eo.amount - eo.filled)
            if rem_contracts <= ZERO:
                continue
            mult = ONE
            if (
                str(runtime.bot.market_type or "").lower() != "spot"
                and hasattr(runtime.adapter, "_client")
                and hasattr(runtime.adapter, "load_markets")
            ):
                with contextlib.suppress(Exception):
                    mkts = await runtime.adapter.load_markets()
                    mkt = mkts.get(eo.symbol) if isinstance(mkts, dict) else None
                    if mkt is not None and mkt.contract_size > ZERO:
                        mult = mkt.contract_size
            rem_base_qty = rem_contracts * mult
            if rem_base_qty <= ZERO:
                continue

            try:
                await runtime.adapter.cancel_order(
                    eo.order_id,
                    eo.symbol,
                    client_order_id=eo.client_order_id,
                )
            except Exception as exc:  # noqa: BLE001
                err_l = str(exc).lower()
                if "not found" not in err_l and "51400" not in err_l and "does not exist" not in err_l:
                    continue

            if self._session_factory is not None:
                with contextlib.suppress(Exception):
                    async with self._session_factory() as sess, sess.begin():
                        row = await sess.scalar(
                            select(BotOrder).where(
                                BotOrder.bot_id == runtime.bot.id,
                                BotOrder.exchange_order_id == eo.order_id,
                            )
                        )
                        if row is not None:
                            row.status = "canceled"

            sp = runtime.bot.strategy_params or {}
            max_entry_chases = 3
            if sp.get("max_entry_chases") is not None:
                with contextlib.suppress(Exception):
                    max_entry_chases = max(1, int(sp.get("max_entry_chases")))
            chase_n = runtime._order_chase_counts.get(eo.symbol, 0) + 1
            # 开仓限价/Post-Only 超过最大追价次数自动撤单释放保证金等下次机会
            if not eo.reduce_only and chase_n > max_entry_chases:
                runtime._order_chase_counts.pop(eo.symbol, None)
                await runtime._write_log(
                    "INFO",
                    f"[{eo.symbol}] 入场委托追价 {max_entry_chases} 次仍未成交，已自动撤单释放保证金，等待下一轮优质信号",
                )
                chased += 1
                continue

            runtime._order_chase_counts[eo.symbol] = chase_n
            ref_px = eo.price or ZERO
            ob_fetcher = getattr(runtime.adapter, "fetch_order_book", None) or getattr(
                runtime.adapter, "fetch_orderbook", None
            )
            if callable(ob_fetcher):
                with contextlib.suppress(Exception):
                    ob = await ob_fetcher(eo.symbol, limit=5)
                    if ob.bids and ob.asks:
                        b0_px = ob.bids[0].price if hasattr(ob.bids[0], "price") else ob.bids[0][0]
                        a0_px = ob.asks[0].price if hasattr(ob.asks[0], "price") else ob.asks[0][0]
                        runtime.ctx.ingest_orderbook(
                            OrderBookEvent(
                                exchange=runtime.bot.exchange,
                                symbol=eo.symbol,
                                bids=tuple(
                                    (
                                        b.price if hasattr(b, "price") else b[0],
                                        b.amount if hasattr(b, "amount") else b[1],
                                    )
                                    for b in ob.bids[:10]
                                ),
                                asks=tuple(
                                    (
                                        a.price if hasattr(a, "price") else a[0],
                                        a.amount if hasattr(a, "amount") else a[1],
                                    )
                                    for a in ob.asks[:10]
                                ),
                                ts_ms=now_ms,
                            )
                        )
                        ref_px = (b0_px + a0_px) / Decimal("2")
            if ref_px <= ZERO:
                continue

            raw_drift_pct = sp.get("max_entry_chase_drift_pct")
            if not eo.reduce_only and raw_drift_pct is not None and eo.price is not None and eo.price > ZERO:
                drift_ratio = ZERO
                with contextlib.suppress(Exception):
                    drift_ratio = max(ZERO, to_decimal(raw_drift_pct)) / HUNDRED
                if drift_ratio > ZERO:
                    adverse_buy = eo.side == OrderSide.BUY and ref_px > eo.price * (ONE + drift_ratio)
                    adverse_sell = eo.side == OrderSide.SELL and ref_px < eo.price * (ONE - drift_ratio)
                    if adverse_buy or adverse_sell:
                        runtime._order_chase_counts.pop(eo.symbol, None)
                        await runtime._write_log(
                            "INFO",
                            f"[{eo.symbol}] 盘口已偏离信号挂单价 {eo.price} -> {ref_px} (超追价上限 {raw_drift_pct}%)，防追高杀跌已撤单放弃本次入场",
                        )
                        chased += 1
                        continue

            mkt_type = MarketType(str(runtime.bot.market_type or "linear_perp").lower())
            raw_sl_pct = sp.get("stop_loss_pct") if sp.get("stop_loss_pct") is not None else sp.get("probe_stop_loss_pct")
            sl_pct = Decimal("2.5")
            if raw_sl_pct is not None:
                with contextlib.suppress(Exception):
                    sl_pct = max(Decimal("0.3"), min(Decimal("30"), to_decimal(raw_sl_pct)))
            chase_sl = None
            if not eo.reduce_only and mkt_type != MarketType.SPOT:
                chase_sl = (
                    ref_px * (ONE - sl_pct / HUNDRED)
                    if eo.side == OrderSide.BUY
                    else ref_px * (ONE + sl_pct / HUNDRED)
                )
            chase_lev = runtime.ctx.leverage
            raw_c_lev = sp.get("probe_leverage") or sp.get("leverage")
            if raw_c_lev is not None and chase_lev <= ONE:
                with contextlib.suppress(Exception):
                    chase_lev = max(ONE, to_decimal(raw_c_lev))
            next_intent = OrderIntent(
                intent_id=uuid.uuid4().hex,
                tenant_id=str(runtime.bot.tenant_id),
                user_id=str(runtime.bot.user_id),
                bot_id=str(runtime.bot.id),
                credential_id=str(runtime.bot.exchange_account_id or ""),
                exchange=ExchangeId(str(runtime.bot.exchange).lower()),
                environment=runtime.environment,
                market_type=mkt_type,
                symbol=eo.symbol,
                side=eo.side,
                order_type=OrderType.LIMIT,
                quantity=rem_base_qty,
                price=ref_px,
                reference_price=ref_px,
                stop_loss_price=chase_sl,
                reduce_only=bool(eo.reduce_only),
                leverage=chase_lev,
                strategy_code=strat_code,
                metadata={"chase_attempt": chase_n, "urgent": bool(eo.reduce_only)},
            )
            with contextlib.suppress(Exception):
                await runtime.handle_submitted_intent(next_intent)
                await runtime._write_log(
                    "INFO",
                    f"[{eo.symbol}] 委托单超时 {age_ms // 1000}s 未成交，已智能撤单并第 {chase_n} 次追价重挂",
                )
                chased += 1
        return chased

    async def reconcile_bot_on_start(
        self,
        runtime: BotInstanceRuntime,
    ) -> ReconcileReport:
        """启动/接管恢复时执行 SSOT 对账（实盘冲突即暂停；模拟盘自动重算续跑不断训）。"""
        return await self._reconcile_single_bot_truth(
            runtime,
            pause_on_conflict=(runtime.environment == AccountEnvironment.LIVE),
        )

    async def reconcile_all_active_bots(self) -> list[ReconcileReport]:
        """运行期周期性全量对账全部托管中的实盘与官方模拟盘机器人（同账户共用单轮快照缓存）。"""
        reports: list[ReconcileReport] = []
        snap_cache: dict[str, tuple[list[Any], list[Any], list[Any], list[Any], dict[str, Any]]] = {}
        for runtime in list(self._runtimes.values()):
            if runtime.environment == AccountEnvironment.SHADOW or runtime.adapter is None:
                continue
            if runtime.bot.status not in {BotStatus.RUNNING.value, BotStatus.PAPER.value}:
                continue
            rep = await self._reconcile_single_bot_truth(
                runtime,
                pause_on_conflict=(runtime.environment == AccountEnvironment.LIVE),
                account_snapshot_cache=snap_cache,
            )
            reports.append(rep)
            if rep.paused_for_conflict:
                bid = str(runtime.bot.id)
                self._runtimes.pop(bid, None)
                lock = self._locks.pop(bid, None)
                if lock is not None:
                    with contextlib.suppress(Exception):
                        await lock.release()
        return reports

    # ------------------------------------------------------------------
    # 启动/停止/同步托管机器人
    # ------------------------------------------------------------------
    async def start_bot(
        self,
        bot: Bot,
        *,
        policy: RiskPolicy,
        reason: str = "worker_start",
    ) -> BotInstanceRuntime | None:
        """校验分片归属、获取分布式锁、恢复策略状态并完成对账后启动机器人。"""
        bot_id = str(bot.id)
        if not self.owns_bot(bot_id):
            return None
        if bot_id in self._runtimes:
            return self._runtimes[bot_id]

        lock = RedisDistributedLock(
            self._redis, f"lock:bot_runner:{bot_id}", self.worker_id, ttl_seconds=self._lock_ttl
        )
        if not await lock.acquire():
            return None

        adapter: ExchangeAdapter | None = None
        try:
            env = AccountEnvironment(bot.environment)
            strategy = self._registry.instantiate(bot.strategy_code, bot.strategy_params)
            if bot.strategy_state_json:
                strategy.load_state(bot.strategy_state_json)

            adapter = self._adapter_override
            shadow_broker: ShadowPaperBroker | None = None
            if env == AccountEnvironment.SHADOW:
                shadow_broker = ShadowPaperBroker(
                    initial_capital_usdt=bot.allocated_equity_usdt or Decimal("10000")
                )
            elif (
                adapter is None
                and self._decryptor is not None
                and self._session_factory is not None
            ):
                async with self._session_factory() as session, session.begin():
                    acc = None
                    if bot.exchange_account_id:
                        acc = await session.scalar(
                            select(ExchangeAccount).where(
                                ExchangeAccount.id == bot.exchange_account_id
                            )
                        )
                    if acc is None and bot.credential_id:
                        cred_row = await session.scalar(
                            select(ExchangeCredential).where(
                                ExchangeCredential.id == bot.credential_id
                            )
                        )
                        if cred_row is not None and cred_row.key_fingerprint.startswith("acct:"):
                            with contextlib.suppress(Exception):
                                aid = uuid.UUID(cred_row.key_fingerprint.split("acct:", 1)[1])
                                acc = await session.scalar(
                                    select(ExchangeAccount).where(ExchangeAccount.id == aid)
                                )
                    if acc is None:
                        acc = await session.scalar(
                            select(ExchangeAccount).where(
                                ExchangeAccount.user_id == bot.user_id,
                                ExchangeAccount.exchange == bot.exchange,
                                ExchangeAccount.env == bot.environment,
                                ExchangeAccount.status == "active",
                            )
                        )
                    if acc is not None:
                        if bot.exchange_account_id != acc.id:
                            db_bot = await session.scalar(select(Bot).where(Bot.id == bot.id))
                            if db_bot is not None:
                                db_bot.exchange_account_id = acc.id
                            bot.exchange_account_id = acc.id
                        acct_pool_key = f"acct:{acc.id}"
                        adapter = self._shared_adapters.get(acct_pool_key)
                        if adapter is None:
                            adapter = await ExchangeAdapterFactory.from_encrypted_account(
                                acc, decryptor=self._decryptor, bot_id=bot_id
                            )
                            self._shared_adapters[acct_pool_key] = adapter

            gateway = BotExecutionGateway(
                shield=self._shield,
                policy=policy,
                environment=env,
                adapter=adapter,
                shadow_broker=shadow_broker,
                bot_id=bot_id,
            )
            pnl_tracker = BotPnlTracker(
                bot_id=bot_id,
                tenant_id=str(bot.tenant_id),
                user_id=str(bot.user_id),
                exchange=bot.exchange,
                env=env.value,
                allocated_capital=bot.allocated_equity_usdt,
                exchange_account_id=(
                    str(bot.exchange_account_id) if bot.exchange_account_id else None
                ),
            )
            pnl_tracker.realized_pnl = bot.realized_pnl_usdt
            pnl_tracker.total_fees = bot.total_fees_usdt
            pnl_tracker.total_funding = bot.total_funding_usdt
            pnl_tracker.peak_equity = max(bot.peak_equity_usdt, bot.allocated_equity_usdt)

            if self._session_factory is not None:
                with contextlib.suppress(Exception):
                    async with self._session_factory() as session:
                        hist_fills = (
                            await session.scalars(
                                select(BotFill)
                                .where(BotFill.bot_id == bot.id)
                                .order_by(BotFill.executed_at.asc(), BotFill.created_at.asc())
                            )
                        ).all()
                        if hist_fills:
                            saved_r = pnl_tracker.realized_pnl
                            saved_f = pnl_tracker.total_fees
                            saved_fn = pnl_tracker.total_funding
                            saved_pk = pnl_tracker.peak_equity
                            cutoff_ms = int(
                                (bot.strategy_state_json or {}).get("_reconciled_fills_before_ms") or 0
                            )
                            real_sigs = {
                                (
                                    hf.symbol,
                                    hf.side,
                                    str(hf.price),
                                    str(hf.amount),
                                    to_utc_ms(hf.executed_at),
                                )
                                for hf in hist_fills
                                if hf.exchange_trade_id
                                and not str(hf.exchange_trade_id).startswith("ordfill:")
                                and (cutoff_ms <= 0 or to_utc_ms(hf.executed_at) > cutoff_ms)
                            }
                            seen_empty_sigs: set[tuple[str, str, str, str, int]] = set()
                            for hf in hist_fills:
                                hf_ts_ms = to_utc_ms(hf.executed_at)
                                if cutoff_ms > 0 and hf_ts_ms <= cutoff_ms:
                                    continue
                                sig = (
                                    hf.symbol,
                                    hf.side,
                                    str(hf.price),
                                    str(hf.amount),
                                    hf_ts_ms,
                                )
                                tid = str(hf.exchange_trade_id or "")
                                if tid.startswith("ordfill:"):
                                    if sig in real_sigs or tid in pnl_tracker._seen_trade_ids:
                                        pnl_tracker._seen_trade_ids.add(tid)
                                        continue
                                elif tid:
                                    if tid in pnl_tracker._seen_trade_ids:
                                        continue
                                else:
                                    if sig in seen_empty_sigs:
                                        continue
                                    seen_empty_sigs.add(sig)
                                pnl_tracker.apply_fill(
                                    FillEvent(
                                        trade_id=tid or str(hf.id),
                                        order_id=str(hf.order_id or tid),
                                        client_order_id=None,
                                        symbol=hf.symbol,
                                        side=OrderSide(hf.side),
                                        price=hf.price,
                                        amount=hf.amount,
                                        fee=hf.fee,
                                        fee_currency=hf.fee_currency,
                                        realized_pnl=hf.realized_pnl,
                                        ts_ms=hf_ts_ms,
                                    )
                                )
                            pnl_tracker.realized_pnl = saved_r
                            pnl_tracker.total_fees = saved_f
                            pnl_tracker.total_funding = saved_fn
                            pnl_tracker.peak_equity = saved_pk

            symbols = bot.symbols_json or ([bot.symbol] if bot.symbol else ["BTC/USDT:USDT"])
            runtime_holder: list[BotInstanceRuntime] = []

            async def _submit(intent: OrderIntent) -> GatewayDispatchOutcome:
                return await runtime_holder[0].handle_submitted_intent(intent)

            raw_lev = (bot.strategy_params or {}).get("leverage") if isinstance(bot.strategy_params, dict) else None
            bot_lev = ONE
            if MarketType(bot.market_type) != MarketType.SPOT and raw_lev is not None:
                with contextlib.suppress(Exception):
                    parsed_lev = Decimal(str(raw_lev))
                    if ONE <= parsed_lev <= policy.max_leverage:
                        bot_lev = parsed_lev

            ctx = CoreStrategyContext(
                tenant_id=str(bot.tenant_id),
                user_id=str(bot.user_id),
                bot_id=bot_id,
                credential_id=str(bot.credential_id),
                exchange=ExchangeId(bot.exchange),
                environment=env,
                market_type=MarketType(bot.market_type),
                symbols=symbols,
                strategy_key=bot.strategy_code,
                allocated_capital=bot.allocated_equity_usdt,
                leverage=bot_lev,
                submit_order_fn=_submit,
                cancel_all_fn=gateway.cancel_all,
            )
            ctx.set_auxiliary_data("max_policy_leverage", int(policy.max_leverage))
            strategy.bind_context(ctx)
            await strategy.on_init()

            runtime = BotInstanceRuntime(
                bot=bot,
                strategy=strategy,
                ctx=ctx,
                gateway=gateway,
                pnl_tracker=pnl_tracker,
                policy=policy,
                environment=env,
                adapter=adapter,
                shadow_broker=shadow_broker,
                day_start_equity=bot.allocated_equity_usdt,
                peak_equity=pnl_tracker.peak_equity,
                _session_factory=self._session_factory,
                _normalizer=self._normalizer,
            )
            runtime_holder.append(runtime)
            runtime._sync_ctx_positions()

            rep = await self.reconcile_bot_on_start(runtime)
            if rep.paused_for_conflict:
                await self._release_adapter_if_unused(adapter)
                await lock.release()
                return None

            target_status = _resolve_active_status(bot, env)
            if self._session_factory is not None:
                async with self._session_factory() as session, session.begin():
                    db_bot = await session.scalar(select(Bot).where(Bot.id == bot.id))
                    target_obj = db_bot or bot
                    if BotStateMachine.can_transition(target_obj.status, target_status):
                        await BotStateMachine.transition(
                            target_obj, target_status, reason=reason, session=session
                        )
                        bot.status = target_obj.status
            elif BotStateMachine.can_transition(bot.status, target_status):
                await BotStateMachine.transition(bot, target_status, reason=reason)

            await strategy.on_start()
            self._runtimes[bot_id] = runtime
            self._locks[bot_id] = lock
            return runtime
        except Exception:
            await self._release_adapter_if_unused(adapter)
            await lock.release()
            raise

    async def stop_bot(self, bot_id: str, *, reason: str = "worker_stop") -> bool:
        runtime = self._runtimes.pop(bot_id, None)
        lock = self._locks.pop(bot_id, None)
        if runtime is None:
            if lock is not None:
                await lock.release()
            return False
        try:
            await runtime.strategy.on_stop()
            await runtime.persist_strategy_state()
            if self._session_factory is not None:
                async with self._session_factory() as session, session.begin():
                    db_bot = await session.scalar(select(Bot).where(Bot.id == runtime.bot.id))
                    if db_bot is not None and BotStateMachine.can_transition(
                        db_bot.status, BotStatus.STOPPED
                    ):
                        await BotStateMachine.transition(
                            db_bot, BotStatus.STOPPED, reason=reason, session=session
                        )
                        runtime.bot.status = db_bot.status
            elif BotStateMachine.can_transition(runtime.bot.status, BotStatus.STOPPED):
                await BotStateMachine.transition(runtime.bot, BotStatus.STOPPED, reason=reason)
            await self._release_adapter_if_unused(runtime.adapter)
        finally:
            if lock is not None:
                await lock.release()
        return True

    async def handle_control_command(
        self,
        cmd: BotControlCommand,
        *,
        policy_lookup: dict[str, RiskPolicy] | None = None,
    ) -> bool:
        """处理单个 Redis Streams 控制指令（start/pause/stop/update_params/emergency_close）。"""
        runtime = self._runtimes.get(cmd.bot_id)
        if cmd.action == "start":
            if runtime is not None and runtime.bot.status == BotStatus.PAUSED.value:
                target_status = _resolve_active_status(runtime.bot, runtime.environment)
                async with runtime._open_session() as session:
                    await BotStateMachine.transition(
                        runtime.bot, target_status, reason=cmd.reason, session=session
                    )
                await runtime.strategy.on_start()
                return True
            if runtime is None and self._session_factory is not None:
                async with self._session_factory() as session:
                    bot_row = await session.scalar(
                        select(Bot).where(Bot.id == uuid.UUID(cmd.bot_id))
                    )
                if bot_row is not None and self.owns_bot(cmd.bot_id):
                    pol = (policy_lookup or {}).get(cmd.bot_id, _default_steady_policy())
                    started = await self.start_bot(bot_row, policy=pol, reason=cmd.reason)
                    return started is not None
            return runtime is not None

        if runtime is None:
            return False

        if cmd.action == "pause":
            async with runtime._open_session() as session:
                await BotStateMachine.transition(
                    runtime.bot, BotStatus.PAUSED, reason=cmd.reason, session=session
                )
            await runtime.strategy.on_stop()
            await runtime.persist_strategy_state()
            return True

        if cmd.action == "stop":
            return await self.stop_bot(cmd.bot_id, reason=cmd.reason)

        if cmd.action == "update_params":
            runtime.strategy.update_params(cmd.params)
            if self._session_factory is not None:
                async with self._session_factory() as session, session.begin():
                    db_bot = await session.scalar(select(Bot).where(Bot.id == runtime.bot.id))
                    if db_bot is not None:
                        merged = dict(db_bot.strategy_params)
                        merged.update(cmd.params)
                        db_bot.strategy_params = merged
                    session.add(
                        BotEvent(
                            tenant_id=runtime.bot.tenant_id,
                            user_id=runtime.bot.user_id,
                            bot_id=runtime.bot.id,
                            event_type="control_command",
                            reason=f"热更新参数: {cmd.reason}",
                            payload_json=dict(cmd.params),
                            occurred_at=utc_now(),
                        )
                    )
            return True

        if cmd.action == "emergency_close":
            await runtime.emergency_close_all(reason=cmd.reason)
            if runtime.adapter is not None and self._adapter_override is None:
                with contextlib.suppress(Exception):
                    await runtime.adapter.close()
            lock = self._locks.pop(cmd.bot_id, None)
            self._runtimes.pop(cmd.bot_id, None)
            if lock is not None:
                await lock.release()
            return True

        return False

    async def consume_commands_once(
        self,
        *,
        stream_key: str = BOT_COMMAND_STREAM,
        group_name: str = "bot-runners",
        policy_lookup: dict[str, RiskPolicy] | None = None,
    ) -> int:
        """从 Redis Streams 消费并执行一批控制指令。"""
        with contextlib.suppress(Exception):
            await self._redis.xgroup_create(
                name=stream_key, groupname=group_name, id="0-0", mkstream=True
            )
        records: Any = await self._redis.xreadgroup(
            groupname=group_name,
            consumername=self.worker_id,
            streams={stream_key: ">"},
            count=50,
            block=10,
        )
        handled = 0
        ack_ids: list[str] = []
        from alphalynx_engine.exchanges.types import OrderRequest, OrderTriggerType

        async def _dispatch_terminal_cmd(cmd_obj: dict[str, Any]) -> None:
            action = str(cmd_obj.get("action") or "")
            payload = dict(cmd_obj.get("payload") or {})
            if self._session_factory is None:
                return
            order_id_str = str(payload.get("order_id") or "")
            if not order_id_str:
                return
            async with self._session_factory() as session, session.begin():
                rec = await session.scalar(
                    select(TerminalOrderRecord).where(
                        TerminalOrderRecord.id == uuid.UUID(order_id_str)
                    )
                )
                if rec is None:
                    return
                acc = await session.scalar(
                    select(ExchangeAccount).where(ExchangeAccount.id == rec.exchange_account_id)
                )
                if acc is None or acc.env == AccountEnvironment.SHADOW.value:
                    return
                adapter: ExchangeAdapter | None = self._adapter_override
                owns_adapter = False
                if adapter is None and self._decryptor is not None:
                    adapter = await ExchangeAdapterFactory.from_encrypted_account(
                        acc, decryptor=self._decryptor
                    )
                    owns_adapter = True
                if adapter is None:
                    return
                try:
                    if action == "terminal_place_order":
                        side_enum = OrderSide(rec.side)
                        otype_map = {
                            "market": OrderTriggerType.MARKET,
                            "limit": OrderTriggerType.LIMIT,
                            "conditional": OrderTriggerType.CONDITIONAL,
                        }
                        req = OrderRequest(
                            symbol=rec.symbol,
                            side=side_enum,
                            order_type=otype_map.get(rec.order_type, OrderTriggerType.LIMIT),
                            amount=rec.quantity,
                            price=rec.price,
                            stop_price=rec.stop_price,
                            trigger_price=(
                                (rec.stop_price or rec.sl_price)
                                if rec.order_type == "conditional"
                                else None
                            ),
                            client_order_id=rec.client_order_id,
                        )
                        created = await adapter.create_order(req)
                        rec.exchange_order_id = created.order_id
                        rec.status = created.status if created.status in {"filled", "canceled", "rejected"} else "open"
                    elif action == "terminal_cancel_order" and rec.exchange_order_id:
                        await adapter.cancel_order(
                            rec.exchange_order_id,
                            rec.symbol,
                            client_order_id=rec.client_order_id,
                        )
                        rec.status = "canceled"
                    elif action == "terminal_amend_tpsl" and rec.exchange_order_id:
                        await adapter.amend_order(
                            rec.exchange_order_id,
                            rec.symbol,
                            stop_price=rec.sl_price,
                            client_order_id=rec.client_order_id,
                        )
                except Exception as exc:  # noqa: BLE001
                    rec.status = "rejected"
                    rec.risk_reason = f"交易所执行失败: {exc}"
                finally:
                    if owns_adapter:
                        with contextlib.suppress(Exception):
                            await adapter.close()

        for _stream, entries in records or []:
            for raw_id, fields in entries:
                eid = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
                raw_cmd = fields.get(b"command") or fields.get("command")
                if raw_cmd is None:
                    ack_ids.append(eid)
                    continue
                if isinstance(raw_cmd, bytes):
                    raw_cmd = raw_cmd.decode("utf-8")
                parsed_json = json.loads(str(raw_cmd))
                if isinstance(parsed_json, dict) and str(parsed_json.get("action") or "").startswith("terminal_"):
                    await _dispatch_terminal_cmd(parsed_json)
                    handled += 1
                    ack_ids.append(eid)
                    continue
                cmd = BotControlCommand.model_validate_json(str(raw_cmd))
                if self.owns_bot(cmd.bot_id) or cmd.bot_id in self._runtimes:
                    await self.handle_control_command(cmd, policy_lookup=policy_lookup)
                    handled += 1
                    ack_ids.append(eid)
        if ack_ids:
            await self._redis.xack(stream_key, group_name, *ack_ids)
        return handled

    async def shutdown(self) -> None:
        for bot_id in list(self._runtimes.keys()):
            await self.stop_bot(bot_id, reason="worker_shutdown")


def _make_book(symbol: str) -> Any:
    from alphalynx_engine.core.pnl_tracker import BotPositionBook

    return BotPositionBook(symbol=symbol)


def _default_steady_policy() -> RiskPolicy:
    from alphalynx_shared.enums import TradingMode

    return RiskPolicy.from_mode(TradingMode.STEADY)


def make_datetime_from_ms(ts_ms: int) -> datetime:
    from alphalynx_shared.types import from_utc_ms

    return from_utc_ms(ts_ms)
