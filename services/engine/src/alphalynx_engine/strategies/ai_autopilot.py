"""AlphaLynx AI 全自动智能托管交易策略（ai_autopilot_trader）。

设计目标：
- 用户仅需绑定交易所账户（或使用模拟盘/影子盘）并分配 USDT 资金，无需手动选币、调指标或盯盘；
- 本地融合 DeepSeek-MoE 8 大流派门控模型（lightquant_v2_moe.pt）与 v1 兜底模型；
- 自动感知全市场加密/美股/宏观动荡新闻态势（turbulence_score + sentiment_score）动态缩放仓位或暂停顺多；
- 严格挂载强制止损、移动止盈与 Lynx Shield 硬编码风控一票否决。
"""

from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import AccountEnvironment, MarketType, OrderSide, OrderType, TradingMode
from alphalynx_shared.types import HUNDRED, ONE, ZERO
from pydantic import BaseModel, Field

from alphalynx_engine.ai.master_playbook import get_playbook_for_market
from alphalynx_engine.core.events import BarEvent, FillEvent, TickEvent
from alphalynx_engine.core.strategy import BaseStrategy, StrategyMetadata
from alphalynx_engine.quant.lightweight_model import (
    LightQuantModel,
    extract_causal_features,
    load_or_default_model,
)
from alphalynx_engine.quant.moe_model import (
    MoEQuantRuntime,
    compute_effective_gate,
    extract_runtime_moe_features,
    load_moe_runtime_if_exists,
    passes_causal_trend_filter,
)


