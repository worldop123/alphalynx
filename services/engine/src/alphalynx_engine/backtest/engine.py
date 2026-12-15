"""Lynx Lab 事件驱动历史回测引擎（无缝复用 P4 BaseStrategy、P5 LynxShield 与 1m 精细撮合）。"""

import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderStatus,
    TradingMode,
)
from alphalynx_shared.exceptions import NotFoundError
from alphalynx_shared.types import ONE, ZERO, to_decimal, to_utc_ms

from alphalynx_engine.backtest.simulator import (
    BacktestMatchingSimulator,
    BacktestPerformanceMetrics,
    BacktestTradeRecord,
    DrawdownPoint,
    EquityPoint,
    FundingSettlementRecord,
    MonthlyReturnCell,
    compute_backtest_metrics,
)
from alphalynx_engine.core.events import (
    BarEvent,
    FillEvent,
    FundingEvent,
    OrderUpdateEvent,
)
from alphalynx_engine.core.registry import StrategyRegistry, get_strategy_registry
from alphalynx_engine.core.strategy import BaseStrategy, CoreStrategyContext
from alphalynx_engine.datahub.history_backfill import SymbolLineageResolver
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import FundingHistoryItem
from alphalynx_engine.execution.shadow import ShadowFill
from alphalynx_engine.risk.models import (
    MarketSpecContext,
    OrderIntent,
    RiskEvaluationContext,
    RiskPolicy,
    RiskRuleConfig,
)
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.strategies.base import StrategyContext, StrategyFillEvent
from alphalynx_engine.strategies.builtin import STRATEGY_REGISTRY, create_strategy


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    """Lynx Lab 回测运行参数。"""

    strategy_code: str
    strategy_params: dict[str, Any] = field(default_factory=dict)
    exchange: ExchangeId = ExchangeId.OKX
    market_type: MarketType = MarketType.LINEAR_PERP
    symbol: str = "BTC/USDT:USDT"
    timeframe: str = "1h"
    initial_capital_usdt: Decimal = Decimal("10000")
    trading_mode: TradingMode = TradingMode.STEADY
    leverage: Decimal = ONE
    maker_fee_rate: Decimal = Decimal("0.0002")
    taker_fee_rate: Decimal = Decimal("0.0005")
    slippage_rate: Decimal = Decimal("0.0003")
    volume_impact_coeff: Decimal = Decimal("0.05")
    maint_margin_rate: Decimal = Decimal("0.005")
    liquidation_fee_rate: Decimal = Decimal("0.005")
    tick_size: Decimal = Decimal("0.01")
    step_size: Decimal = Decimal("0.0001")
    min_notional: Decimal = Decimal("5")
    risk_policy: RiskPolicy | None = None
    risk_config: RiskRuleConfig = field(
        default_factory=lambda: RiskRuleConfig(require_stop_loss=False)
    )
    include_delisted: bool = True
    dataset_version: str | None = None


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """回测完整绩效报告（向后兼容旧摘要字段并新增全量量化指标与明细）。"""

    initial_capital_usdt: Decimal
    final_equity_usdt: Decimal
    total_return_pct: Decimal
    max_drawdown_pct: Decimal
    win_rate_pct: Decimal
    profit_factor: Decimal
    total_trades: int
    rejected_by_risk_count: int
    equity_curve: tuple[EquityPoint, ...]
    fills: tuple[ShadowFill, ...]
    metrics: BacktestPerformanceMetrics
    drawdown_curve: tuple[DrawdownPoint, ...] = ()
    monthly_returns: tuple[MonthlyReturnCell, ...] = ()
    trades: tuple[BacktestTradeRecord, ...] = ()
    funding_settlements: tuple[FundingSettlementRecord, ...] = ()
    dataset_version: str = "ds_v2_survivor_free_default"
    includes_delisted: bool = True


