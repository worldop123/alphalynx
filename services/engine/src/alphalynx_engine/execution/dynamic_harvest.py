"""智能仓位与净利收割引擎（Dynamic Position & Net-Harvest Engine）。

严格使用 Decimal 构建于 `execution` 与 `risk` 之上：
1. 扣费净利核算（Fee-Aware Net PnL）与真实保本价（Fee-Adjusted Breakeven Price）
2. 自适应收割策略（Mode A 稳健落袋 / Mode B 脉冲 vs 趋势自适应 / Mode C 时间衰减逃生）
3. 严格区分浮盈与浮亏的自适应加减仓（仅保本后允许递减金字塔加仓，严禁无保护亏损摊平）
4. 遵循交易所全仓/逐仓机制的自适应升降杠杆治理（自动减杠杆默认开启，加杠杆默认关闭且严禁浮亏硬扛）
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from enum import StrEnum
from typing import Any, Literal

from alphalynx_shared.enums import MarketType, OrderSide, TradingMode, TRADING_MODE_PRESETS
from alphalynx_shared.types import HUNDRED, ONE, ZERO
from pydantic import BaseModel, Field

from alphalynx_engine.execution.smart_routing import VenueFeeSchedule


class HarvestMode(StrEnum):
    """智能收割模式。"""

    STEADY_HARVEST = "steady_harvest"  # 模式 A：稳健落袋型
    PULSE_ADAPTIVE = "pulse_adaptive"  # 模式 B：脉冲波动自适应型
    TREND_HOLD = "trend_hold"  # 趋势拿住型


class HarvestActionType(StrEnum):
    """引擎单次评估产生的执行动作。"""

    HOLD = "hold"
    PARTIAL_HARVEST = "partial_harvest"
    FULL_HARVEST = "full_harvest"
    MOVE_STOP_TO_BREAKEVEN = "move_stop_to_breakeven"
    TIME_DECAY_EXIT = "time_decay_exit"
    DERISK_REDUCE = "derisk_reduce"
    PYRAMID_ADD = "pyramid_add"
    BLOCKED_NET_NEGATIVE = "blocked_net_negative"


class HarvestLadderRung(BaseModel):
    """分批止盈阶梯档位。"""

    trigger_net_pct: Decimal = Field(default=Decimal("1.5"), gt=ZERO, le=Decimal("200"))
    close_ratio_pct: Decimal = Field(default=Decimal("50"), gt=ZERO, le=Decimal("100"))
    move_sl_to_breakeven: bool = True


class DynamicPositionConfig(BaseModel):
    """机器人级可独立开关的「智能仓位与净利收割引擎」配置。"""

    enabled: bool = True
    harvest_mode: HarvestMode = HarvestMode.STEADY_HARVEST

    # 1. 费率与滑点精度
    entry_fee_bps: Decimal = Field(default=Decimal("5.0"), ge=ZERO, le=Decimal("50"))
    exit_fee_bps: Decimal = Field(default=Decimal("5.0"), ge=ZERO, le=Decimal("50"))
    estimated_slippage_bps: Decimal = Field(default=Decimal("3.0"), ge=ZERO, le=Decimal("50"))
    breakeven_buffer_pct: Decimal = Field(default=Decimal("0.05"), ge=ZERO, le=Decimal("2.0"))

    # 2. 模式 A：稳健落袋阶梯 + 移动追踪
    harvest_ladder: list[HarvestLadderRung] = Field(
        default_factory=lambda: [
            HarvestLadderRung(trigger_net_pct=Decimal("1.5"), close_ratio_pct=Decimal("50"), move_sl_to_breakeven=True),
            HarvestLadderRung(trigger_net_pct=Decimal("3.2"), close_ratio_pct=Decimal("30"), move_sl_to_breakeven=True),
        ]
    )
    trailing_drawdown_pct: Decimal = Field(default=Decimal("1.2"), ge=Decimal("0.2"), le=Decimal("25"))
    trailing_atr_mult: Decimal = Field(default=Decimal("1.6"), ge=Decimal("0.5"), le=Decimal("8"))

    # 3. 模式 B：脉冲假突破 vs 真趋势自适应
    pulse_atr_extension_mult: Decimal = Field(default=Decimal("2.2"), ge=Decimal("1.0"), le=Decimal("8"))
    pulse_volume_decay_ratio: Decimal = Field(default=Decimal("0.65"), ge=Decimal("0.1"), le=Decimal("1.2"))
    pulse_sell_pressure_threshold: Decimal = Field(default=Decimal("0.65"), ge=Decimal("0.1"), le=Decimal("1.0"))
    pulse_funding_spike_bps: Decimal = Field(default=Decimal("8.0"), ge=Decimal("1.0"), le=Decimal("100"))
    pulse_min_net_harvest_pct: Decimal = Field(default=Decimal("0.35"), ge=Decimal("0.05"), le=Decimal("10"))
    pulse_fast_close_ratio_pct: Decimal = Field(default=Decimal("75"), ge=Decimal("25"), le=Decimal("100"))
    trend_trailing_widening_mult: Decimal = Field(default=Decimal("1.8"), ge=Decimal("1.0"), le=Decimal("4.0"))
    enable_deepseek_pulse_confirm: bool = False
    deepseek_timeout_seconds: float = 1.5

    # 4. 模式 C：时间衰减逃生
    time_decay_enabled: bool = True
    max_sideways_hours: Decimal = Field(default=Decimal("18"), ge=Decimal("1"), le=Decimal("168"))
    sideways_min_net_pct: Decimal = Field(default=Decimal("0.25"), ge=Decimal("0"), le=Decimal("10"))
    negative_funding_bleed_exit: bool = True

    # 5. 自适应减仓与保护后浮盈金字塔加仓
    atr_derisk_enabled: bool = True
    atr_spike_multiplier: Decimal = Field(default=Decimal("2.0"), ge=Decimal("1.2"), le=Decimal("6.0"))
    drawdown_derisk_enabled: bool = True
    drawdown_derisk_threshold_pct: Decimal = Field(default=Decimal("6.0"), ge=Decimal("1.0"), le=Decimal("30"))
    drawdown_derisk_reduce_pct: Decimal = Field(default=Decimal("35"), ge=Decimal("10"), le=Decimal("90"))
    liquidation_guard_distance_pct: Decimal = Field(default=Decimal("8.0"), ge=Decimal("2.0"), le=Decimal("40"))

    pyramid_enabled: bool = False
    pyramid_min_net_r: Decimal = Field(default=Decimal("1.0"), ge=Decimal("0.5"), le=Decimal("5.0"))
    pyramid_layer_ratios: list[Decimal] = Field(
        default_factory=lambda: [Decimal("0.50"), Decimal("0.30"), Decimal("0.20")]
    )

    # 6. 自适应加/减杠杆治理
    auto_deleverage_enabled: bool = True
    auto_increase_leverage_enabled: bool = False  # 安全红线：默认关闭，必须用户主动开启
    max_custom_leverage: Decimal = Field(default=Decimal("3"), ge=ONE, le=Decimal("20"))
    margin_mode: Literal["cross", "isolated"] = "isolated"
    consecutive_loss_deleverage_trigger: int = Field(default=2, ge=1, le=10)


@dataclass(frozen=True, slots=True)
class NetPositionValuation:
    """扣费净利与真实保本价精确核算快照（全 Decimal）。"""

    side: OrderSide
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    gross_unrealized_pnl_usdt: Decimal
    actual_entry_fee_usdt: Decimal
    estimated_exit_fee_usdt: Decimal
    estimated_slippage_usdt: Decimal
    cumulative_funding_usdt: Decimal  # 正数表示净收资金费，负数表示净付资金费
    net_pnl_usdt: Decimal
    net_roi_pct: Decimal
    gross_roi_pct: Decimal
    true_breakeven_price: Decimal
    protected_breakeven_price: Decimal
    estimated_close_net_usdt: Decimal
    is_net_profitable: bool
    cost_drag_usdt: Decimal


class FeeAwareNetPnlCalculator:
    """扣费净利与真实保本价计算器（严格杜绝"表面赚、实则倒亏手续费"）。"""

    @staticmethod
    def _quantize_px(val: Decimal) -> Decimal:
        return val.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)

    @staticmethod
    def _quantize_usdt(val: Decimal) -> Decimal:
        return val.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

    @classmethod
    def evaluate_position(
        cls,
        *,
        side: OrderSide,
        quantity: Decimal,
        entry_price: Decimal,
        mark_price: Decimal,
        leverage: Decimal = ONE,
        actual_entry_fee_usdt: Decimal | None = None,
        cumulative_funding_usdt: Decimal = ZERO,
        entry_fee_bps: Decimal = Decimal("5.0"),
        exit_fee_bps: Decimal = Decimal("5.0"),
        estimated_slippage_bps: Decimal = Decimal("3.0"),
        breakeven_buffer_pct: Decimal = Decimal("0.05"),
        fee_schedule: VenueFeeSchedule | None = None,
        exit_is_maker: bool = False,
    ) -> NetPositionValuation:
        qty = abs(quantity)
        if qty <= ZERO or entry_price <= ZERO or mark_price <= ZERO:
            return NetPositionValuation(
                side=side,
                quantity=ZERO,
                entry_price=entry_price,
                mark_price=mark_price,
                gross_unrealized_pnl_usdt=ZERO,
                actual_entry_fee_usdt=ZERO,
                estimated_exit_fee_usdt=ZERO,
                estimated_slippage_usdt=ZERO,
                cumulative_funding_usdt=ZERO,
                net_pnl_usdt=ZERO,
                net_roi_pct=ZERO,
                gross_roi_pct=ZERO,
                true_breakeven_price=entry_price,
                protected_breakeven_price=entry_price,
                estimated_close_net_usdt=ZERO,
                is_net_profitable=False,
                cost_drag_usdt=ZERO,
            )

        if fee_schedule is not None:
            e_bps = fee_schedule.effective_taker_bps()
            x_bps = (
                fee_schedule.effective_maker_bps()
                if exit_is_maker
                else fee_schedule.effective_taker_bps()
            )
        else:
            e_bps = entry_fee_bps
            x_bps = exit_fee_bps

        entry_notional = entry_price * qty
        mark_notional = mark_price * qty
        eff_lev = max(ONE, leverage)
        margin_basis = entry_notional / eff_lev

        if side == OrderSide.BUY:
            gross_pnl = (mark_price - entry_price) * qty
        else:
            gross_pnl = (entry_price - mark_price) * qty

        entry_fee = (
            abs(actual_entry_fee_usdt)
            if actual_entry_fee_usdt is not None
            else (entry_notional * e_bps / Decimal("10000"))
        )
        est_exit_fee = mark_notional * x_bps / Decimal("10000")
        est_slip = (
            ZERO if exit_is_maker else (mark_notional * estimated_slippage_bps / Decimal("10000"))
        )
        cost_drag = entry_fee + est_exit_fee + est_slip - cumulative_funding_usdt
        net_pnl = gross_pnl - cost_drag

        gross_roi_pct = (gross_pnl / margin_basis) * HUNDRED if margin_basis > ZERO else ZERO
        net_roi_pct = (net_pnl / margin_basis) * HUNDRED if margin_basis > ZERO else ZERO

        # 精确求解真实保本价：P_be 使 (P_be - entry)*qty - entry_fee - P_be*qty*(exit_rate+slip_rate) + funding = 0
        exit_cost_rate = (x_bps + (ZERO if exit_is_maker else estimated_slippage_bps)) / Decimal("10000")
        fixed_cost = entry_fee - cumulative_funding_usdt  # 正数表示已累计成本，负数表示资费收益有盈余
        buf_ratio = breakeven_buffer_pct / HUNDRED

        if side == OrderSide.BUY:
            denom = qty * max(Decimal("0.5"), ONE - exit_cost_rate)
            raw_be = (entry_notional + fixed_cost) / denom
            prot_be = raw_be * (ONE + buf_ratio)
        else:
            denom = qty * (ONE + exit_cost_rate)
            raw_be = (entry_notional - fixed_cost) / denom
            prot_be = raw_be * max(Decimal("0.01"), ONE - buf_ratio)

        raw_be = max(Decimal("0.00000001"), raw_be)
        prot_be = max(Decimal("0.00000001"), prot_be)

        return NetPositionValuation(
            side=side,
            quantity=qty,
            entry_price=entry_price,
            mark_price=mark_price,
            gross_unrealized_pnl_usdt=cls._quantize_usdt(gross_pnl),
            actual_entry_fee_usdt=cls._quantize_usdt(entry_fee),
            estimated_exit_fee_usdt=cls._quantize_usdt(est_exit_fee),
            estimated_slippage_usdt=cls._quantize_usdt(est_slip),
            cumulative_funding_usdt=cls._quantize_usdt(cumulative_funding_usdt),
            net_pnl_usdt=cls._quantize_usdt(net_pnl),
            net_roi_pct=net_roi_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            gross_roi_pct=gross_roi_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            true_breakeven_price=cls._quantize_px(raw_be),
            protected_breakeven_price=cls._quantize_px(prot_be),
            estimated_close_net_usdt=cls._quantize_usdt(net_pnl),
            is_net_profitable=(net_pnl > ZERO),
            cost_drag_usdt=cls._quantize_usdt(cost_drag),
        )


@dataclass(frozen=True, slots=True)
class PulseSignalSnapshot:
    """持仓期短周期微结构脉冲与真趋势信号快照。"""

    atr_current: Decimal
    atr_entry: Decimal
    price_extension_atr: Decimal = ZERO  # 当前价格偏离短期均线的 ATR 倍数
    volume_ratio_to_avg: Decimal = ONE  # 最新成交量相对均量比例（<0.65 表示量能快速萎缩）
    orderbook_sell_pressure: Decimal = Decimal("0.5")  # 多头时买盘撤单卖压占比（空头时反过来用 1-x）
    funding_rate_bps: Decimal = ZERO
    ema_trend_aligned: bool = False  # 多周期均线是否顺向排列
    breakout_volume_confirmed: bool = False  # 是否放量突破关键位


@dataclass
class PositionHarvestState:
    """单个机器人标的的收割与金字塔追踪状态机。"""

    triggered_ladder_indices: set[int] = field(default_factory=set)
    peak_net_roi_pct: Decimal = ZERO
    peak_net_pnl_usdt: Decimal = ZERO
    breakeven_stop_active: bool = False
    active_stop_loss_price: Decimal | None = None
    pyramid_layers_added: int = 0
    opened_at_ts_ms: int | None = None
    initial_risk_usdt: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class DynamicHarvestDecision:
    """智能仓位与净利收割引擎单步决策结论。"""

    action: HarvestActionType
    quantity_to_trade: Decimal = ZERO
    new_stop_loss_price: Decimal | None = None
    effective_trailing_pct: Decimal | None = None
    valuation: NetPositionValuation | None = None
    reason_zh: str = ""
    classification: str = "neutral"  # pulse_exhaustion | true_trend | sideways_decay | derisk | ladder | pyramid
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LeverageAdjustmentDecision:
    """自适应杠杆调整建议（严格遵循跨/逐仓机制及防强平红线）。"""

    action: Literal["keep", "decrease", "increase", "blocked_or_derisk_first"]
    current_leverage: Decimal
    target_leverage: Decimal
    margin_mode: Literal["cross", "isolated"]
    recommend_position_reduce_first: bool = False
    reason_zh: str = ""
    exchange_semantics_note: str = ""


class AdaptiveLeverageGovernor:
    """自适应加/减杠杆控制器（默认减杠杆保护本金，加杠杆严格受限）。"""

    @staticmethod
    def evaluate(
        *,
        cfg: DynamicPositionConfig,
        trading_mode: TradingMode,
        current_leverage: Decimal,
        has_open_position: bool,
        valuation: NetPositionValuation | None,
        atr_ratio: Decimal,
        consecutive_losses: int,
        drawdown_pct: Decimal,
        adx_value: Decimal = Decimal("20"),
        macro_event_or_weekend: bool = False,
        recently_stopped_out: bool = False,
        exchange_allows_in_pos_leverage_edit: bool = True,
        estimated_post_liq_distance_pct: Decimal = Decimal("15"),
    ) -> LeverageAdjustmentDecision:
        preset = TRADING_MODE_PRESETS.get(trading_mode)
        mode_cap = preset.max_leverage if preset is not None else Decimal("3")
        hard_cap = min(mode_cap, cfg.max_custom_leverage)

        semantics_note = (
            "全仓模式(Cross)：调高杠杆仅释放起始保证金并缩小单仓占款视图，实际强平风险由全账户净值与总名义仓位共同决定"
            if cfg.margin_mode == "cross"
            else "逐仓模式(Isolated)：直接调整本仓独立保证金率与强平价，部分交易所禁止持仓中直接降杠杆导致追加保证金"
        )

        # 1. 自动减杠杆 / 降维保命（默认开启）
        stress_reasons: list[str] = []
        if cfg.auto_deleverage_enabled:
            if atr_ratio >= cfg.atr_spike_multiplier:
                stress_reasons.append(f"波动率骤增至 {atr_ratio:.2f}x")
            if consecutive_losses >= cfg.consecutive_loss_deleverage_trigger:
                stress_reasons.append(f"连续亏损 {consecutive_losses} 次")
            if drawdown_pct >= cfg.drawdown_derisk_threshold_pct:
                stress_reasons.append(f"净值回撤 {drawdown_pct:.1f}%")
            if macro_event_or_weekend:
                stress_reasons.append("宏观重大事件/周末流动性防御期")

        if stress_reasons:
            reduced = max(ONE, (current_leverage * Decimal("0.5")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if has_open_position and cfg.margin_mode == "isolated" and not exchange_allows_in_pos_leverage_edit:
                return LeverageAdjustmentDecision(
                    action="blocked_or_derisk_first",
                    current_leverage=current_leverage,
                    target_leverage=reduced,
                    margin_mode=cfg.margin_mode,
                    recommend_position_reduce_first=True,
                    reason_zh=f"{'、'.join(stress_reasons)}；当前逐仓持仓不支持直接降杠杆，优先触发主动减仓降低实际有效杠杆",
                    exchange_semantics_note=semantics_note,
                )
            if reduced < current_leverage:
                return LeverageAdjustmentDecision(
                    action="decrease",
                    current_leverage=current_leverage,
                    target_leverage=reduced,
                    margin_mode=cfg.margin_mode,
                    recommend_position_reduce_first=has_open_position,
                    reason_zh=f"触发自动降杠杆保护（{'、'.join(stress_reasons)}）：杠杆建议由 {current_leverage}x 下调至 {reduced}x",
                    exchange_semantics_note=semantics_note,
                )

        # 2. 安全限额内温和加杠杆（默认关闭，且严禁持仓浮亏或刚止损时加杠杆）
        if not cfg.auto_increase_leverage_enabled:
            return LeverageAdjustmentDecision(
                action="keep",
                current_leverage=current_leverage,
                target_leverage=min(current_leverage, hard_cap),
                margin_mode=cfg.margin_mode,
                reason_zh="安全加杠杆开关处于关闭状态，维持当前杠杆",
                exchange_semantics_note=semantics_note,
            )

        if has_open_position and valuation is not None and not valuation.is_net_profitable:
            return LeverageAdjustmentDecision(
                action="blocked_or_derisk_first",
                current_leverage=current_leverage,
                target_leverage=current_leverage,
                margin_mode=cfg.margin_mode,
                reason_zh="安全红线拦截：当前持仓扣费后处于浮亏状态，严禁提高杠杆硬扛",
                exchange_semantics_note=semantics_note,
            )

        if recently_stopped_out or consecutive_losses > 0:
            return LeverageAdjustmentDecision(
                action="blocked_or_derisk_first",
                current_leverage=current_leverage,
                target_leverage=current_leverage,
                margin_mode=cfg.margin_mode,
                reason_zh="安全红线拦截：近期存在止损或连亏记录，冷静期内禁止上调杠杆",
                exchange_semantics_note=semantics_note,
            )

        if has_open_position and valuation is not None and valuation.is_net_profitable:
            # 有盈利仓位时，若逐仓强平距离不够安全也拒绝上调
            if estimated_post_liq_distance_pct < cfg.liquidation_guard_distance_pct:
                return LeverageAdjustmentDecision(
                    action="blocked_or_derisk_first",
                    current_leverage=current_leverage,
                    target_leverage=current_leverage,
                    margin_mode=cfg.margin_mode,
                    reason_zh=f"调高后强平安全距离仅 {estimated_post_liq_distance_pct:.1f}%，拒绝调整",
                    exchange_semantics_note=semantics_note,
                )

        # 仅低波动 + 强趋势 + 低于模式天花板时允许温和上调
        is_low_vol_strong_trend = (atr_ratio <= Decimal("1.05")) and (adx_value >= Decimal("25"))
        if is_low_vol_strong_trend and current_leverage < hard_cap:
            stepped = min(hard_cap, current_leverage + ONE)
            return LeverageAdjustmentDecision(
                action="increase",
                current_leverage=current_leverage,
                target_leverage=stepped,
                margin_mode=cfg.margin_mode,
                reason_zh=f"满足低波动强趋势条件（ATR比={atr_ratio:.2f}x, ADX={adx_value:.0f}）且受限于模式上限 {hard_cap}x，允许温和上调至 {stepped}x",
                exchange_semantics_note=semantics_note,
            )

        return LeverageAdjustmentDecision(
            action="keep",
            current_leverage=current_leverage,
            target_leverage=min(current_leverage, hard_cap),
            margin_mode=cfg.margin_mode,
            reason_zh="未触发升降杠杆边界，维持当前杠杆",
            exchange_semantics_note=semantics_note,
        )


DeepSeekPulseConfirmFn = Callable[[dict[str, Any]], Awaitable[str | None]]


class DynamicPositionHarvestEngine:
    """智能仓位与净利收割核心引擎（策略无关插件，可叠加任意策略）。"""

    @staticmethod
    def _is_pulse_exhaustion(side: OrderSide, cfg: DynamicPositionConfig, sig: PulseSignalSnapshot) -> tuple[bool, str]:
        directional_sell_pressure = (
            sig.orderbook_sell_pressure if side == OrderSide.BUY else (ONE - sig.orderbook_sell_pressure)
        )
        funding_against = (
            sig.funding_rate_bps >= cfg.pulse_funding_spike_bps
            if side == OrderSide.BUY
            else sig.funding_rate_bps <= -cfg.pulse_funding_spike_bps
        )
        atr_stretched = sig.price_extension_atr >= cfg.pulse_atr_extension_mult
        vol_shrinking = sig.volume_ratio_to_avg <= cfg.pulse_volume_decay_ratio
        book_heavy = directional_sell_pressure >= cfg.pulse_sell_pressure_threshold

        if atr_stretched and (vol_shrinking or book_heavy or funding_against):
            reasons = [f"价格偏离均线 {sig.price_extension_atr:.1f}×ATR"]
            if vol_shrinking:
                reasons.append(f"成交量萎缩至 {sig.volume_ratio_to_avg:.2f}x")
            if book_heavy:
                reasons.append(f"反向盘口抛压 {directional_sell_pressure * HUNDRED:.0f}%")
            if funding_against:
                reasons.append(f"资金费率飙升 {sig.funding_rate_bps:.1f}bps")
            return True, "；".join(reasons)
        return False, ""

    @staticmethod
    def _is_true_trend(cfg: DynamicPositionConfig, sig: PulseSignalSnapshot) -> bool:
        return sig.ema_trend_aligned and sig.breakout_volume_confirmed

    @classmethod
    def evaluate_step(
        cls,
        *,
        cfg: DynamicPositionConfig,
        state: PositionHarvestState,
        side: OrderSide,
        quantity: Decimal,
        entry_price: Decimal,
        mark_price: Decimal,
        leverage: Decimal = ONE,
        actual_entry_fee_usdt: Decimal | None = None,
        cumulative_funding_usdt: Decimal = ZERO,
        signal: PulseSignalSnapshot | None = None,
        now_ts_ms: int = 0,
        bot_drawdown_pct: Decimal = ZERO,
        liquidation_distance_pct: Decimal = Decimal("25"),
        macro_event_imminent: bool = False,
        base_position_qty: Decimal | None = None,
        deepseek_confirm_tag: str | None = None,  # 可选异步预取结果，确保核心步骤同步零阻塞
    ) -> DynamicHarvestDecision:
        val = FeeAwareNetPnlCalculator.evaluate_position(
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            mark_price=mark_price,
            leverage=leverage,
            actual_entry_fee_usdt=actual_entry_fee_usdt,
            cumulative_funding_usdt=cumulative_funding_usdt,
            entry_fee_bps=cfg.entry_fee_bps,
            exit_fee_bps=cfg.exit_fee_bps,
            estimated_slippage_bps=cfg.estimated_slippage_bps,
            breakeven_buffer_pct=cfg.breakeven_buffer_pct,
        )
        if val.quantity <= ZERO or not cfg.enabled:
            return DynamicHarvestDecision(
                action=HarvestActionType.HOLD,
                valuation=val,
                reason_zh="智能收割未启用或当前空仓",
            )

        # 更新净利高水位追踪
        if val.net_roi_pct > state.peak_net_roi_pct:
            state.peak_net_roi_pct = val.net_roi_pct
        if val.net_pnl_usdt > state.peak_net_pnl_usdt:
            state.peak_net_pnl_usdt = val.net_pnl_usdt

        # 1. 强平逼近 / 重大宏观事件 / 回撤阶梯 / ATR 波动骤增 -> 优先级最高（保护本金，不要求净正）
        if liquidation_distance_pct < cfg.liquidation_guard_distance_pct or macro_event_imminent:
            reduce_qty = (val.quantity * Decimal("0.50")).quantize(Decimal("0.0001"))
            return DynamicHarvestDecision(
                action=HarvestActionType.DERISK_REDUCE,
                quantity_to_trade=max(reduce_qty, min(val.quantity, Decimal("0.0001"))),
                valuation=val,
                classification="derisk",
                reason_zh=(
                    f"强平距离过近({liquidation_distance_pct:.1f}%)"
                    if liquidation_distance_pct < cfg.liquidation_guard_distance_pct
                    else "重大宏观事件倒计时前自动降敞口"
                ),
            )

        if cfg.drawdown_derisk_enabled and bot_drawdown_pct >= cfg.drawdown_derisk_threshold_pct:
            reduce_qty = (val.quantity * (cfg.drawdown_derisk_reduce_pct / HUNDRED)).quantize(Decimal("0.0001"))
            if reduce_qty > ZERO:
                return DynamicHarvestDecision(
                    action=HarvestActionType.DERISK_REDUCE,
                    quantity_to_trade=reduce_qty,
                    valuation=val,
                    classification="derisk",
                    reason_zh=f"净值回撤达 {bot_drawdown_pct:.2f}%，触发阶梯主动减仓 {cfg.drawdown_derisk_reduce_pct}%",
                )

        if cfg.atr_derisk_enabled and signal is not None and signal.atr_entry > ZERO:
            atr_ratio = signal.atr_current / signal.atr_entry
            if atr_ratio >= cfg.atr_spike_multiplier:
                keep_ratio = min(ONE, signal.atr_entry / signal.atr_current)
                reduce_qty = (val.quantity * (ONE - keep_ratio)).quantize(Decimal("0.0001"))
                if reduce_qty > ZERO and val.net_pnl_usdt < ZERO:
                    # 波动率骤增优先收缩风险敞口
                    return DynamicHarvestDecision(
                        action=HarvestActionType.DERISK_REDUCE,
                        quantity_to_trade=reduce_qty,
                        valuation=val,
                        classification="derisk",
                        reason_zh=f"标的实际波动(ATR)飙升至开仓基准 {atr_ratio:.2f}x，按反比缩仓控险",
                    )

        # 2. 模式 C · 时间衰减逃生（支持微薄净利撤退或负费率流血退出）
        if cfg.time_decay_enabled and state.opened_at_ts_ms is not None and now_ts_ms > state.opened_at_ts_ms:
            held_hours = Decimal(now_ts_ms - state.opened_at_ts_ms) / Decimal("3600000")
            funding_bleeding = cfg.negative_funding_bleed_exit and (cumulative_funding_usdt < ZERO)
            if held_hours >= cfg.max_sideways_hours and (
                val.net_roi_pct <= cfg.sideways_min_net_pct or funding_bleeding
            ):
                return DynamicHarvestDecision(
                    action=HarvestActionType.TIME_DECAY_EXIT,
                    quantity_to_trade=val.quantity,
                    valuation=val,
                    classification="sideways_decay",
                    reason_zh=(
                        f"持仓已满 {held_hours:.1f}h 仍横盘或资金费持续流血({cumulative_funding_usdt:.2f}U)，"
                        f"当前扣费净利 {val.net_pnl_usdt:.2f}U，触发时间衰减撤退释放资金"
                    ),
                )

        # 3. 硬红线：禁止在扣完手续费与预估滑点后仍亏钱时以"止盈/收割"名义平仓！
        if not val.is_net_profitable:
            # 但检查：若曾触发阶梯盈利保护且此时未触及，保持观望；若试图止盈则拦截
            if val.gross_unrealized_pnl_usdt > ZERO:
                return DynamicHarvestDecision(
                    action=HarvestActionType.BLOCKED_NET_NEGATIVE,
                    valuation=val,
                    classification="cost_guard",
                    reason_zh=(
                        f"拦截假盈利跑路：表面浮盈 +{val.gross_unrealized_pnl_usdt:.4f}U，但扣完双边手续费与滑点后"
                        f"实际净亏 {val.net_pnl_usdt:.4f}U，需等涨过真实保本价 {val.true_breakeven_price}"
                    ),
                )
            return DynamicHarvestDecision(
                action=HarvestActionType.HOLD,
                valuation=val,
                reason_zh="当前扣费后处于浮亏状态，严禁亏损加仓，交由硬止损与风控网关守护",
            )

        # --- 以下所有收割/止盈/保本加仓操作均严格保证 val.is_net_profitable == True ---

        # 4. 模式 B · 脉冲波动自适应型（先于普通追踪检查假突破 vs 真趋势）
        eff_trailing_pct = cfg.trailing_drawdown_pct
        if cfg.harvest_mode == HarvestMode.PULSE_ADAPTIVE and signal is not None:
            is_pulse, pulse_reason = cls._is_pulse_exhaustion(side, cfg, signal)
            if deepseek_confirm_tag == "pulse_exhaustion":
                is_pulse = True
                pulse_reason = f"{pulse_reason}（DeepSeek 轻确认脉冲衰竭）" if pulse_reason else "DeepSeek 确认脉冲衰竭"
            if is_pulse and val.net_roi_pct >= cfg.pulse_min_net_harvest_pct:
                harvest_qty = (
                    val.quantity
                    if cfg.pulse_fast_close_ratio_pct >= Decimal("99")
                    else (val.quantity * (cfg.pulse_fast_close_ratio_pct / HUNDRED)).quantize(Decimal("0.0001"))
                )
                state.breakeven_stop_active = True
                state.active_stop_loss_price = val.protected_breakeven_price
                return DynamicHarvestDecision(
                    action=(
                        HarvestActionType.FULL_HARVEST
                        if harvest_qty >= val.quantity
                        else HarvestActionType.PARTIAL_HARVEST
                    ),
                    quantity_to_trade=min(val.quantity, harvest_qty),
                    new_stop_loss_price=val.protected_breakeven_price,
                    valuation=val,
                    classification="pulse_exhaustion",
                    reason_zh=(
                        f"识别短暂脉冲诱多/诱空（{pulse_reason}），当前扣费净盈利 +{val.net_pnl_usdt:.2f}U"
                        f"({val.net_roi_pct:+.2f}%)，快速落袋 {cfg.pulse_fast_close_ratio_pct}% 并上移保本"
                    ),
                )
            if cls._is_true_trend(cfg, signal) or deepseek_confirm_tag == "true_trend":
                eff_trailing_pct = (cfg.trailing_drawdown_pct * cfg.trend_trailing_widening_mult).quantize(
                    Decimal("0.01")
                )

        # 趋势拿住型：默认放宽追踪空间
        if cfg.harvest_mode == HarvestMode.TREND_HOLD:
            eff_trailing_pct = (cfg.trailing_drawdown_pct * cfg.trend_trailing_widening_mult).quantize(
                Decimal("0.01")
            )

        # 5. 模式 A（及 B/C）阶梯分批止盈 + 移动追踪保本
        if cfg.harvest_mode in (HarvestMode.STEADY_HARVEST, HarvestMode.PULSE_ADAPTIVE):
            for idx, rung in enumerate(cfg.harvest_ladder):
                if idx in state.triggered_ladder_indices:
                    continue
                if val.net_roi_pct >= rung.trigger_net_pct:
                    state.triggered_ladder_indices.add(idx)
                    close_qty = (val.quantity * (rung.close_ratio_pct / HUNDRED)).quantize(Decimal("0.0001"))
                    new_sl = val.protected_breakeven_price if rung.move_sl_to_breakeven else None
                    if new_sl is not None:
                        state.breakeven_stop_active = True
                        state.active_stop_loss_price = new_sl
                    return DynamicHarvestDecision(
                        action=HarvestActionType.PARTIAL_HARVEST,
                        quantity_to_trade=min(val.quantity, close_qty),
                        new_stop_loss_price=new_sl,
                        effective_trailing_pct=eff_trailing_pct,
                        valuation=val,
                        classification="ladder",
                        reason_zh=(
                            f"第 {idx + 1} 档分批落袋触发：扣费净收益达 +{val.net_roi_pct:.2f}%（≥{rung.trigger_net_pct}%），"
                            f"平仓 {rung.close_ratio_pct}% 锁定 +{val.net_pnl_usdt:.2f}U，剩余仓位止损上移至真实保本价 {val.protected_breakeven_price}"
                        ),
                    )

        # 6. 最高净盈利追踪回撤（Trailing Net-Harvest Exit）
        min_arm_pct = Decimal("0.8")
        if state.peak_net_roi_pct >= min_arm_pct:
            pullback = state.peak_net_roi_pct - val.net_roi_pct
            if pullback >= eff_trailing_pct and val.is_net_profitable:
                return DynamicHarvestDecision(
                    action=HarvestActionType.FULL_HARVEST,
                    quantity_to_trade=val.quantity,
                    effective_trailing_pct=eff_trailing_pct,
                    valuation=val,
                    classification="trailing_harvest",
                    reason_zh=(
                        f"移动追踪止盈触发：净盈利自最高 +{state.peak_net_roi_pct:.2f}% 回撤 {pullback:.2f}%（≥{eff_trailing_pct}%），"
                        f"全平兑现扣费净利 +{val.net_pnl_usdt:.2f}U"
                    ),
                )

        # 7. 净盈利未达阶梯但够保本门槛 -> 先把止损推至真实保本价，再判断是否满足严格浮盈金字塔加仓
        breakeven_arm = cfg.breakeven_buffer_pct * Decimal("6") + Decimal("0.5")
        if not state.breakeven_stop_active and val.net_roi_pct >= breakeven_arm:
            state.breakeven_stop_active = True
            state.active_stop_loss_price = val.protected_breakeven_price
            return DynamicHarvestDecision(
                action=HarvestActionType.MOVE_STOP_TO_BREAKEVEN,
                new_stop_loss_price=val.protected_breakeven_price,
                effective_trailing_pct=eff_trailing_pct,
                valuation=val,
                classification="breakeven_protect",
                reason_zh=f"净盈利已覆盖双边费用缓冲，止损保护已上移至真实保本价 {val.protected_breakeven_price}",
            )

        if (
            cfg.pyramid_enabled
            and state.breakeven_stop_active
            and state.active_stop_loss_price is not None
            and state.pyramid_layers_added < len(cfg.pyramid_layer_ratios)
        ):
            risk_basis = state.initial_risk_usdt if state.initial_risk_usdt > ZERO else (val.entry_price * val.quantity * Decimal("0.02"))
            r_multiple = val.net_pnl_usdt / max(risk_basis, Decimal("0.01"))
            if r_multiple >= cfg.pyramid_min_net_r:
                base_q = base_position_qty if (base_position_qty and base_position_qty > ZERO) else val.quantity
                ratio = cfg.pyramid_layer_ratios[state.pyramid_layers_added]
                add_qty = (base_q * ratio).quantize(Decimal("0.0001"))
                if add_qty > ZERO:
                    # 加仓后重新估算合仓均价及新的真实保本价，确保最坏情况不亏
                    new_total_qty = val.quantity + add_qty
                    combined_entry = ((val.entry_price * val.quantity) + (mark_price * add_qty)) / new_total_qty
                    combined_val = FeeAwareNetPnlCalculator.evaluate_position(
                        side=side,
                        quantity=new_total_qty,
                        entry_price=combined_entry,
                        mark_price=mark_price,
                        leverage=leverage,
                        cumulative_funding_usdt=cumulative_funding_usdt,
                        entry_fee_bps=cfg.entry_fee_bps,
                        exit_fee_bps=cfg.exit_fee_bps,
                        estimated_slippage_bps=cfg.estimated_slippage_bps,
                        breakeven_buffer_pct=cfg.breakeven_buffer_pct,
                    )
                    state.pyramid_layers_added += 1
                    state.active_stop_loss_price = combined_val.protected_breakeven_price
                    return DynamicHarvestDecision(
                        action=HarvestActionType.PYRAMID_ADD,
                        quantity_to_trade=add_qty,
                        new_stop_loss_price=combined_val.protected_breakeven_price,
                        effective_trailing_pct=eff_trailing_pct,
                        valuation=combined_val,
                        classification="pyramid",
                        reason_zh=(
                            f"第 {state.pyramid_layers_added} 次受保护浮盈金字塔加仓（盈利 {r_multiple:.2f}R ≥ {cfg.pyramid_min_net_r}R）："
                            f"递减加仓 {add_qty}（比例 {ratio * HUNDRED:.0f}%），合仓后新真实保本止损同步上移至 {combined_val.protected_breakeven_price}"
                        ),
                        metadata={
                            "is_pyramid_add": True,
                            "breakeven_protected": True,
                            "net_pnl_usdt": format(val.net_pnl_usdt, "f"),
                        },
                    )

        return DynamicHarvestDecision(
            action=HarvestActionType.HOLD,
            effective_trailing_pct=eff_trailing_pct,
            valuation=val,
            classification="true_trend" if (signal and cls._is_true_trend(cfg, signal)) else "profit_running",
            reason_zh=(
                f"真趋势放宽追踪({eff_trailing_pct}%)拿住利润"
                if (cfg.harvest_mode == HarvestMode.PULSE_ADAPTIVE and signal and cls._is_true_trend(cfg, signal))
                else f"盈利持有中：表面 +{val.gross_unrealized_pnl_usdt:.2f}U，扣费净落袋预估 +{val.net_pnl_usdt:.2f}U"
            ),
        )