def _step_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return value
    return ((value // step) * step).quantize(step.normalize())


class AiAutopilotParams(BaseModel):
    """AI 全自动智能托管机器人参数（默认开箱即用，支持热更新新闻动荡态势）。"""

    base_position_pct: Decimal = Field(
        default=Decimal("22.0"),
        ge=Decimal("2.0"),
        le=Decimal("80.0"),
        description="基础单笔建仓权益占比%",
    )
    entry_prob_threshold: Decimal = Field(
        default=Decimal("0.55"),
        ge=Decimal("0.51"),
        le=Decimal("0.85"),
        description="开仓置信方向概率门槛",
    )
    min_signal_score: Decimal = Field(
        default=Decimal("10.0"),
        ge=Decimal("2.0"),
        le=Decimal("70.0"),
        description="最小信号强度分",
    )
    stop_loss_pct: Decimal = Field(
        default=Decimal("3.0"),
        ge=Decimal("0.5"),
        le=Decimal("15.0"),
        description="硬止损百分比%",
    )
    take_profit_pct: Decimal = Field(
        default=Decimal("8.5"),
        ge=Decimal("1.0"),
        le=Decimal("50.0"),
        description="目标止盈百分比%",
    )
    trailing_stop_pct: Decimal = Field(
        default=Decimal("2.5"),
        ge=Decimal("0.5"),
        le=Decimal("20.0"),
        description="浮盈回撤移动止盈百分比%",
    )
    min_hold_bars: int = Field(
        default=2,
        ge=0,
        le=24,
        description="信号反转退出前的最短持仓 K 线根数（抑制频繁换手磨手续费）",
    )
    cooldown_bars: int = Field(
        default=1,
        ge=0,
        le=12,
        description="平仓或止损后最少等待的冷却 K 线根数（防止同 K 线秒平秒反手）",
    )
    min_expected_edge_bps: Decimal = Field(
        default=Decimal("18.0"),
        ge=ZERO,
        le=Decimal("200.0"),
        description="开仓最低预期收益优势 (bps，必须显著高于双边手续费)",
    )
    allow_short: bool = Field(default=True, description="合约市场是否允许趋势转空时反手做空")
    auto_rotate_universe: bool = Field(
        default=True, description="是否结合全市场雷达评分自动轮动优选币种"
    )
    news_risk_multiplier: Decimal = Field(
        default=ONE,
        ge=Decimal("0.20"),
        le=Decimal("1.25"),
        description="由全球宏观/加密新闻动荡检测实时动态调节的仓位缩放系数",
    )
    halt_new_longs_on_news: bool = Field(
        default=False,
        description="遭遇高烈度负面新闻冲击时暂停新开多单",
    )
    news_sentiment_score: Decimal = Field(
        default=ZERO,
        ge=Decimal("-1.0"),
        le=Decimal("1.0"),
        description="最新全网加密+股市/宏观新闻平均情绪分",
    )
    online_learning: bool = Field(default=True, description="收盘自动 NLMS 增量自适应")
    self_reflection_enabled: bool = Field(
        default=True, description="是否开启闭环自我复盘反思与参数动态微调"
    )
    dynamic_harvest_enabled: bool = Field(
        default=True, description="是否由 AI 根据动能衰减与波动率动态决定收割或提前跑路"
    )
    auto_compound_enabled: bool = Field(
        default=True, description="是否启用利润智能复利：账户净值增长时自动放大开仓金额（利滚利），回撤时自动收缩"
    )
    dynamic_leverage_enabled: bool = Field(
        default=True, description="是否根据行情波动率、信号强度、连胜连亏与AI置信度实时动态调整每单杠杆倍数"
    )
    min_dynamic_leverage: Decimal = Field(
        default=Decimal("3"), ge=ONE, le=Decimal("10"), description="AI动态杠杆安全下限"
    )
    max_dynamic_leverage: Decimal = Field(
        default=Decimal("15"), ge=Decimal("2"), le=Decimal("20"), description="AI动态杠杆安全上限"
    )
    max_concurrent_positions: int = Field(
        default=3, ge=1, le=6, description="动态轮动时最多同时持有的币种数（按剩余可用保证金自动拓展新机会）"
    )
    require_deepseek_for_live: bool = Field(
        default=True,
        description="实盘是否强制由 DeepSeek 主决策（未成熟自研模型仅作特征预过滤与辅助信号）",
    )
    deepseek_min_confidence: Decimal = Field(
        default=Decimal("0.62"),
        ge=Decimal("0.50"),
        le=Decimal("0.95"),
        description="实盘 DeepSeek 主决策最低置信度门槛",
    )
    deepseek_cooldown_minutes: int = Field(
        default=15,
        ge=1,
        le=120,
        description="实盘单币种 DeepSeek 主决策最短请求间隔（分钟，避免高频烧 Token）",
    )
    use_maker_entry: bool = Field(
        default=True,
        description="实盘开仓是否优先使用 Post-Only Maker 挂单以节省约60%手续费",
    )
    qty_step: Decimal = Field(default=Decimal("0.0001"), gt=ZERO, description="下单最小步长")


class AiAutopilotTraderStrategy(BaseStrategy[AiAutopilotParams]):
    """全自动智能策略管家：本地 MoE 推理 + 雷达选币 + 新闻宏观避险 + 自动止盈止损。"""

    params_model = AiAutopilotParams
    metadata = StrategyMetadata(
        key="ai_autopilot_trader",
        name="灵犀 AI 全自动智能托管赚钱管家",
        category="ai_driven",
        supported_markets=(MarketType.SPOT, MarketType.LINEAR_PERP, MarketType.INVERSE_PERP),
        risk_level="medium",
        min_capital_usdt=Decimal("10"),
        suitable_regimes=("trending", "ranging", "high_volatility", "low_volatility"),
        allowed_trading_modes=(
            TradingMode.STEADY,
            TradingMode.BALANCED,
            TradingMode.AGGRESSIVE,
            TradingMode.EXTREME,
            TradingMode.AI_MANAGED,
            TradingMode.CUSTOM,
        ),
        principle_zh=(
            "全自动一站式托管策略：自动结合雷达高分热币轮动、DeepSeek-MoE 8 大交易流派本地模型判断趋势/震荡体制、"
            "实时消费加密与美股宏观动荡新闻自动缩仓避险，并由 Lynx Shield 强制执行硬止损与防连续亏损停机。"
        ),
        applicable_market_zh="全市场主流现货与永续合约（支持用户只充 USDT 绑定账号后全自动运转）。",
        risk_warning_zh=(
            "任何全自动模型在极端插针或流动性骤降时均可能触发止损回撤；"
            "模型权重仅在样本外防亏损闸门验证盈利且夏普优于基线后才允许更新上线。"
        ),
        capital_advice_zh="50 USDT 起即可自动运转，推荐开启 AI 智能托管模式并保持新闻动荡避险激活。",
        default_backtest_config={
            "symbols": ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"],
            "symbol": "BTC/USDT:USDT",
            "timeframe": "1h",
            "lookback_days": 90,
            "initial_capital_usdt": "10000",
            "trading_mode": "ai_managed",
            "strategy_params": AiAutopilotParams().model_dump(mode="json"),
        },
    )

    def __init__(self, params: AiAutopilotParams | dict[str, Any] | None = None) -> None:
        super().__init__(params)
        self._moe_runtime: MoEQuantRuntime | None = load_moe_runtime_if_exists()
        self._v1_model: LightQuantModel = load_or_default_model()
        self._prev_features_by_symbol: dict[str, tuple[str, Any, float, float, int]] = {}
        self._entry_features_by_symbol: dict[str, tuple[str, Any, int]] = {}
        self._hold_bars_by_symbol: dict[str, int] = {}
        self._bar_count_by_symbol: dict[str, int] = {}
        self._cooldown_until_bar: dict[str, int] = {}
        self._entry_ts_ms_by_symbol: dict[str, int] = {}
        self._hwm_by_symbol: dict[str, Decimal] = {}
        self._lwm_by_symbol: dict[str, Decimal] = {}
        self._last_pred_by_symbol: dict[str, tuple[float, float, float, str, float]] = {}
        self._last_deepseek_call_ts_by_symbol: dict[str, float] = {}
        self._pending_entry_until: dict[str, float] = {}
        self._reflection: dict[str, Any] = {
            "closed_trades": 0,
            "win_trades": 0,
            "loss_streak": 0,
            "total_realized_u": 0.0,
            "total_fees_u": 0.0,
            "prob_boost": 0.0,
            "edge_boost_bps": 0.0,
            "hold_bonus": 0,
            "size_scale": 1.0,
            "last_thought_zh": "初始化完成：等待实盘/模拟盘信号与复盘反馈。",
            "recent_notes": [],
        }

    def reload_moe_model(self) -> bool:
        """当后台自动训练晋级新 MoE 权重时热重载私有模型，保留当前持仓状态。"""
        fresh = load_moe_runtime_if_exists()
        if fresh is None:
            return False
        self._moe_runtime = fresh
        return True

    async def _check_risk_exits(self, symbol: str, price: Decimal, *, ts_ms: int = 0) -> bool:
        pos = self.ctx.get_position(symbol)
        entry = self.ctx.get_avg_entry_price(symbol)
        if pos == ZERO or entry <= ZERO or price <= ZERO:
            self._hwm_by_symbol.pop(symbol, None)
            self._lwm_by_symbol.pop(symbol, None)
            self._hold_bars_by_symbol[symbol] = 0
            return False

        opened_ms = self._entry_ts_ms_by_symbol.get(symbol, 0)
        if ts_ms > 0 and opened_ms > 0 and (ts_ms - opened_ms) < 5000:
            # 同一派发周期 5 秒内跳过常规盘口微小毛刺止损，防止刚开仓即被点差洗出
            return False

        sl_ratio = self.params.stop_loss_pct / HUNDRED
        tp_ratio = self.params.take_profit_pct / HUNDRED
        trail_ratio = self.params.trailing_stop_pct / HUNDRED
        is_live_env = (
            getattr(self._ctx, "environment", None) == AccountEnvironment.LIVE
            if self._ctx is not None
            else True
        )

        # 读取最近一次模型推断的波动率与方向概率，实现动态收割与动能衰竭提前离场
        pred_meta = self._last_pred_by_symbol.get(symbol)
        vol_est = pred_meta[4] if pred_meta is not None else 0.01
        dyn_trail = trail_ratio
        if self.params.dynamic_harvest_enabled:
            # 高波动时收紧回撤保护避免利润回吐，低波动趋势时适度给足呼吸空间
            if vol_est >= 0.025:
                dyn_trail = max(Decimal("0.008"), trail_ratio * Decimal("0.75"))
            elif vol_est <= 0.008:
                dyn_trail = min(Decimal("0.06"), trail_ratio * Decimal("1.15"))

        # 组合浮亏保护：同策略多币对同时逆风浮亏时，优先减掉亏损腿防连环触发日亏损熔断
        portfolio_upl = ZERO
        for psym, pqty in self.ctx.get_all_positions().items():
            if pqty == ZERO:
                continue
            pentry = self.ctx.get_avg_entry_price(psym)
            ptick = self.ctx.get_tick(psym)
            ppx = ptick.last if (ptick is not None and ptick.last > ZERO) else pentry
            if psym == symbol:
                ppx = price
            if pentry > ZERO and ppx > ZERO:
                portfolio_upl += (ppx - pentry) * pqty
        portfolio_dd_hit = (
            self.ctx.equity_usdt > ZERO
            and (portfolio_upl / self.ctx.equity_usdt) <= Decimal("-0.055")
        )

        if pos > ZERO:
            hwm = max(self._hwm_by_symbol.get(symbol, entry), price)
            self._hwm_by_symbol[symbol] = hwm
            ret = (price - entry) / entry
            gain_hwm = (hwm - entry) / entry
            # 宽容保本护利盾：浮盈 >= +1.10% 后回吐至 +0.35% 锁盈平仓（让利润先跑起来，不被 0.5% 噪音震出）
            breakeven_shield = (
                (is_live_env and gain_hwm >= Decimal("0.011") and ret <= Decimal("0.0035"))
                or (not is_live_env and gain_hwm >= Decimal("0.012") and ret <= Decimal("0.0035"))
            )
            # 盈利 >= 2.0% 后若利润回撤超过峰值的 35%~40% 或触发移动止盈，立即落袋收割
            peak_giveback = (
                self.params.dynamic_harvest_enabled
                and gain_hwm >= Decimal("0.020")
                and ret <= gain_hwm * (Decimal("0.65") if is_live_env else Decimal("0.60"))
            )
            trail_hit = (gain_hwm >= Decimal("0.022") and price <= hwm * (ONE - dyn_trail)) or peak_giveback
            port_trim = portfolio_dd_hit and ret <= Decimal("-0.010")
            if ret <= -sl_ratio or ret >= tp_ratio or trail_hit or breakeven_shield or port_trim:
                reason_tag = (
                    "保本护利锁盈"
                    if breakeven_shield
                    else ("组合浮亏风控减仓" if port_trim else ("智能落袋收割" if ret > ZERO else "硬止损风控"))
                )
                self._reflection["last_thought_zh"] = (
                    f"{symbol} 多单触发{reason_tag}（净收益率 {float(ret)*100:+.2f}%，峰值 {float(gain_hwm)*100:+.2f}%）"
                )
                await self.ctx.close_position(symbol, urgent=True, reason=reason_tag)
                self._hwm_by_symbol.pop(symbol, None)
                self._hold_bars_by_symbol[symbol] = 0
                self._cooldown_until_bar[symbol] = (
                    self._bar_count_by_symbol.get(symbol, 0) + self.params.cooldown_bars
                )
                return True
        else:
            lwm = min(self._lwm_by_symbol.get(symbol, entry), price)
            self._lwm_by_symbol[symbol] = lwm
            ret = (entry - price) / entry
            gain_lwm = (entry - lwm) / entry
            breakeven_shield = (
                (is_live_env and gain_lwm >= Decimal("0.011") and ret <= Decimal("0.0035"))
                or (not is_live_env and gain_lwm >= Decimal("0.012") and ret <= Decimal("0.0035"))
            )
            peak_giveback = (
                self.params.dynamic_harvest_enabled
                and gain_lwm >= Decimal("0.020")
                and ret <= gain_lwm * (Decimal("0.65") if is_live_env else Decimal("0.60"))
            )
            trail_hit = (gain_lwm >= Decimal("0.022") and price >= lwm * (ONE + dyn_trail)) or peak_giveback
            port_trim = portfolio_dd_hit and ret <= Decimal("-0.010")
            if ret <= -sl_ratio or ret >= tp_ratio or trail_hit or breakeven_shield or port_trim:
                reason_tag = (
                    "保本护利锁盈"
                    if breakeven_shield
                    else ("组合浮亏风控减仓" if port_trim else ("智能落袋收割" if ret > ZERO else "硬止损风控"))
                )
                self._reflection["last_thought_zh"] = (
                    f"{symbol} 空单触发{reason_tag}（净收益率 {float(ret)*100:+.2f}%，峰值 {float(gain_lwm)*100:+.2f}%）"
                )
                await self.ctx.close_position(symbol, urgent=True, reason=reason_tag)
                self._lwm_by_symbol.pop(symbol, None)
                self._hold_bars_by_symbol[symbol] = 0
                self._cooldown_until_bar[symbol] = (
                    self._bar_count_by_symbol.get(symbol, 0) + self.params.cooldown_bars
                )
                return True
        return False

    async def on_tick(self, event: TickEvent) -> None:
        await self._check_risk_exits(event.symbol, event.last, ts_ms=event.ts_ms)

    async def _ask_deepseek_live_decision(
        self,
        *,
        ds_client: Any,
        symbol: str,
        close_px: Decimal,
        closes: list[float],
        prob_up: float,
        signal_score: float,
        expected_bps: float,
        regime: str,
        vol_cur: float,
        cur_pos: Decimal,
        cur_roi: Decimal,
        held_bars: int,
        can_short: bool,
    ) -> dict[str, Any] | None:
        """实盘主决策接口：结合自研 MoE 辅助特征请求 DeepSeek 快速模型给出 BUY/SELL/CLOSE/HOLD。"""
        now_s = time.monotonic()
        last_s = self._last_deepseek_call_ts_by_symbol.get(symbol, 0.0)
        if now_s - last_s < max(60, int(self.params.deepseek_cooldown_minutes) * 60):
            return None
        if ds_client is None or not getattr(ds_client, "is_configured", False):
            return None
        self._last_deepseek_call_ts_by_symbol[symbol] = now_s

        ret_4 = ((closes[-1] / closes[-5]) - 1.0) * 100.0 if len(closes) >= 5 and closes[-5] > 0 else 0.0
        ret_24 = ((closes[-1] / closes[-25]) - 1.0) * 100.0 if len(closes) >= 25 and closes[-25] > 0 else 0.0
        dir_sign = 1.0 if signal_score >= 0 else -1.0
        dir_edge_bps = expected_bps * dir_sign
        dir_bias = "偏多" if signal_score >= 0 else "偏空"
        atr_bps = max(vol_cur * 10000.0, abs(ret_4) * 25.0)
        mkt_name = self.ctx.market_type.value
        playbook_tip = get_playbook_for_market(mkt_name)
        prompt = (
            f"市场={mkt_name} 实盘标的={symbol} 现价={close_px} 当前可用净值={self.ctx.equity_usdt:.2f}U 杠杆={self.ctx.leverage}x "
            f"允许做空={can_short}\n"
            f"当前持仓={cur_pos} 持仓K线={held_bars} 当前浮盈率={float(cur_roi)*100:+.2f}%\n"
            f"近4根涨跌={ret_4:+.2f}% 近24根涨跌={ret_24:+.2f}% 单K波动(ATR)={atr_bps:.1f}bps ({vol_cur*100:.2f}%)\n"
            f"【自研MoE辅助信号(非主决策)】regime={regime} prob_up={prob_up:.3f} "
            f"signal_score={signal_score:+.2f}({dir_bias}) 顺向预期边际={dir_edge_bps:+.1f}bps (原始={expected_bps:+.1f}bps)\n"
            f"新闻情绪={self.params.news_sentiment_score} 仓位风控系数={self.params.news_risk_multiplier}\n"
            '请严格只输出一行JSON: {"action":"BUY|SELL|CLOSE|HOLD","confidence":0.0-1.0,"leverage":3-15,"reason_zh":"不超过25字中文理由"}'
        )
        try:
            res = await ds_client.complete_detailed(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是 AlphaLynx 实盘全自动交易主决策官，负责为小资金复利增长把关，并实时动态评估建议杠杆(leverage)。\n"
                            f"{playbook_tip}\n"
                            "决策规则：自研信号正在练级中，其中signal_score与顺向预期边际(已按做多/做空方向对齐，正值即表示该方向有利可图)。"
                            "OKX合约Maker双边手续费约4bps、Taker双边约10bps；当近4根/24根结构出现清晰顺势延续、关键突破或恐慌超跌企稳机会，"
                            "且单K波动空间(ATR)>=20bps足以覆盖手续费、可设定紧凑止损时，果断给出BUY(做多)或SELL(做空)(置信度>=0.60)；"
                            "动态杠杆(leverage 3-15)：波动温和且趋势共振极强给10-15倍放大收益，普通顺势给6-9倍，震荡或高波动收紧至3-5倍。"
                            "仅当横盘无序波动时给HOLD；持仓已有盈利且动能转弱或情绪极端时果断CLOSE收割。只返回JSON。"
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
            )
            raw = str(getattr(res, "content", "") or "").strip()
            if raw.startswith("```"):
                raw = raw.strip("`").lstrip("json").strip()
            start = raw.find("{")
            end = raw.rfind("}")
            if start >= 0 and end > start:
                parsed = json.loads(raw[start : end + 1])
                if isinstance(parsed, dict):
                    self._reflection["pending_ai_decision"] = {
                        "symbol": symbol,
                        "action": str(parsed.get("action") or "HOLD").strip().lower(),
                        "confidence": str(parsed.get("confidence") or 0),
                        "leverage": parsed.get("leverage"),
                        "reason_zh": str(parsed.get("reason_zh") or ""),
                        "signal_score": round(signal_score, 3),
                        "expected_bps": round(expected_bps, 2),
                        "prob_up": round(prob_up, 4),
                        "regime": regime,
                        "close_px": str(close_px),
                        "ret_4_pct": round(ret_4, 3),
                        "ret_24_pct": round(ret_24, 3),
                    }
                    return parsed
        except Exception as exc:
            self._reflection["last_thought_zh"] = f"实盘 DeepSeek 决策暂不可用({type(exc).__name__})，安全保持观望"
        return None

    async def on_bar(self, event: BarEvent) -> None:
        bar_idx = self._bar_count_by_symbol.get(event.symbol, 0) + 1
        self._bar_count_by_symbol[event.symbol] = bar_idx
        if await self._check_risk_exits(event.symbol, event.close):
            return

        history = self.ctx.get_klines(event.symbol, limit=120)
        if len(history) < 25:
            return

        opens = [float(b.open) for b in history]
        highs = [float(b.high) for b in history]
        lows = [float(b.low) for b in history]
        closes = [float(b.close) for b in history]
        volumes = [float(b.volume) for b in history]
        cur_close = float(event.close)

        use_moe = self._moe_runtime is not None and len(history) >= 65
        if use_moe:
            feats, vols = extract_runtime_moe_features(
                self.ctx,
                event.symbol,
                opens=opens,
                highs=highs,
                lows=lows,
                closes=closes,
                volumes=volumes,
            )
            engine_tag = "moe"
        else:
            feats, vols = extract_causal_features(
                opens=opens,
                highs=highs,
                lows=lows,
                closes=closes,
                volumes=volumes,
            )
            engine_tag = "v1"

        x_cur = feats[-1]
        vol_cur = max(float(vols[-1]), 1e-4)

        if event.is_closed and self.params.online_learning and event.symbol in self._prev_features_by_symbol:
            prev_tag, prev_x, prev_close, prev_vol, prev_ts = self._prev_features_by_symbol[event.symbol]
            if prev_close > 0 and prev_tag == engine_tag and event.open_time_ms > prev_ts:
                realized_ret = (cur_close / prev_close) - 1.0
                realized_z = realized_ret / max(prev_vol, 1e-4)
                if engine_tag == "moe" and self._moe_runtime is not None:
                    self._moe_runtime.online_update(prev_x, realized_z)
                else:
                    self._v1_model.online_update(prev_x, realized_z)

        if event.is_closed:
            self._prev_features_by_symbol[event.symbol] = (
                engine_tag,
                x_cur,
                cur_close,
                vol_cur,
                event.open_time_ms,
            )
        pred = (
            self._moe_runtime.predict(x_cur, vol_est=vol_cur)
            if use_moe and self._moe_runtime is not None
            else self._v1_model.predict(x_cur, vol_est=vol_cur)
        )

        # 新闻宏观情绪微调：正面催化温和增益，负面突发冲击则压缩信号并触发风控避险
        news_sent = float(self.params.news_sentiment_score)
        adjusted_prob_up = max(0.05, min(0.95, pred.prob_up + (news_sent * 0.03)))
        sig_abs = abs(pred.signal_score)
        self._last_pred_by_symbol[event.symbol] = (
            adjusted_prob_up,
            float(pred.signal_score),
            float(pred.expected_return_bps),
            str(pred.regime),
            vol_cur,
        )

        cur_pos = self.ctx.get_position(event.symbol)
        can_short = self.params.allow_short and self.ctx.market_type != MarketType.SPOT
        sl_ratio = self.params.stop_loss_pct / HUNDRED
        tp_ratio = self.params.take_profit_pct / HUNDRED
        refl_size_scale = Decimal(str(self._reflection.get("size_scale", 1.0)))
        eff_pct = self.params.base_position_pct * self.params.news_risk_multiplier * refl_size_scale
        if pred.regime == "high_volatility":
            eff_pct = eff_pct * Decimal("0.65")
        eff_pct = max(Decimal("2.0"), min(Decimal("90.0"), eff_pct))

        is_live_env = (
            getattr(self._ctx, "environment", None) == AccountEnvironment.LIVE
            if self._ctx is not None
            else True
        )
        is_training_env = not is_live_env
        distilled_guards = (
            dict(self._moe_runtime.report.get("distilled_guards") or {})
            if self._moe_runtime is not None and isinstance(self._moe_runtime.report, dict)
            else {}
        )
        prob_th, min_sig, min_edge_bps = compute_effective_gate(
            entry_prob_threshold=float(self.params.entry_prob_threshold),
            min_signal_score=float(self.params.min_signal_score),
            min_expected_edge_bps=float(self.params.min_expected_edge_bps),
            distilled_guards=distilled_guards,
            is_training_env=is_training_env,
        )
        if self.params.self_reflection_enabled and is_live_env:
            prob_th = min(0.75, prob_th + float(self._reflection.get("prob_boost", 0.0)))
            min_edge_bps = min(80.0, min_edge_bps + float(self._reflection.get("edge_boost_bps", 0.0)))
        eff_min_hold = (
            self.params.min_hold_bars
            if is_training_env
            else max(
                self.params.min_hold_bars,
                int(distilled_guards.get("recommended_min_hold_bars") or 0),
            )
            + (int(self._reflection.get("hold_bonus", 0)) if self.params.self_reflection_enabled else 0)
        )

        # 强负面动荡新闻告警：主动平掉逆风多仓
        if self.params.halt_new_longs_on_news and cur_pos > ZERO and adjusted_prob_up < 0.56:
            self._reflection["last_thought_zh"] = f"强负面新闻冲击，主动平仓 {event.symbol} 多单避险"
            await self.ctx.close_position(event.symbol)
            self._hold_bars_by_symbol[event.symbol] = 0
            self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
            return

        if cur_pos != ZERO:
            held = self._hold_bars_by_symbol.get(event.symbol, 0) + 1
            self._hold_bars_by_symbol[event.symbol] = held
            rev_sig = max(8.0, min_sig * 0.65)
            entry_px = self.ctx.get_avg_entry_price(event.symbol)
            cur_roi = ZERO
            if entry_px > ZERO:
                cur_roi = (
                    (event.close - entry_px) / entry_px
                    if cur_pos > ZERO
                    else (entry_px - event.close) / entry_px
                )
            self._reflection["last_thought_zh"] = (
                f"{event.symbol} 持仓跟踪中（已持 {held} 根K线，当前价差收益 {float(cur_roi)*100:+.2f}%，信号 {pred.signal_score:+.1f}）"
            )
            if held >= eff_min_hold:
                # 1. 方向反转离场
                if cur_pos > ZERO and adjusted_prob_up <= 0.44 and pred.signal_score <= -rev_sig:
                    self._reflection["last_thought_zh"] = f"{event.symbol} 多头信号转空 ({pred.signal_score:.1f})，主动平仓"
                    await self.ctx.close_position(event.symbol, urgent=True, reason="多头信号反转")
                    self._hold_bars_by_symbol[event.symbol] = 0
                    self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                    return
                elif cur_pos < ZERO and adjusted_prob_up >= 0.56 and pred.signal_score >= rev_sig:
                    self._reflection["last_thought_zh"] = f"{event.symbol} 空头信号转多 ({pred.signal_score:.1f})，主动平仓"
                    await self.ctx.close_position(event.symbol, urgent=True, reason="空头信号反转")
                    self._hold_bars_by_symbol[event.symbol] = 0
                    self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                    return
                # 2. 动态收割 / 动能衰竭（提高盈利门槛至 +0.9%，避免微利频繁换手）
                if self.params.dynamic_harvest_enabled:
                    if cur_roi >= Decimal("0.009") and (
                        (cur_pos > ZERO and pred.expected_return_bps < 3.0)
                        or (cur_pos < ZERO and pred.expected_return_bps > -3.0)
                    ):
                        self._reflection["last_thought_zh"] = (
                            f"{event.symbol} 已有净利 {float(cur_roi)*100:+.2f}% 且预期边际衰减，AI 决定落袋收割"
                        )
                        await self.ctx.close_position(event.symbol, reason="动态落袋收割")
                        self._hold_bars_by_symbol[event.symbol] = 0
                        self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                        return
                    if cur_roi <= Decimal("-0.015") and (
                        (cur_pos > ZERO and adjusted_prob_up < 0.45 and pred.signal_score < -10.0)
                        or (cur_pos < ZERO and adjusted_prob_up > 0.55 and pred.signal_score > 10.0)
                    ):
                        self._reflection["last_thought_zh"] = (
                            f"{event.symbol} 逆势浮亏 {float(cur_roi)*100:+.2f}% 且信号彻底反转，AI 提前跑路止损"
                        )
                        await self.ctx.close_position(event.symbol, urgent=True, reason="逆势止损")
                        self._hold_bars_by_symbol[event.symbol] = 0
                        self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                        return
            # 3. 实盘持仓同步咨询 DeepSeek 是否应该收割落袋（CLOSE），防 +0.3%/-0.7% 微利/噪音反复换手
            local_live_ready_pos = bool(self.ctx.get_auxiliary_data("local_moe_live_ready", False))
            if (
                is_live_env
                and (self.params.require_deepseek_for_live or not local_live_ready_pos)
                and event.is_closed
                and (
                    cur_roi >= Decimal("0.012")
                    or (held >= max(3, eff_min_hold) and cur_roi <= Decimal("-0.015"))
                )
            ):
                ds_client = self.ctx.get_auxiliary_data("deepseek_live_client")
                ds_hold_dec = await self._ask_deepseek_live_decision(
                    ds_client=ds_client,
                    symbol=event.symbol,
                    close_px=event.close,
                    closes=closes,
                    prob_up=adjusted_prob_up,
                    signal_score=float(pred.signal_score),
                    expected_bps=float(pred.expected_return_bps),
                    regime=str(pred.regime),
                    vol_cur=vol_cur,
                    cur_pos=cur_pos,
                    cur_roi=cur_roi,
                    held_bars=held,
                    can_short=can_short,
                )
                if ds_hold_dec:
                    h_act = str(ds_hold_dec.get("action") or "HOLD").strip().upper()
                    h_conf = float(ds_hold_dec.get("confidence") or 0.0)
                    h_reason = str(ds_hold_dec.get("reason_zh") or "")
                    rev_act = (cur_pos > ZERO and h_act == "SELL") or (cur_pos < ZERO and h_act == "BUY")
                    if (h_act == "CLOSE" or rev_act) and h_conf >= float(self.params.deepseek_min_confidence):
                        if cur_roi >= Decimal("0.010") or cur_roi <= Decimal("-0.015"):
                            self._reflection["last_thought_zh"] = (
                                f"{event.symbol} DeepSeek 主决策建议平仓({h_act} 置信{h_conf:.2f} 浮盈{float(cur_roi)*100:+.2f}%)：{h_reason}"
                            )
                            await self.ctx.close_position(event.symbol, urgent=(cur_roi < ZERO), reason=h_reason or "DeepSeek主动收割")
                            self._hold_bars_by_symbol[event.symbol] = 0
                            self._cooldown_until_bar[event.symbol] = bar_idx + self.params.cooldown_bars
                            return

        local_live_ready = bool(self.ctx.get_auxiliary_data("local_moe_live_ready", False))
        use_deepseek_primary = is_live_env and (
            self.params.require_deepseek_for_live or not local_live_ready
        )
        # 实盘由 DeepSeek 主决策，预过滤保留合理质量底线防止低边际信号送去频繁换手
        pre_sig = min(7.5, max(5.0, min_sig * 0.70)) if use_deepseek_primary else min_sig
        pre_edge = (
            min(9.5, max(6.0, float(self.params.min_expected_edge_bps) * 0.65))
            if use_deepseek_primary
            else min_edge_bps
        )
        pre_prob = max(0.515, prob_th - 0.03) if use_deepseek_primary else prob_th

        if cur_pos != ZERO:
            return
        if (
            self.ctx.has_open_order(event.symbol)
            or time.monotonic() < self._pending_entry_until.get(event.symbol, 0.0)
        ):
            self._reflection["last_thought_zh"] = (
                f"{event.symbol} 已有开仓挂单等待成交中，避免重复下单占用保证金。"
            )
            return
        if sig_abs < pre_sig or abs(pred.expected_return_bps) < pre_edge:
            self._reflection["last_thought_zh"] = (
                f"{event.symbol} 当前信号强度 {pred.signal_score:+.1f}（预估边际 {pred.expected_return_bps:+.1f}bps），"
                "暂未达到高质量开仓门槛，继续耐心持币观望。"
            )
            return
        if bar_idx <= self._cooldown_until_bar.get(event.symbol, -1):
            return
        # 防往返震荡磨损门禁（Kaufman Efficiency Ratio）：近12根K线净位移占总路径不足24%属典型来回拉锯盘，禁止脉冲假突破开仓
        if len(closes) >= 13:
            net_move = abs(closes[-1] - closes[-13])
            path_sum = sum(abs(closes[i] - closes[i - 1]) for i in range(len(closes) - 12, len(closes)))
            eff_ratio = (net_move / path_sum) if path_sum > 1e-12 else 0.0
            if eff_ratio < 0.24:
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} 处于横盘来回拉锯区间(方向效率 {eff_ratio:.2f} < 0.24)，主动空仓避开反复止损磨损。"
                )
                return
        # 防短线脉冲追高杀跌：近3根K线突发脉冲超过 2.2% 且占近12根总位移 >60%（或效率偏低）属脉冲末端，放行平滑稳健趋势
        if len(closes) >= 13 and closes[-4] > 0 and closes[-13] > 0:
            move_3bar = (closes[-1] - closes[-4]) / closes[-4]
            move_12bar_abs = abs((closes[-1] - closes[-13]) / closes[-13])
            spike_share = (abs(move_3bar) / move_12bar_abs) if move_12bar_abs > 1e-9 else 1.0
            is_isolated_spike = spike_share > 0.60 or (
                (abs(closes[-1] - closes[-13]) / max(1e-12, sum(abs(closes[i] - closes[i - 1]) for i in range(len(closes) - 12, len(closes))))) < 0.55
            )
            if pred.signal_score > 0 and move_3bar > 0.022 and is_isolated_spike:
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} 近3根K线突发急涨 {move_3bar*100:+.2f}%（占比 {spike_share*100:.0f}%），防脉冲追高主动等回踩。"
                )
                return
            if pred.signal_score < 0 and move_3bar < -0.022 and is_isolated_spike:
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} 近3根K线突发急跌 {move_3bar*100:+.2f}%（占比 {spike_share*100:.0f}%），防杀跌在地板空仓观望。"
                )
                return

        ds_action_override: str | None = None
        ds_conf_val: float | None = None
        ds_lev_val: int | None = None
        if use_deepseek_primary:
            if not event.is_closed:
                return
            want_dir_long = pred.signal_score >= pre_sig
            want_dir_short = can_short and pred.signal_score <= -pre_sig
            trend_ok = (
                (want_dir_long and (not local_live_ready or adjusted_prob_up >= pre_prob) and passes_causal_trend_filter(closes, is_long=True))
                or (want_dir_short and (not local_live_ready or (1.0 - adjusted_prob_up) >= pre_prob) and passes_causal_trend_filter(closes, is_long=False))
            )
            # 仅极端共识爆发(|signal| >= 75)可豁免短均线滞后，普通 35~70 脉冲必须过趋势一致性过滤
            if not trend_ok and abs(pred.signal_score) >= 75.0:
                trend_ok = want_dir_long or want_dir_short
            if not trend_ok:
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} 短线趋势过滤未放行（看涨概率 {adjusted_prob_up*100:.1f}% · 信号 {pred.signal_score:+.1f}），暂不开仓避免逆势磨损。"
                )
                return
            ds_client = self.ctx.get_auxiliary_data("deepseek_live_client")
            ds_decision = await self._ask_deepseek_live_decision(
                ds_client=ds_client,
                symbol=event.symbol,
                close_px=event.close,
                closes=closes,
                prob_up=adjusted_prob_up,
                signal_score=float(pred.signal_score),
                expected_bps=float(pred.expected_return_bps),
                regime=str(pred.regime),
                vol_cur=vol_cur,
                cur_pos=cur_pos,
                cur_roi=ZERO,
                held_bars=0,
                can_short=can_short,
            )
            if not ds_decision:
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} 信号达标({pred.signal_score:+.1f})，处于 DeepSeek 冷却期或待下根K线确认。"
                )
                return
            act = str(ds_decision.get("action") or "HOLD").strip().upper()
            conf = float(ds_decision.get("confidence") or 0.0)
            raw_ds_lev = ds_decision.get("leverage")
            if raw_ds_lev is not None:
                try:
                    ds_lev_val = int(round(float(raw_ds_lev)))
                except Exception:
                    ds_lev_val = None
            ds_conf_val = conf
            reason_zh = str(ds_decision.get("reason_zh") or "")
            if act not in {"BUY", "SELL"} or conf < float(self.params.deepseek_min_confidence):
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} DeepSeek 主决策观望({act} 置信{conf:.2f}) · 辅助分 {pred.signal_score:.1f} · {reason_zh}"
                )
                return
            if act == "SELL" and not can_short:
                return
            ds_action_override = act
            self._reflection["last_thought_zh"] = (
                f"{event.symbol} DeepSeek 主决策={act}(置信{conf:.2f}) + 辅助分({pred.signal_score:.1f})：{reason_zh}"
            )

        open_positions = {s: q for s, q in self.ctx.get_all_positions().items() if q != ZERO}
        eff_equity = self.ctx.equity_usdt
        init_cap = getattr(self.ctx, "allocated_capital", ZERO)
        if not isinstance(init_cap, Decimal) or init_cap <= ZERO:
            init_cap = ZERO
        growth_ratio = ZERO
        if self.params.auto_compound_enabled and init_cap > ZERO and eff_equity > ZERO:
            growth_ratio = (eff_equity - init_cap) / init_cap
            if growth_ratio > ZERO:
                # 利滚利智能加仓：可用净值本身已随利润增加(如 10U->20U)，再温和提升仓位利用率最高至 72%
                comp_boost = min(Decimal("1.25"), ONE + growth_ratio * Decimal("0.20"))
                eff_pct = min(Decimal("72.0"), eff_pct * comp_boost)
            elif growth_ratio < Decimal("-0.05"):
                # 回撤时保护性缩仓，防止连续磨损
                draw_scale = max(Decimal("0.70"), ONE + growth_ratio)
                eff_pct = max(Decimal("15.0"), eff_pct * draw_scale)

        occupied_slots = (
            set(open_positions.keys())
            | set(self.ctx.get_open_order_symbols())
            | {s for s, ts in self._pending_entry_until.items() if ts > time.monotonic()}
        )
        max_pos_limit = max(1, int(self.params.max_concurrent_positions))
        if len(occupied_slots) >= max_pos_limit and event.symbol not in open_positions:
            self._reflection["last_thought_zh"] = (
                f"{event.symbol} 已达最大并发持仓上限({len(occupied_slots)}/{max_pos_limit})，控制总敞口暂不新增。"
            )
            return

        if self.ctx.market_type == MarketType.SPOT:
            lev_scale = ONE
        elif self.params.dynamic_leverage_enabled:
            lev_scale = self._compute_dynamic_leverage(
                vol_cur=vol_cur,
                regime=str(pred.regime),
                signal_score=float(pred.signal_score),
                ds_conf=ds_conf_val,
                ds_lev=ds_lev_val,
                growth_ratio=growth_ratio,
            )
            if ds_action_override is not None:
                self._reflection["last_thought_zh"] = (
                    f"{self._reflection.get('last_thought_zh', '')} · 动态杠杆={lev_scale}x"
                )
        else:
            lev_scale = min(max(ONE, self.ctx.leverage), Decimal("15"))
        policy_max_lev = self.ctx.get_auxiliary_data("max_policy_leverage")
        if policy_max_lev is not None:
            try:
                cap_lev = Decimal(str(policy_max_lev))
                if cap_lev >= ONE:
                    lev_scale = min(lev_scale, cap_lev)
            except Exception:
                pass
        # 核算已持仓占用的名义敞口与保证金，只要还有剩余资金与优质机会即可自动开新仓而不死盯单仓
        used_notional = ZERO
        for pos_sym, pos_qty in open_positions.items():
            mark_px = ZERO
            if hasattr(self.ctx, "get_mark_price"):
                mark_px = self.ctx.get_mark_price(pos_sym)
            if mark_px <= ZERO:
                mark_px = self.ctx.get_avg_entry_price(pos_sym)
            if mark_px > ZERO:
                used_notional += abs(pos_qty) * mark_px
        used_margin = used_notional / max(ONE, lev_scale)
        free_margin = max(ZERO, eff_equity - used_margin)
        if open_positions and free_margin < Decimal("2.0"):
            return

        rem_slots = max(1, max_pos_limit - len(open_positions))
        slot_pct = eff_pct
        if max_pos_limit >= 2 and eff_equity <= Decimal("30"):
            # 小资金多机会均衡分仓（每单 ~34%~40% 权益保证金），既能过交易所最小额又可并开 2~3 仓
            slot_pct = min(eff_pct, Decimal("40.0"))
        alloc = (eff_equity * slot_pct * lev_scale) / HUNDRED
        max_slot_notional = (
            (free_margin * Decimal("0.90") * lev_scale)
            if rem_slots == 1
            else max(Decimal("2.0") * lev_scale, free_margin * Decimal("0.65") * lev_scale)
        )
        alloc = min(alloc, max_slot_notional)
        min_notional_floor = Decimal("1.5") if self.ctx.equity_usdt <= Decimal("30") else Decimal("5.0")
        if alloc < min_notional_floor:
            return
        qty = _step_down(alloc / event.close, self.params.qty_step)
        if qty <= ZERO:
            return

        want_long = (
            (ds_action_override == "BUY")
            if ds_action_override is not None
            else (
                adjusted_prob_up >= prob_th
                and pred.signal_score >= min_sig
                and not self.params.halt_new_longs_on_news
                and passes_causal_trend_filter(closes, is_long=True)
            )
        )
        want_short = (
            (ds_action_override == "SELL" and can_short)
            if ds_action_override is not None
            else (
                can_short
                and (1.0 - adjusted_prob_up) >= prob_th
                and pred.signal_score <= -min_sig
                and passes_causal_trend_filter(closes, is_long=False)
            )
        )
        # 同向相关性节流：同方向已有 >= 2 个持仓时减半第 3+ 仓且提高信号门槛，防止山寨共振反抽引发组合大幅回撤
        same_dir_cnt = sum(
            1
            for q in open_positions.values()
            if (want_long and q > ZERO) or (want_short and q < ZERO)
        )
        if (want_long or want_short) and same_dir_cnt >= 2:
            if ds_action_override is None and abs(pred.signal_score) < (min_sig * 1.25):
                self._reflection["last_thought_zh"] = (
                    f"{event.symbol} 已有 {same_dir_cnt} 个同向持仓，当前信号({pred.signal_score:+.1f})不足以加开关联仓位。"
                )
                return
            qty = _step_down(qty * Decimal("0.5"), self.params.qty_step)
            if qty <= ZERO:
                return

        entry_order_type = (
            OrderType.POST_ONLY
            if (self.params.use_maker_entry and self._ctx is not None)
            else OrderType.MARKET
        )
        entry_px = event.close if entry_order_type == OrderType.POST_ONLY else None
        if want_long and not self.params.halt_new_longs_on_news:
            tp_px = (event.close * (ONE + tp_ratio)).quantize(Decimal("0.0001"))
            self._hwm_by_symbol[event.symbol] = event.close
            self._hold_bars_by_symbol[event.symbol] = 0
            self._entry_ts_ms_by_symbol[event.symbol] = int(event.open_time_ms)
            self._entry_features_by_symbol[event.symbol] = (engine_tag, x_cur, 1)
            self._pending_entry_until[event.symbol] = time.monotonic() + 75.0
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.BUY,
                order_type=entry_order_type,
                quantity=qty,
                price=entry_px,
                reference_price=event.close,
                stop_loss_price=event.close * (ONE - sl_ratio),
                ai_assisted=True,
                leverage=lev_scale,
                metadata={"take_profit_price": str(tp_px), "dynamic_leverage": str(lev_scale)},
            )
        elif want_short:
            tp_px = (event.close * (ONE - tp_ratio)).quantize(Decimal("0.0001"))
            self._lwm_by_symbol[event.symbol] = event.close
            self._hold_bars_by_symbol[event.symbol] = 0
            self._entry_ts_ms_by_symbol[event.symbol] = int(event.open_time_ms)
            self._entry_features_by_symbol[event.symbol] = (engine_tag, x_cur, -1)
            self._pending_entry_until[event.symbol] = time.monotonic() + 75.0
            await self.ctx.submit_order(
                symbol=event.symbol,
                side=OrderSide.SELL,
                order_type=entry_order_type,
                quantity=qty,
                price=entry_px,
                reference_price=event.close,
                stop_loss_price=event.close * (ONE + sl_ratio),
                ai_assisted=True,
                leverage=lev_scale,
                metadata={"take_profit_price": str(tp_px), "dynamic_leverage": str(lev_scale)},
            )

    def _compute_dynamic_leverage(
        self,
        *,
        vol_cur: float,
        regime: str,
        signal_score: float,
        ds_conf: float | None,
        ds_lev: int | None,
        growth_ratio: Decimal,
    ) -> Decimal:
        """按波动率、市场体制、信号置信度、连胜/连亏与新闻情绪实时计算动态杠杆倍数。"""
        base = float(max(Decimal("5"), self.ctx.leverage))
        # 1. 波动率与行情体制自适应
        if regime == "high_volatility" or vol_cur >= 0.025:
            lev = min(base, 4.0)
        elif regime in {"trending_up", "trending_down"} and vol_cur <= 0.015:
            lev = base + 3.0
        elif vol_cur <= 0.007:
            lev = base + 2.0
        else:
            lev = base

        # 2. 信号共振与置信度加减杠杆
        sig_abs = abs(signal_score)
        conf_val = ds_conf if ds_conf is not None else 0.60
        if sig_abs >= 35.0 or conf_val >= 0.72:
            lev += 3.0
        elif sig_abs >= 20.0 or conf_val >= 0.65:
            lev += 1.0
        elif sig_abs < 10.0 and conf_val < 0.62:
            lev -= 2.0

        # 3. 自我复盘与净值复利修正（连亏降杠杆防暴走，顺风复利适度加杠杆）
        loss_streak = int(self._reflection.get("loss_streak", 0) or 0)
        if loss_streak >= 1:
            lev -= 2.0 * float(loss_streak)
        elif growth_ratio > Decimal("0.05"):
            lev += min(3.0, float(growth_ratio) * 4.0)

        if float(self.params.news_risk_multiplier) < 0.80:
            lev -= 2.0

        # 4. 融合 DeepSeek 动态建议杠杆（极端高波动下禁止盲目拉高）
        if ds_lev is not None and 2 <= ds_lev <= 20:
            if regime == "high_volatility" or vol_cur >= 0.025:
                lev = min(lev, float(ds_lev))
            else:
                lev = 0.5 * lev + 0.5 * float(ds_lev)

        min_l = float(self.params.min_dynamic_leverage)
        max_l = float(max(self.params.min_dynamic_leverage, self.params.max_dynamic_leverage))
        clamped = max(min_l, min(max_l, lev))
        return Decimal(str(max(1, int(round(clamped)))))

    async def on_fill(self, event: FillEvent) -> None:
        self._pending_entry_until.pop(event.symbol, None)
        if not self.params.self_reflection_enabled:
            return
        is_live_env = (
            getattr(self._ctx, "environment", None) == AccountEnvironment.LIVE
            if self._ctx is not None
            else True
        )
        self._reflection["total_fees_u"] = float(self._reflection.get("total_fees_u", 0.0)) + float(event.fee)
        if event.realized_pnl != ZERO:
            net_trade = float(event.realized_pnl) - float(event.fee)
            # 基于真实平仓净盈亏对入场特征执行强化学习（赚钱信号加强、亏钱信号惩罚）
            entry_snap = self._entry_features_by_symbol.pop(event.symbol, None)
            if self.params.online_learning and entry_snap is not None:
                e_tag, e_x, e_dir = entry_snap
                notional = max(1.0, float(event.price) * float(event.amount))
                net_roi_pct = (net_trade / notional) * 100.0
                reward_z = max(-2.5, min(2.5, net_roi_pct * 0.8)) * float(e_dir)
                if e_tag == "moe" and self._moe_runtime is not None:
                    self._moe_runtime.online_update(e_x, reward_z)
                else:
                    self._v1_model.online_update(e_x, reward_z)
            self._reflection["closed_trades"] = int(self._reflection.get("closed_trades", 0)) + 1
            self._reflection["total_realized_u"] = float(self._reflection.get("total_realized_u", 0.0)) + net_trade
            if net_trade > 0:
                self._reflection["win_trades"] = int(self._reflection.get("win_trades", 0)) + 1
                self._reflection["loss_streak"] = 0
                # 连续盈利后渐进恢复标准阈值与仓位系数
                self._reflection["prob_boost"] = max(0.0, float(self._reflection.get("prob_boost", 0.0)) - 0.01)
                self._reflection["edge_boost_bps"] = max(0.0, float(self._reflection.get("edge_boost_bps", 0.0)) - 2.0)
                self._reflection["size_scale"] = min(1.2, float(self._reflection.get("size_scale", 1.0)) + 0.05)
                note = f"{event.symbol} 平仓净赚 {net_trade:+.3f} U，维持纪律"
            else:
                streak = int(self._reflection.get("loss_streak", 0)) + 1
                self._reflection["loss_streak"] = streak
                if is_live_env:
                    # 实盘亏损时提高入场门槛、延长最低持仓、收缩单笔仓位
                    self._reflection["prob_boost"] = min(0.08, float(self._reflection.get("prob_boost", 0.0)) + 0.015)
                    self._reflection["edge_boost_bps"] = min(20.0, float(self._reflection.get("edge_boost_bps", 0.0)) + 4.0)
                    self._reflection["hold_bonus"] = min(3, int(self._reflection.get("hold_bonus", 0)) + 1)
                    self._reflection["size_scale"] = max(0.65, float(self._reflection.get("size_scale", 1.0)) * 0.88)
                    note = (
                        f"{event.symbol} 平仓净亏 {net_trade:+.3f} U（连亏 {streak} 次），"
                        f"自动提高入场置信 +{self._reflection['prob_boost']:.3f} / 边际 +{self._reflection['edge_boost_bps']:.0f}bps"
                    )
                else:
                    # 模拟盘继续保持积极仓位样本采集，仅记录亏损复盘用于模型微调
                    note = f"{event.symbol} 模拟盘平仓样本 {net_trade:+.3f} U，已计入模型训练样本"
            notes = list(self._reflection.get("recent_notes") or [])
            notes.append(note)
            self._reflection["recent_notes"] = notes[-10:]
            self._reflection["last_thought_zh"] = note

    def save_state(self) -> dict[str, Any]:
        return {
            "online_updates": (
                self._moe_runtime.online_updates
                if self._moe_runtime is not None
                else self._v1_model.online_updates
            ),
            "news_risk_multiplier": str(self.params.news_risk_multiplier),
            "halt_new_longs_on_news": self.params.halt_new_longs_on_news,
            "self_reflection": dict(self._reflection),
            "hold_bars_by_symbol": dict(self._hold_bars_by_symbol),
            "hwm_by_symbol": {k: str(v) for k, v in self._hwm_by_symbol.items()},
            "lwm_by_symbol": {k: str(v) for k, v in self._lwm_by_symbol.items()},
        }

    def load_state(self, state: dict[str, Any]) -> None:
        if not isinstance(state, dict):
            return
        if isinstance(state.get("self_reflection"), dict):
            self._reflection.update(state["self_reflection"])
        if isinstance(state.get("hold_bars_by_symbol"), dict):
            for k, v in state["hold_bars_by_symbol"].items():
                try:
                    self._hold_bars_by_symbol[str(k)] = int(v)
                except Exception:
                    pass
        if isinstance(state.get("hwm_by_symbol"), dict):
            for k, v in state["hwm_by_symbol"].items():
                try:
                    self._hwm_by_symbol[str(k)] = Decimal(str(v))
                except Exception:
                    pass
        if isinstance(state.get("lwm_by_symbol"), dict):
            for k, v in state["lwm_by_symbol"].items():
                try:
                    self._lwm_by_symbol[str(k)] = Decimal(str(v))
                except Exception:
                    pass