class BacktestEngine:
    """事件驱动回测引擎：策略与实盘逻辑完全同构（零修改直接回测），强制经 Lynx Shield 审核。"""

    def __init__(
        self,
        *,
        shield_secret: str | None = None,
        registry: StrategyRegistry | None = None,
    ) -> None:
        self._shield = LynxShield(signing_secret=shield_secret or secrets.token_hex(24))
        self._registry = registry or get_strategy_registry()

    def _resolve_is_core_strategy(
        self,
        strategy_code: str,
        strategy_instance: BaseStrategy[Any] | None,
        strategy_params: dict[str, Any] | None = None,
    ) -> bool:
        if strategy_instance is not None:
            return True
        if (
            strategy_code in STRATEGY_REGISTRY
            and strategy_params
            and ("order_usdt" in strategy_params or "period" in strategy_params)
        ):
            return False
        try:
            self._registry.get_strategy_class(strategy_code)
            return True
        except NotFoundError:
            pass
        if strategy_code in STRATEGY_REGISTRY:
            return False
        raise KeyError(f"未找到可回测的策略实现: {strategy_code}")

    async def run(
        self,
        config: BacktestConfig,
        bars: list[NormalizedKline],
        *,
        fine_bars: list[NormalizedKline] | None = None,
        funding_history: list[FundingHistoryItem] | None = None,
        strategy_instance: BaseStrategy[Any] | None = None,
        on_progress: Callable[[int], Awaitable[None]] | None = None,
    ) -> BacktestResult:
        """按时间顺序回放历史 K 线（支持 1m 精细撮合与历史资金费率）并生成全量绩效报告。"""
        if not bars:
            raise ValueError("回测 K 线序列不能为空")

        ordered_bars = sorted(bars, key=lambda b: b.open_time_ms)
        ordered_fine = sorted(fine_bars, key=lambda b: b.open_time_ms) if fine_bars else []
        ordered_funding = (
            sorted(funding_history, key=lambda f: f.timestamp) if funding_history else []
        )

        init_cap = to_decimal(config.initial_capital_usdt)
        policy = config.risk_policy or RiskPolicy.from_mode(
            config.trading_mode,
            allowed_strategies=(config.strategy_code,),
        )
        sim = BacktestMatchingSimulator(
            initial_capital_usdt=init_cap,
            maker_fee_rate=config.maker_fee_rate,
            taker_fee_rate=config.taker_fee_rate,
            slippage_rate=config.slippage_rate,
            volume_impact_coeff=config.volume_impact_coeff,
            maint_margin_rate=config.maint_margin_rate,
            liquidation_fee_rate=config.liquidation_fee_rate,
        )

        is_core = self._resolve_is_core_strategy(
            config.strategy_code, strategy_instance, config.strategy_params
        )
        if is_core:
            return await self._run_core_strategy(
                config=config,
                policy=policy,
                sim=sim,
                bars=ordered_bars,
                fine_bars=ordered_fine,
                funding_history=ordered_funding,
                strategy_instance=strategy_instance,
                on_progress=on_progress,
            )
        return await self._run_legacy_strategy(
            config=config,
            policy=policy,
            sim=sim,
            bars=ordered_bars,
            fine_bars=ordered_fine,
            funding_history=ordered_funding,
            on_progress=on_progress,
        )

    def _settle_due_funding(
        self,
        *,
        sim: BacktestMatchingSimulator,
        funding_queue: list[tuple[int, Decimal]],
        funding_cursor: int,
        up_to_ms: int,
        symbol: str,
        mark_price: Decimal,
    ) -> tuple[int, list[FundingEvent]]:
        events: list[FundingEvent] = []
        while funding_cursor < len(funding_queue):
            f_ts, f_rate = funding_queue[funding_cursor]
            if f_ts > up_to_ms:
                break
            sim.apply_funding_settlement(
                symbol=symbol,
                timestamp_ms=f_ts,
                funding_rate=f_rate,
                mark_price=mark_price,
            )
            events.append(
                FundingEvent(
                    exchange="",
                    symbol=symbol,
                    funding_rate=f_rate,
                    mark_price=mark_price,
                    ts_ms=f_ts,
                )
            )
            funding_cursor += 1
        return funding_cursor, events

    def _evaluate_and_dispatch(
        self,
        *,
        intent: OrderIntent,
        policy: RiskPolicy,
        sim: BacktestMatchingSimulator,
        bar: NormalizedKline,
        config: BacktestConfig,
        atr: Decimal | None = None,
    ) -> tuple[bool, OrderStatus | None, ShadowFill | None, str | None]:
        mark_map = {bar.symbol: bar.close}
        acct_snap = sim.to_risk_snapshot(mark_map)
        risk_ctx = RiskEvaluationContext(
            market=MarketSpecContext(
                last_price=bar.close,
                best_bid=bar.close,
                best_ask=bar.close,
                tick_size=config.tick_size,
                step_size=config.step_size,
                min_notional=config.min_notional,
                atr=atr,
                maint_margin_rate=config.maint_margin_rate,
            ),
            config=config.risk_config,
        )
        risk_res = self._shield.evaluate(
            intent,
            policy=policy,
            account=acct_snap,
            resting_orders=sim.get_resting_refs(),
            context=risk_ctx,
        )
        if not risk_res.approved or risk_res.token is None:
            return False, None, None, None
        effective = risk_res.adjusted_intent or intent
        self._shield.verify_token(risk_res.token, effective)
        status, fill, oid = sim.submit_order(
            effective,
            best_bid=bar.close,
            best_ask=bar.close,
            ts_ms=bar.open_time_ms,
            bar=bar,
        )
        return True, status, fill, oid

    async def _run_core_strategy(
        self,
        *,
        config: BacktestConfig,
        policy: RiskPolicy,
        sim: BacktestMatchingSimulator,
        bars: list[NormalizedKline],
        fine_bars: list[NormalizedKline],
        funding_history: list[FundingHistoryItem],
        strategy_instance: BaseStrategy[Any] | None,
        on_progress: Callable[[int], Awaitable[None]] | None,
    ) -> BacktestResult:
        """回放 P4 BaseStrategy（零修改复用：CoreStrategyContext + 事件钩子 + P5 风控）。"""
        strategy = strategy_instance or self._registry.instantiate(
            config.strategy_code, config.strategy_params
        )
        current_bar_ref: list[NormalizedKline] = [bars[0]]
        current_atr_ref: list[Decimal | None] = [None]
        rejected_holder = [0]

        ctx_holder: list[CoreStrategyContext] = []

        async def _submit_from_strategy(intent: OrderIntent) -> dict[str, Any]:
            bar = current_bar_ref[0]
            ok, status, fill, oid = self._evaluate_and_dispatch(
                intent=intent,
                policy=policy,
                sim=sim,
                bar=bar,
                config=config,
                atr=current_atr_ref[0],
            )
            if not ok or status is None or oid is None:
                rejected_holder[0] += 1
                return {"approved": False}

            ctx = ctx_holder[0]
            self._sync_core_ctx(ctx, sim, bar)
            await strategy.on_order_update(
                OrderUpdateEvent(
                    order_id=oid,
                    client_order_id=intent.intent_id,
                    symbol=intent.symbol,
                    side=intent.side,
                    order_type=intent.order_type.value,
                    status=status.value,
                    amount=intent.quantity,
                    filled=fill.quantity if fill is not None else ZERO,
                    price=intent.price,
                    average_price=fill.price if fill is not None else None,
                    ts_ms=bar.open_time_ms,
                )
            )
            if fill is not None:
                await strategy.on_fill(
                    FillEvent(
                        trade_id=fill.fill_id,
                        order_id=fill.order_id,
                        client_order_id=fill.intent_id,
                        symbol=fill.symbol,
                        side=fill.side,
                        price=fill.price,
                        amount=fill.quantity,
                        fee=fill.fee_usdt,
                        fee_currency="USDT",
                        realized_pnl=fill.realized_pnl_usdt,
                        ts_ms=fill.executed_at_ms,
                    )
                )
            return {"approved": True, "order_id": oid}

        async def _cancel_all(symbol: str | None) -> int:
            before = len(sim.resting_orders)
            if symbol is None:
                sim.resting_orders.clear()
            else:
                sim.resting_orders = [r for r in sim.resting_orders if r.intent.symbol != symbol]
            return before - len(sim.resting_orders)

        ctx = CoreStrategyContext(
            tenant_id="backtest-tenant",
            user_id="backtest-user",
            bot_id=f"bt-{uuid.uuid4().hex[:8]}",
            credential_id="backtest-shadow",
            exchange=config.exchange,
            environment=AccountEnvironment.SHADOW,
            market_type=config.market_type,
            symbols=[config.symbol],
            strategy_key=config.strategy_code,
            allocated_capital=sim.initial_capital_usdt,
            leverage=config.leverage,
            submit_order_fn=_submit_from_strategy,
            cancel_all_fn=_cancel_all,
        )
        ctx_holder.append(ctx)
        strategy.bind_context(ctx)
        await strategy.on_init()
        await strategy.on_start()

        funding_queue = [(to_utc_ms(f.timestamp), f.funding_rate) for f in funding_history]
        funding_cursor = 0
        fine_cursor = 0

        equity_curve: list[EquityPoint] = []
        drawdown_curve: list[DrawdownPoint] = []
        peak_eq = sim.initial_capital_usdt
        peak_ts = bars[0].open_time_ms
        current_day: int | None = None
        last_pct = -1
        total_bars = len(bars)

        for idx, bar in enumerate(bars):
            current_bar_ref[0] = bar
            day_idx = bar.open_time_ms // 86_400_000
            if current_day is None or day_idx != current_day:
                current_day = day_idx
                sim.reset_daily_baseline({bar.symbol: bar.open})

            next_bar_ts = (
                bars[idx + 1].open_time_ms
                if idx + 1 < total_bars
                else bar.open_time_ms + 86_400_000
            )
            # 1. 若提供 1m 精细 K 线，则在主 Bar 区间内按分钟精细撮合限价单/强平/资金费
            matched_resting: list[ShadowFill] = []
            if fine_bars:
                while fine_cursor < len(fine_bars):
                    fb = fine_bars[fine_cursor]
                    if fb.open_time_ms < bar.open_time_ms:
                        fine_cursor += 1
                        continue
                    if fb.open_time_ms >= next_bar_ts:
                        break
                    funding_cursor, f_evs = self._settle_due_funding(
                        sim=sim,
                        funding_queue=funding_queue,
                        funding_cursor=funding_cursor,
                        up_to_ms=fb.open_time_ms,
                        symbol=bar.symbol,
                        mark_price=fb.close,
                    )
                    for fev in f_evs:
                        await strategy.on_funding(fev)
                    matched_resting.extend(sim.step_bar(fb))
                    fine_cursor += 1
            else:
                funding_cursor, f_evs = self._settle_due_funding(
                    sim=sim,
                    funding_queue=funding_queue,
                    funding_cursor=funding_cursor,
                    up_to_ms=bar.open_time_ms,
                    symbol=bar.symbol,
                    mark_price=bar.close,
                )
                for fev in f_evs:
                    await strategy.on_funding(fev)
                matched_resting.extend(sim.step_bar(bar))

            for rf in matched_resting:
                await strategy.on_fill(
                    FillEvent(
                        trade_id=rf.fill_id,
                        order_id=rf.order_id,
                        client_order_id=rf.intent_id,
                        symbol=rf.symbol,
                        side=rf.side,
                        price=rf.price,
                        amount=rf.quantity,
                        fee=rf.fee_usdt,
                        fee_currency="USDT",
                        realized_pnl=rf.realized_pnl_usdt,
                        ts_ms=rf.executed_at_ms,
                    )
                )

            # 2. 更新增量指标与策略账户快照
            bar_ev = BarEvent(
                exchange=bar.exchange.value,
                symbol=bar.symbol,
                timeframe=bar.timeframe,
                open_time_ms=bar.open_time_ms,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
                is_closed=bar.is_closed,
            )
            ind_snap = ctx.ingest_bar(bar_ev)
            atr_val = ind_snap.get("atr")
            current_atr_ref[0] = atr_val if isinstance(atr_val, Decimal) else None
            self._sync_core_ctx(ctx, sim, bar)

            # 3. 驱动策略 on_bar（策略内 submit_order 自动走 LynxShield + 撮合）
            await strategy.on_bar(bar_ev)

            # 4. 记录净值曲线与回撤曲线
            snap = sim.to_risk_snapshot({bar.symbol: bar.close})
            if snap.current_equity_usdt >= peak_eq:
                peak_eq = snap.current_equity_usdt
                peak_ts = bar.open_time_ms
            dd_dur_hrs = Decimal(max(0, bar.open_time_ms - peak_ts)) / Decimal("3600000")
            equity_curve.append(
                EquityPoint(
                    timestamp_ms=bar.open_time_ms,
                    equity_usdt=snap.current_equity_usdt,
                    drawdown_pct=snap.total_drawdown_pct,
                )
            )
            drawdown_curve.append(
                DrawdownPoint(
                    timestamp_ms=bar.open_time_ms,
                    drawdown_pct=snap.total_drawdown_pct,
                    peak_equity_usdt=peak_eq,
                    duration_hours=dd_dur_hrs,
                )
            )

            if on_progress is not None:
                pct = int(((idx + 1) * 100) / total_bars)
                if pct >= last_pct + 10 or idx + 1 == total_bars:
                    last_pct = pct
                    await on_progress(pct)

        await strategy.on_stop()
        ds_ver = config.dataset_version or SymbolLineageResolver().build_dataset_version(
            exchange=config.exchange.value,
            symbols=[config.symbol],
            include_delisted=config.include_delisted,
        )
        return self._finalize_result(
            sim=sim,
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve,
            rejected_count=rejected_holder[0],
            dataset_version=ds_ver,
            includes_delisted=config.include_delisted,
        )

    @staticmethod
    def _sync_core_ctx(
        ctx: CoreStrategyContext, sim: BacktestMatchingSimulator, bar: NormalizedKline
    ) -> None:
        mark_map = {bar.symbol: bar.close}
        pos_map = {sym: pos.quantity for sym, pos in sim.positions.items() if pos.quantity != ZERO}
        avg_map = {
            sym: pos.avg_entry_price for sym, pos in sim.positions.items() if pos.quantity != ZERO
        }
        ctx.sync_account_state(
            equity_usdt=sim.equity_usdt(mark_map),
            balances={"USDT": sim.cash_usdt},
            positions=pos_map,
            avg_entry_prices=avg_map,
        )

    async def _run_legacy_strategy(
        self,
        *,
        config: BacktestConfig,
        policy: RiskPolicy,
        sim: BacktestMatchingSimulator,
        bars: list[NormalizedKline],
        fine_bars: list[NormalizedKline],
        funding_history: list[FundingHistoryItem],
        on_progress: Callable[[int], Awaitable[None]] | None,
    ) -> BacktestResult:
        """兼容回放 strategies/builtin.py 策略类。"""
        strategy = create_strategy(config.strategy_code, config.strategy_params)
        ctx = StrategyContext(
            tenant_id="backtest-tenant",
            user_id="backtest-user",
            bot_id="backtest-bot",
            credential_id="backtest-shadow",
            exchange=config.exchange,
            environment=AccountEnvironment.SHADOW,
            market_type=config.market_type,
            symbol=config.symbol,
            strategy_code=config.strategy_code,
            equity_usdt=sim.initial_capital_usdt,
            available_usdt=sim.initial_capital_usdt,
            leverage=config.leverage,
            params=config.strategy_params,
        )
        strategy.on_start(ctx)

        funding_queue = [(to_utc_ms(f.timestamp), f.funding_rate) for f in funding_history]
        funding_cursor = 0
        fine_cursor = 0
        rejected_count = 0
        equity_curve: list[EquityPoint] = []
        drawdown_curve: list[DrawdownPoint] = []
        peak_eq = sim.initial_capital_usdt
        peak_ts = bars[0].open_time_ms
        current_day: int | None = None
        last_pct = -1
        total_bars = len(bars)

        for idx, bar in enumerate(bars):
            day_idx = bar.open_time_ms // 86_400_000
            if current_day is None or day_idx != current_day:
                current_day = day_idx
                sim.reset_daily_baseline({bar.symbol: bar.open})

            next_bar_ts = (
                bars[idx + 1].open_time_ms
                if idx + 1 < total_bars
                else bar.open_time_ms + 86_400_000
            )
            resting_fills: list[ShadowFill] = []
            if fine_bars:
                while fine_cursor < len(fine_bars):
                    fb = fine_bars[fine_cursor]
                    if fb.open_time_ms < bar.open_time_ms:
                        fine_cursor += 1
                        continue
                    if fb.open_time_ms >= next_bar_ts:
                        break
                    funding_cursor, _ = self._settle_due_funding(
                        sim=sim,
                        funding_queue=funding_queue,
                        funding_cursor=funding_cursor,
                        up_to_ms=fb.open_time_ms,
                        symbol=bar.symbol,
                        mark_price=fb.close,
                    )
                    resting_fills.extend(sim.step_bar(fb))
                    fine_cursor += 1
            else:
                funding_cursor, _ = self._settle_due_funding(
                    sim=sim,
                    funding_queue=funding_queue,
                    funding_cursor=funding_cursor,
                    up_to_ms=bar.open_time_ms,
                    symbol=bar.symbol,
                    mark_price=bar.close,
                )
                resting_fills.extend(sim.step_bar(bar))

            for fill in resting_fills:
                strategy.on_fill(
                    ctx,
                    StrategyFillEvent(
                        order_id=fill.order_id,
                        symbol=fill.symbol,
                        side=fill.side,
                        price=fill.price,
                        quantity=fill.quantity,
                        fee_amount=fill.fee_usdt,
                        realized_pnl=fill.realized_pnl_usdt,
                        executed_at_ms=fill.executed_at_ms,
                    ),
                )

            mark_map = {bar.symbol: bar.close}
            pos = sim.positions.get(bar.symbol)
            ctx.position_qty = pos.quantity if pos is not None else ZERO
            ctx.avg_entry_price = pos.avg_entry_price if pos is not None else ZERO
            ctx.equity_usdt = sim.equity_usdt(mark_map)
            ctx.available_usdt = sim.cash_usdt

            for intent in strategy.on_bar(ctx, bar):
                ok, status, submitted_fill, _oid = self._evaluate_and_dispatch(
                    intent=intent,
                    policy=policy,
                    sim=sim,
                    bar=bar,
                    config=config,
                )
                if not ok:
                    rejected_count += 1
                    continue
                if status == OrderStatus.FILLED and submitted_fill is not None:
                    pos_after = sim.positions.get(bar.symbol)
                    ctx.position_qty = pos_after.quantity if pos_after else ZERO
                    ctx.avg_entry_price = pos_after.avg_entry_price if pos_after else ZERO
                    ctx.equity_usdt = sim.equity_usdt(mark_map)
                    strategy.on_fill(
                        ctx,
                        StrategyFillEvent(
                            order_id=submitted_fill.order_id,
                            symbol=submitted_fill.symbol,
                            side=submitted_fill.side,
                            price=submitted_fill.price,
                            quantity=submitted_fill.quantity,
                            fee_amount=submitted_fill.fee_usdt,
                            realized_pnl=submitted_fill.realized_pnl_usdt,
                            executed_at_ms=submitted_fill.executed_at_ms,
                        ),
                    )

            snap = sim.to_risk_snapshot(mark_map)
            if snap.current_equity_usdt >= peak_eq:
                peak_eq = snap.current_equity_usdt
                peak_ts = bar.open_time_ms
            dd_dur_hrs = Decimal(max(0, bar.open_time_ms - peak_ts)) / Decimal("3600000")
            equity_curve.append(
                EquityPoint(
                    timestamp_ms=bar.open_time_ms,
                    equity_usdt=snap.current_equity_usdt,
                    drawdown_pct=snap.total_drawdown_pct,
                )
            )
            drawdown_curve.append(
                DrawdownPoint(
                    timestamp_ms=bar.open_time_ms,
                    drawdown_pct=snap.total_drawdown_pct,
                    peak_equity_usdt=peak_eq,
                    duration_hours=dd_dur_hrs,
                )
            )

            if on_progress is not None:
                pct = int(((idx + 1) * 100) / total_bars)
                if pct >= last_pct + 10 or idx + 1 == total_bars:
                    last_pct = pct
                    await on_progress(pct)

        strategy.on_stop(ctx)
        ds_ver = config.dataset_version or SymbolLineageResolver().build_dataset_version(
            exchange=config.exchange.value,
            symbols=[config.symbol],
            include_delisted=config.include_delisted,
        )
        return self._finalize_result(
            sim=sim,
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve,
            rejected_count=rejected_count,
            dataset_version=ds_ver,
            includes_delisted=config.include_delisted,
        )

    @staticmethod
    def _finalize_result(
        *,
        sim: BacktestMatchingSimulator,
        equity_curve: list[EquityPoint],
        drawdown_curve: list[DrawdownPoint],
        rejected_count: int,
        dataset_version: str = "ds_v2_survivor_free_default",
        includes_delisted: bool = True,
    ) -> BacktestResult:
        metrics, monthly = compute_backtest_metrics(
            simulator=sim,
            equity_curve=equity_curve,
            drawdown_curve=drawdown_curve,
        )
        return BacktestResult(
            initial_capital_usdt=metrics.initial_capital_usdt,
            final_equity_usdt=metrics.final_equity_usdt,
            total_return_pct=metrics.total_return_pct,
            max_drawdown_pct=metrics.max_drawdown_pct,
            win_rate_pct=metrics.win_rate_pct,
            profit_factor=metrics.profit_factor,
            total_trades=metrics.total_trades,
            rejected_by_risk_count=rejected_count,
            equity_curve=tuple(equity_curve),
            fills=tuple(sim.fills),
            metrics=metrics,
            drawdown_curve=tuple(drawdown_curve),
            monthly_returns=monthly,
            trades=tuple(sim.trades),
            funding_settlements=tuple(sim.funding_settlements),
            dataset_version=dataset_version,
            includes_delisted=includes_delisted,
        )
