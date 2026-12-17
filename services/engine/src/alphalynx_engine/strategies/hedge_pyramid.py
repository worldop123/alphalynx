"""双向对锁试探 + 突破动态加杠杆滚仓 + 手续费包本自动收割策略（hedge_breakout_pyramid）。

设计原理：
1. 在高流动性关联双标的（或震荡突破组）上同时建立小仓位对锁多空探路腿，严控初始回撤风险。
2. 优先使用 Post-Only Maker 挂单压低建仓手续费（约 2bps），并实时累计每笔真实成交手续费与双腿预估平仓手续费。
3. 当单边出现有效突破盈利且回撤拖累可控时，自动快速拉高胜腿动态杠杆（4x -> 10x~15x）并利用释放出的可用保证金金字塔加仓；
4. 严格校验“盈利腿浮盈 - 对向腿浮亏 - 全部开平双边手续费 > 目标锁定门槛”：
   - 达标后可先平掉逆势亏损腿或架设全自动净收益移动保本盾；
   - 当加杠杆顺势腿推升合并净盈利至高盈亏比目标或触发峰值回撤止盈时，全自动双平收割落袋并开启下一轮循环。
"""

import time
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_decimal
from pydantic import BaseModel, Field

from alphalynx_engine.core.events import BarEvent, FillEvent, TickEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if value <= ZERO or step <= ZERO:
        return ZERO
    return (value // step) * step


def _effective_step(price: Decimal, base_step: Decimal) -> Decimal:
    if price < Decimal("2"):
        return max(base_step, Decimal("1"))
    if price < Decimal("25"):
        return max(base_step, Decimal("0.1"))
    return base_step


class HedgeBreakoutPyramidParams(BaseModel):
    """双向对锁突破滚仓与手续费包本收割策略参数。"""

    long_symbol: str = Field(default="SOL/USDT:USDT", description="初始多头探路腿交易对")
    short_symbol: str = Field(default="AVAX/USDT:USDT", description="初始空头探路腿交易对")
    smart_pair_direction: bool = Field(
        default=True,
        description="开仓前按近几根K线相对强弱自动分配强币做多、弱币做空",
    )
    timeframe: str = Field(default="5m", description="策略K线周期（推荐 5m / 15m）")
    probe_margin_pct: Decimal = Field(
        default=Decimal("14.0"),
        ge=Decimal("5.0"),
        le=Decimal("30.0"),
        description="初始每条探路腿保证金占总资金百分比（预留充裕余额给突破加仓）",
    )
    probe_leverage: int = Field(default=4, ge=2, le=10, description="初始对锁探路杠杆倍数")
    max_dynamic_leverage: int = Field(
        default=15, ge=5, le=20, description="盈利突破腿动态加速杠杆上限"
    )
    dynamic_leverage_enabled: bool = Field(default=True, description="是否开启盈利腿动态杠杆加速")
    pyramid_trigger_roi_pct: Decimal = Field(
        default=Decimal("0.70"),
        ge=Decimal("0.25"),
        le=Decimal("5.0"),
        description="胜腿价格涨幅达到多少%触发加杠杆浮盈加仓",
    )
    pyramid_add_margin_pct: Decimal = Field(
        default=Decimal("18.0"),
        ge=Decimal("5.0"),
        le=Decimal("40.0"),
        description="每次突破加仓使用可用保证金的百分比",
    )
    max_pyramids: int = Field(default=2, ge=1, le=4, description="单轮最多顺势金字塔加仓次数")
    maker_fee_bps: Decimal = Field(default=Decimal("2.0"), ge=Decimal("0"), description="预估 Maker 单边费率(bps)")
    taker_fee_bps: Decimal = Field(default=Decimal("5.0"), ge=Decimal("0"), description="预估 Taker 单边费率(bps)")
    fee_safety_multiplier: Decimal = Field(
        default=Decimal("1.25"), ge=Decimal("1.0"), le=Decimal("2.5"), description="手续费安全冗余系数"
    )
    use_maker_entry: bool = Field(
        default=True, description="开仓优先使用 Post-Only Maker 挂单压低双边手续费"
    )
    cut_loser_when_covered: bool = Field(
        default=True,
        description="当胜腿盈利在扣除全额手续费与平掉亏腿后已稳定净赚时，主动平掉亏腿锁死风险",
    )
    min_cover_profit_pct: Decimal = Field(
        default=Decimal("0.25"),
        ge=Decimal("0.05"),
        le=Decimal("3.0"),
        description="触发平掉亏腿并激活保本护盾所需最低净盈利占本金%",
    )
    arm_trailing_profit_pct: Decimal = Field(
        default=Decimal("0.80"),
        ge=Decimal("0.20"),
        le=Decimal("10.0"),
        description="触发移动收割保护线的净盈利占本金%",
    )
    high_profit_harvest_pct: Decimal = Field(
        default=Decimal("2.50"),
        ge=Decimal("0.50"),
        le=Decimal("25.0"),
        description="高收益直接全自动收割目标净收益率（占本金%）",
    )
    trailing_giveback_ratio: Decimal = Field(
        default=Decimal("0.28"),
        ge=Decimal("0.10"),
        le=Decimal("0.60"),
        description="峰值净盈利回吐比例达到该值时立即双平收割",
    )
    max_cycle_loss_pct: Decimal = Field(
        default=Decimal("2.20"),
        ge=Decimal("0.50"),
        le=Decimal("10.0"),
        description="震荡双边打脸最大净亏熔断阈值（占本金%）",
    )
    probe_stop_loss_pct: Decimal = Field(
        default=Decimal("3.20"),
        ge=Decimal("1.0"),
        le=Decimal("15.0"),
        description="单腿兜底硬止损%",
    )
    min_vol_bps: Decimal = Field(
        default=Decimal("6.0"), ge=Decimal("0"), description="最小单K波动阈值(bps)，过滤无波动死盘节省手续费"
    )
    cooldown_bars: int = Field(default=1, ge=0, le=12, description="一轮收割完成后等待冷却K线数")
    max_stagnant_bars: int = Field(default=18, ge=4, le=96, description="长时间横盘无突破最大持仓K线数")
    qty_step: Decimal = Field(default=Decimal("0.01"), gt=ZERO)


class HedgeBreakoutPyramidStrategy(BaseStrategy[HedgeBreakoutPyramidParams]):
    """双向对锁试探 + 盈利腿动态加杠杆滚仓 + 手续费包本收割策略。"""

    params_model = HedgeBreakoutPyramidParams
    metadata = StrategyMetadata(
        key="hedge_breakout_pyramid",
        name="双向对锁突破滚仓（动态杠杆收割）",
        category="trend",
        supported_markets=(MarketType.LINEAR_PERP,),
        risk_level="high",
        min_capital_usdt=Decimal("10"),
        suitable_regimes=("trending", "high_volatility", "all"),
        description=(
            "同时开立低倍多空对锁探路腿，出现有效单边突破且覆盖手续费后，"
            "自动拉高胜腿动态杠杆（最高15x）浮盈加码，达到高净利后自动平仓收割并循环。"
        ),
        allowed_trading_modes=(
            TradingMode.AI_MANAGED,
            TradingMode.AGGRESSIVE,
            TradingMode.BALANCED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "1. 小仓低杠杆（默认4x）在关联稳定波动币对建立一多一空双腿探路，优先 Post-Only Maker 降手续费；\n"
            "2. 实时计算【胜腿浮盈 - 亏腿浮亏 - 已付+预估平仓双边手续费】净收益，杜绝亏损收割；\n"
            "3. 一旦某腿突破走强，快速将胜腿动态杠杆推高至 8x~15x 释放可用保证金金字塔加仓，并在覆盖成本后平掉逆势腿；\n"
            "4. 当净盈利达到高收益目标或峰值回撤保护线时，全自动收割并重置进入下一轮。"
        ),
        applicable_market_zh="适合高流动性永续合约（如 SOL/AVAX、DOGE/SUI、BTC/ETH），单边波动行情收益弹性显著。",
        risk_warning_zh="反复窄幅来回假突破（震荡双杀）仍会产生手续费与止损损耗，系统内置低波动过滤与最大周期止损。",
        capital_advice_zh="建议 ≥ 10 USDT（每腿低杠杆试探 + 预留 70% 保证金用于突破加仓）。",
    )

    def __init__(self, params: HedgeBreakoutPyramidParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._bar_count: dict[str, int] = {}
        self._latest_px: dict[str, Decimal] = {}
        self._active_long_sym: str = self.params.long_symbol
        self._active_short_sym: str = self.params.short_symbol
        self._pyramid_count: int = 0
        self._cycle_fees_usdt: Decimal = ZERO
        self._cycle_realized_usdt: Decimal = ZERO
        self._cycle_bars: int = 0
        self._peak_net_pnl_usdt: Decimal = ZERO
        self._trailing_armed: bool = False
        self._cooldown_until_bar: int = -1
        self._pending_close_until: dict[str, float] = {}
        self._pending_entry_until: float = 0.0
        self._last_entry_bar_ts_ms: int = 0
        self._stats: dict[str, Any] = {
            "cycles_completed": 0,
            "cycles_profitable": 0,
            "total_net_harvest_usdt": 0.0,
            "total_fees_usdt": 0.0,
            "last_leverage_used": int(self.params.probe_leverage),
            "last_thought_zh": "等待双腿行情初始化后择机建仓对锁。",
        }
        # 让 BotRunner 自动将策略每轮思考与净利诊断写入 bot_logs
        self._reflection = self._stats

    def _pair_symbols(self) -> tuple[str, str]:
        return self._active_long_sym, self._active_short_sym

    def _open_cycle_legs(self) -> dict[str, Decimal]:
        now_s = time.monotonic()
        out: dict[str, Decimal] = {}
        for s in {self.params.long_symbol, self.params.short_symbol, self._active_long_sym, self._active_short_sym}:
            q = self.ctx.get_position(s)
            if q == ZERO:
                self._pending_close_until.pop(s, None)
            elif self._pending_close_until.get(s, 0.0) <= now_s:
                out[s] = q
        return out

    def _mark_px(self, symbol: str) -> Decimal:
        px = self._latest_px.get(symbol, ZERO)
        if px <= ZERO and hasattr(self.ctx, "get_mark_price"):
            px = self.ctx.get_mark_price(symbol)
        if px <= ZERO:
            px = self.ctx.get_avg_entry_price(symbol)
        return px

    def _fee_rate_bps(self, *, is_maker: bool) -> Decimal:
        bps = self.params.maker_fee_bps if is_maker else self.params.taker_fee_bps
        return bps / Decimal("10000")

    def _compute_net_cycle_metrics(self) -> dict[str, Decimal | str | None]:
        legs = self._open_cycle_legs()
        gross_upnl = ZERO
        total_notional = ZERO
        win_sym: str | None = None
        win_upnl = ZERO
        win_roi = ZERO
        lose_sym: str | None = None
        lose_upnl = ZERO

        for sym, qty in legs.items():
            px = self._mark_px(sym)
            entry = self.ctx.get_avg_entry_price(sym)
            if px <= ZERO or entry <= ZERO:
                continue
            notional = abs(qty) * px
            total_notional += notional
            upnl = (px - entry) * qty
            gross_upnl += upnl
            roi = ((px - entry) / entry) if qty > ZERO else ((entry - px) / entry)
            if upnl > win_upnl:
                win_upnl = upnl
                win_sym = sym
                win_roi = roi
            if upnl < lose_upnl:
                lose_upnl = upnl
                lose_sym = sym

        # 预估当前全部未平仓腿一键平仓所需手续费（含安全冗余系数）
        est_exit_fees = (
            total_notional
            * self._fee_rate_bps(is_maker=False)
            * self.params.fee_safety_multiplier
        )
        # 若 on_fill 尚未回传或影子同步延迟，按每腿建仓名义保底估入建仓手续费，绝不低估费用
        est_entry_floor = (
            total_notional
            * self._fee_rate_bps(is_maker=self.params.use_maker_entry)
            * (ONE if self._cycle_fees_usdt == ZERO else ZERO)
        )
        total_fee_burden = self._cycle_fees_usdt + est_entry_floor + est_exit_fees
        net_after_fees = gross_upnl + self._cycle_realized_usdt - total_fee_burden
        return {
            "gross_upnl": gross_upnl,
            "total_notional": total_notional,
            "fee_burden": total_fee_burden,
            "net_after_fees": net_after_fees,
            "win_sym": win_sym,
            "win_upnl": win_upnl,
            "win_roi": win_roi,
            "lose_sym": lose_sym,
            "lose_upnl": lose_upnl,
        }

    def _compute_dynamic_win_leverage(self, *, win_roi: Decimal, vol_bps: Decimal) -> int:
        if not self.params.dynamic_leverage_enabled:
            return int(self.params.probe_leverage)
        base = float(self.params.probe_leverage)
        roi_pct = float(win_roi) * 100.0
        vol = float(vol_bps)
        # 盈利腿势头越强、盘口波动可控，杠杆加速越快；高剧烈波动适当约束防插针强平
        lev = base + 4.0
        if roi_pct >= float(self.params.pyramid_trigger_roi_pct) * 2.0:
            lev += 5.0
        elif roi_pct >= float(self.params.pyramid_trigger_roi_pct):
            lev += 3.0
        if vol >= 90.0:
            lev -= 3.0
        elif vol <= 35.0:
            lev += 2.0
        clamped = max(int(self.params.probe_leverage) + 1, min(int(self.params.max_dynamic_leverage), int(round(lev))))
        return clamped

    async def _harvest_all(self, reason: str, net_est: Decimal) -> None:
        legs = self._open_cycle_legs()
        now_s = time.monotonic()
        self._stats["cycles_completed"] = int(self._stats.get("cycles_completed", 0)) + 1
        if net_est > ZERO:
            self._stats["cycles_profitable"] = int(self._stats.get("cycles_profitable", 0)) + 1
        self._stats["total_net_harvest_usdt"] = float(self._stats.get("total_net_harvest_usdt", 0.0)) + float(net_est)
        self._stats["last_thought_zh"] = f"{reason}（扣除全额手续费后预估净收益 {float(net_est):+.4f} U），等待下一轮"
        max_bar = max(self._bar_count.values(), default=0)
        self._cooldown_until_bar = max_bar + self.params.cooldown_bars
        self._pyramid_count = 0
        self._cycle_fees_usdt = ZERO
        self._cycle_realized_usdt = ZERO
        self._cycle_bars = 0
        self._peak_net_pnl_usdt = ZERO
        self._trailing_armed = False
        self._pending_entry_until = 0.0
        for sym in list(legs.keys()):
            self._pending_close_until[sym] = now_s + 20.0
            await self.ctx.close_position(sym)

    def _entry_order_type(self) -> OrderType:
        return OrderType.POST_ONLY if self.params.use_maker_entry else OrderType.MARKET

    def _equity_base(self) -> Decimal:
        alloc = getattr(self.ctx, "allocated_capital", ZERO)
        if not isinstance(alloc, Decimal):
            alloc = ZERO
        return max(self.ctx.equity_usdt, alloc, self.ctx.get_balance("USDT"), Decimal("1"))

    async def _manage_open_cycle(self, *, vol_bps: Decimal, allow_pyramid: bool) -> bool:
        legs = self._open_cycle_legs()
        if not legs:
            return False

        equity = self._equity_base()
        metrics = self._compute_net_cycle_metrics()
        net_pnl = metrics["net_after_fees"]
        fee_burden = metrics["fee_burden"]
        win_sym = metrics["win_sym"]
        win_roi = metrics["win_roi"]
        lose_sym = metrics["lose_sym"]
        assert isinstance(net_pnl, Decimal)
        assert isinstance(fee_burden, Decimal)
        assert isinstance(win_roi, Decimal)

        if net_pnl > self._peak_net_pnl_usdt:
            self._peak_net_pnl_usdt = net_pnl

        min_cover_u = (equity * self.params.min_cover_profit_pct) / HUNDRED
        arm_trail_u = max(min_cover_u, (equity * self.params.arm_trailing_profit_pct) / HUNDRED)
        high_harvest_u = max(arm_trail_u * Decimal("1.5"), (equity * self.params.high_profit_harvest_pct) / HUNDRED)
        max_loss_u = (equity * self.params.max_cycle_loss_pct) / HUNDRED

        # 1. 高盈利全自动收割
        if net_pnl >= high_harvest_u:
            await self._harvest_all("双腿对锁突破高收益全自动收割", net_pnl)
            return True

        # 2. 激活保本与峰值回撤锁盈护盾
        if net_pnl >= arm_trail_u:
            self._trailing_armed = True
        if self._trailing_armed and self._peak_net_pnl_usdt > ZERO:
            drawdown_from_peak = self._peak_net_pnl_usdt - net_pnl
            if (
                drawdown_from_peak >= self._peak_net_pnl_usdt * self.params.trailing_giveback_ratio
                and net_pnl >= min_cover_u
            ):
                await self._harvest_all(
                    f"触发移动锁盈收割(峰值 {float(self._peak_net_pnl_usdt):+.4f}U)",
                    net_pnl,
                )
                return True

        # 3. 震荡双杀/横盘超时风控退出
        if net_pnl <= -max_loss_u:
            await self._harvest_all("触发防震荡双杀硬止损保护", net_pnl)
            return True
        if (
            self._cycle_bars >= self.params.max_stagnant_bars
            and self._pyramid_count == 0
            and abs(net_pnl) < min_cover_u
        ):
            await self._harvest_all("长时横盘无突破主动清仓省费", net_pnl)
            return True

        # 4. 严格“先确定扣除全额手续费与平掉亏腿后稳定净赚，再平亏腿锁风险 & 动态拉高杠杆滚仓加码”
        if (
            self.params.cut_loser_when_covered
            and isinstance(lose_sym, str)
            and lose_sym != win_sym
            and lose_sym in legs
            and net_pnl >= min_cover_u
        ):
            self._trailing_armed = True
            self._pending_close_until[lose_sym] = time.monotonic() + 20.0
            await self.ctx.close_position(lose_sym)
            self._stats["last_thought_zh"] = (
                f"扣费并扣除亏腿后净盈达 {float(net_pnl):+.4f}U（已覆盖安全门槛 {float(min_cover_u):.4f}U），"
                f"先平逆势腿 {lose_sym} 锁死风险，再伺机对胜腿 {win_sym} 加杠杆滚仓"
            )

        trigger_roi = (self.params.pyramid_trigger_roi_pct / HUNDRED) * (
            ONE + Decimal("0.65") * Decimal(self._pyramid_count)
        )
        # 绝不在未确定扣费净正收益前盲目加杠杆：必须满足 net_pnl >= min_cover_u
        if (
            allow_pyramid
            and isinstance(win_sym, str)
            and win_roi >= trigger_roi
            and self._pyramid_count < self.params.max_pyramids
            and net_pnl >= min_cover_u
        ):
            win_px = self._mark_px(win_sym)
            win_pos = legs.get(win_sym, ZERO)
            if win_px > ZERO and win_pos != ZERO:
                dyn_lev = self._compute_dynamic_win_leverage(win_roi=win_roi, vol_bps=vol_bps)
                total_notional = metrics["total_notional"]
                assert isinstance(total_notional, Decimal)
                est_used_margin = total_notional / Decimal(max(1, dyn_lev))
                free_margin = max(ZERO, equity - est_used_margin)
                add_margin = min(
                    free_margin * Decimal("0.85"),
                    (equity * self.params.pyramid_add_margin_pct) / HUNDRED,
                )
                add_notional = add_margin * Decimal(dyn_lev)
                step = _effective_step(win_px, self.params.qty_step)
                add_qty = _step_down(add_notional / win_px, step)
                if add_qty > ZERO:
                    add_side = OrderSide.BUY if win_pos > ZERO else OrderSide.SELL
                    sl_ratio = self.params.probe_stop_loss_pct / HUNDRED
                    sl_px = (
                        win_px * (ONE - sl_ratio)
                        if add_side == OrderSide.BUY
                        else win_px * (ONE + sl_ratio)
                    )
                    self._trailing_armed = True
                    self._pyramid_count += 1
                    self._stats["last_leverage_used"] = dyn_lev
                    self._stats["last_thought_zh"] = (
                        f"已确认扣费净盈 +{float(net_pnl):.4f}U（胜腿 +{float(win_roi)*100:.2f}%），"
                        f"动态杠杆跃升至 {dyn_lev}x 浮盈加仓 #{self._pyramid_count}"
                    )
                    await self.ctx.submit_order(
                        symbol=win_sym,
                        side=add_side,
                        order_type=OrderType.LIMIT,
                        quantity=add_qty,
                        price=win_px,
                        reference_price=win_px,
                        stop_loss_price=sl_px,
                        leverage=Decimal(dyn_lev),
                        metadata={
                            "hedge_action": "pyramid_win_leg",
                            "dynamic_leverage": str(dyn_lev),
                            "net_after_fees": str(net_pnl),
                        },
                    )
                    return True

        self._stats["last_thought_zh"] = (
            f"持仓监控中 · 胜腿 {win_sym or '-'} (+{float(win_roi)*100:.2f}%) · "
            f"预估扣费({float(fee_burden):.4f}U)后净盈亏 {float(net_pnl):+.4f}U / 峰值 {float(self._peak_net_pnl_usdt):+.4f}U"
        )
        return False

    async def on_tick(self, event: TickEvent) -> None:
        if event.last > ZERO:
            self._latest_px[event.symbol] = event.last
        if self._open_cycle_legs():
            await self._manage_open_cycle(vol_bps=Decimal("20"), allow_pyramid=False)

    async def on_bar(self, event: BarEvent) -> None:
        if not event.is_closed or event.close <= ZERO:
            return
        self._latest_px[event.symbol] = event.close
        bar_idx = self._bar_count.get(event.symbol, 0) + 1
        self._bar_count[event.symbol] = bar_idx

        tf = str(self.ctx.get_auxiliary_data("smart_timeframe") or self.params.timeframe)
        klines = self.ctx.get_klines(event.symbol, limit=30, timeframe=tf)
        if not klines:
            klines = self.ctx.get_klines(event.symbol, limit=30)
        vol_bps = ZERO
        if event.close > ZERO and event.high >= event.low:
            vol_bps = ((event.high - event.low) / event.close) * Decimal("10000")

        open_legs = self._open_cycle_legs()
        if open_legs:
            # 仅按主腿或任一有数据腿统计每轮K线进度（避免双腿重复计数）
            if event.symbol == self._active_long_sym or len(open_legs) == 1:
                self._cycle_bars += 1
            await self._manage_open_cycle(vol_bps=vol_bps, allow_pyramid=True)
            return

        # 空仓阶段：确认双边币对均有最新报价与K线、波动率高于最低门槛、无在途未成交挂单且不在冷却期
        max_bar = max(self._bar_count.values(), default=bar_idx)
        if max_bar <= self._cooldown_until_bar:
            return
        now_mono = time.monotonic()
        if now_mono < self._pending_entry_until or (
            self._last_entry_bar_ts_ms > 0 and event.open_time_ms == self._last_entry_bar_ts_ms
        ):
            return
        sym_a = self.params.long_symbol
        sym_b = self.params.short_symbol
        if sym_a == sym_b:
            sym_b = "AVAX/USDT:USDT" if sym_a != "AVAX/USDT:USDT" else "SOL/USDT:USDT"
        px_a = self._mark_px(sym_a)
        px_b = self._mark_px(sym_b)
        if px_a <= ZERO or px_b <= ZERO:
            self._stats["last_thought_zh"] = f"等待双腿 {sym_a} 与 {sym_b} 行情同步就绪..."
            return
        if vol_bps < self.params.min_vol_bps:
            self._stats["last_thought_zh"] = f"当前盘口波动仅 {float(vol_bps):.1f}bps < {self.params.min_vol_bps}bps，静默避开低波磨损"
            return

        # 自动强弱分边：近几根上涨更强做多，相对更弱做空
        chosen_long, chosen_short = sym_a, sym_b
        if self.params.smart_pair_direction and sym_a != sym_b:
            bars_a = self.ctx.get_klines(sym_a, limit=10, timeframe=tf) or self.ctx.get_klines(sym_a, limit=10)
            bars_b = self.ctx.get_klines(sym_b, limit=10, timeframe=tf) or self.ctx.get_klines(sym_b, limit=10)
            mom_a = (
                (bars_a[-1].close - bars_a[-4].close) / bars_a[-4].close
                if len(bars_a) >= 4 and bars_a[-4].close > ZERO
                else ZERO
            )
            mom_b = (
                (bars_b[-1].close - bars_b[-4].close) / bars_b[-4].close
                if len(bars_b) >= 4 and bars_b[-4].close > ZERO
                else ZERO
            )
            if mom_b > mom_a:
                chosen_long, chosen_short = sym_b, sym_a

        self._active_long_sym = chosen_long
        self._active_short_sym = chosen_short
        px_long = self._mark_px(chosen_long)
        px_short = self._mark_px(chosen_short)
        equity = self._equity_base()
        probe_lev = Decimal(int(self.params.probe_leverage))
        leg_notional = (equity * self.params.probe_margin_pct * probe_lev) / HUNDRED

        qty_long = _step_down(leg_notional / px_long, _effective_step(px_long, self.params.qty_step))
        qty_short = _step_down(leg_notional / px_short, _effective_step(px_short, self.params.qty_step))
        if qty_long <= ZERO or qty_short <= ZERO:
            self._stats["last_thought_zh"] = f"本金不足或下单步长取整后为0（{chosen_long}/{chosen_short}）"
            return

        self._pyramid_count = 0
        self._cycle_fees_usdt = ZERO
        self._cycle_realized_usdt = ZERO
        self._cycle_bars = 0
        self._peak_net_pnl_usdt = ZERO
        self._trailing_armed = False
        self._pending_entry_until = time.monotonic() + 150.0
        self._last_entry_bar_ts_ms = int(event.open_time_ms)
        self._stats["last_leverage_used"] = int(self.params.probe_leverage)

        sl_ratio = self.params.probe_stop_loss_pct / HUNDRED
        otype = self._entry_order_type()
        self._stats["last_thought_zh"] = (
            f"双腿低倍({self.params.probe_leverage}x)对锁探路开仓：多 {chosen_long}({qty_long}) + 空 {chosen_short}({qty_short}) · "
            f"挂单模式={otype.value}"
        )

        await self.ctx.submit_order(
            symbol=chosen_long,
            side=OrderSide.BUY,
            order_type=otype,
            quantity=qty_long,
            price=px_long,
            reference_price=px_long,
            stop_loss_price=px_long * (ONE - sl_ratio),
            leverage=probe_lev,
            metadata={"hedge_action": "probe_long", "pair_short": chosen_short},
        )
        if chosen_short != chosen_long or self.ctx.market_type == MarketType.LINEAR_PERP:
            await self.ctx.submit_order(
                symbol=chosen_short,
                side=OrderSide.SELL,
                order_type=otype,
                quantity=qty_short,
                price=px_short,
                reference_price=px_short,
                stop_loss_price=px_short * (ONE + sl_ratio),
                leverage=probe_lev,
                metadata={"hedge_action": "probe_short", "pair_long": chosen_long},
            )

    async def on_fill(self, event: FillEvent) -> None:
        self._cycle_fees_usdt += abs(event.fee)
        self._cycle_realized_usdt += event.realized_pnl
        self._stats["total_fees_usdt"] = float(self._stats.get("total_fees_usdt", 0.0)) + float(abs(event.fee))

    def save_state(self) -> dict[str, Any]:
        return {
            "active_long_sym": self._active_long_sym,
            "active_short_sym": self._active_short_sym,
            "pyramid_count": self._pyramid_count,
            "cycle_fees_usdt": str(self._cycle_fees_usdt),
            "cycle_realized_usdt": str(self._cycle_realized_usdt),
            "cycle_bars": self._cycle_bars,
            "peak_net_pnl_usdt": str(self._peak_net_pnl_usdt),
            "trailing_armed": self._trailing_armed,
            "stats": dict(self._stats),
        }

    def load_state(self, state: dict[str, Any]) -> None:
        if not isinstance(state, dict):
            return
        if state.get("active_long_sym"):
            self._active_long_sym = str(state["active_long_sym"])
        if state.get("active_short_sym"):
            self._active_short_sym = str(state["active_short_sym"])
        self._pyramid_count = int(state.get("pyramid_count") or 0)
        self._cycle_fees_usdt = to_decimal(state.get("cycle_fees_usdt", "0"))
        self._cycle_realized_usdt = to_decimal(state.get("cycle_realized_usdt", "0"))
        self._cycle_bars = int(state.get("cycle_bars") or 0)
        self._peak_net_pnl_usdt = to_decimal(state.get("peak_net_pnl_usdt", "0"))
        self._trailing_armed = bool(state.get("trailing_armed", False))
        if isinstance(state.get("stats"), dict):
            self._stats.update(state["stats"])
