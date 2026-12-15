"""AI 进阶应用套件：早晚报生成器、30 日手动交易 AI 教练、账户风险体检、可视化积木策略编译器。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import ZERO, utc_now

_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class BriefingDigest:
    """AI 早报/晚报结构化输出。"""

    period: str  # "morning" | "evening"
    summary_md: str
    radar_highlights: list[dict[str, Any]]
    personal_perf: dict[str, Any]
    channels: list[str]


class AiBriefingGenerator:
    """AI 早报/晚报生成服务（汇总大盘、雷达高分机会与个人账户收益）。"""

    @staticmethod
    def generate(
        *,
        period: str,
        market_regime: str,
        btc_price: Decimal,
        btc_24h_pct: Decimal,
        radar_top: list[dict[str, Any]],
        equity_usdt: Decimal,
        daily_pnl_usdt: Decimal,
        active_bots: int,
    ) -> BriefingDigest:
        title = (
            "早安市场洞察 (Morning Briefing)"
            if period == "morning"
            else "晚间交易复盘 (Evening Briefing)"
        )
        top_lines = "\n".join(
            f"- **{r.get('symbol')}** ({r.get('opportunity_type')}, "
            f"评分 {r.get('score')}): {r.get('ai_summary', '')}"
            for r in radar_top[:5]
        )
        if not top_lines:
            top_lines = "- 暂无高分异动信号，保持稳健观察。"
        md = (
            f"### AlphaLynx · {title}\n"
            f"- **大盘状态**: `{market_regime}` | BTC `${btc_price}` (`{btc_24h_pct}%`)\n"
            f"- **个人账户**: 总权益 `${equity_usdt}` | 今日盈亏 `${daily_pnl_usdt}` "
            f"| 运行中机器人 `{active_bots}` 台\n\n"
            f"#### Lynx Radar 精选机会\n{top_lines}"
        )
        return BriefingDigest(
            period=period,
            summary_md=md,
            radar_highlights=radar_top[:5],
            personal_perf={
                "equity_usdt": str(equity_usdt),
                "daily_pnl_usdt": str(daily_pnl_usdt),
                "active_bots": active_bots,
            },
            channels=["in_app", "telegram", "email"],
        )


@dataclass(frozen=True, slots=True)
class ManualTradeSample:
    """最近 30 天私有数据流记录的用户手动成交样本。"""

    symbol: str
    side: str
    notional_usdt: Decimal
    realized_pnl_usdt: Decimal
    price_change_1h_pct: Decimal  # 成交前 1h 涨跌幅，用于识别追涨杀跌
    hold_minutes: int
    executed_at: datetime


@dataclass(frozen=True, slots=True)
class TradingCoachReport:
    """AI 交易教练行为诊断报告。"""

    score: int
    total_manual_trades: int
    detected_biases: list[dict[str, Any]]
    recommendations: list[str]


class AiTradingCoach:
    """AI 交易教练：基于近 30 天私有成交数据识别追涨杀跌/扛单/过度交易/仓位过重。"""

    @staticmethod
    def analyze_30d(
        trades: list[ManualTradeSample],
        *,
        account_equity_usdt: Decimal,
        now: datetime | None = None,
    ) -> TradingCoachReport:
        ref = now or utc_now()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=UTC)
        cutoff = ref - timedelta(days=30)
        recent = [
            t
            for t in trades
            if (t.executed_at if t.executed_at.tzinfo else t.executed_at.replace(tzinfo=UTC))
            >= cutoff
        ]
        if not recent:
            return TradingCoachReport(
                score=85,
                total_manual_trades=0,
                detected_biases=[],
                recommendations=["近 30 天暂无手动交易记录，建议继续严格遵守机器人纪律执行。"],
            )

        biases: list[dict[str, Any]] = []
        recs: list[str] = []
        penalty = 0

        # 1. 追涨杀跌检测（涨超 4% 追多 或 跌超 4% 追空）
        fomo_count = sum(
            1
            for t in recent
            if (t.side.lower() == "buy" and t.price_change_1h_pct >= Decimal("4"))
            or (t.side.lower() == "sell" and t.price_change_1h_pct <= Decimal("-4"))
        )
        if fomo_count > 0:
            penalty += min(25, fomo_count * 8)
            biases.append({"type": "fomo_chasing", "label": "追涨杀跌", "count": fomo_count})
            recs.append(
                "检测到短期急涨急跌后追单行为，建议改用条件回踩挂单或启用 AI 信号二次过滤。"
            )

        # 2. 扛单检测（亏损单持仓 > 720 分钟且亏损显著）
        bag_hold = sum(1 for t in recent if t.realized_pnl_usdt < ZERO and t.hold_minutes >= 720)
        if bag_hold > 0:
            penalty += min(25, bag_hold * 10)
            biases.append({"type": "holding_losers", "label": "逆势扛单", "count": bag_hold})
            recs.append("存在长周期亏损持仓未及时止损，建议启用 Lynx Guard 自动止损与保本守护。")

        # 3. 过度交易检测（30 日均交易 > 8 笔/天 或 单日高频）
        if len(recent) > 120:
            penalty += 15
            biases.append({"type": "overtrading", "label": "过度交易", "count": len(recent)})
            recs.append("近 30 天手动下单频次偏高，建议增加规则冷却时间并提高信号置信度阈值。")

        # 4. 仓位过重检测（单笔名义价值 > 账户权益 150%）
        eq = account_equity_usdt if account_equity_usdt > ZERO else Decimal("1000")
        oversize = sum(1 for t in recent if t.notional_usdt > eq * Decimal("1.5"))
        if oversize > 0:
            penalty += min(25, oversize * 10)
            biases.append({"type": "oversizing", "label": "单笔仓位过重", "count": oversize})
            recs.append(
                "存在单笔名义敞口超过权益 1.5 倍的重仓操作，建议将风险参数切回稳健模式 (1.5%/笔)。"
            )

        if not recs:
            recs.append("近 30 天手动交易纪律良好，未见明显追涨杀跌或重仓扛单行为。")

        return TradingCoachReport(
            score=max(10, 100 - penalty),
            total_manual_trades=len(recent),
            detected_biases=biases,
            recommendations=recs,
        )


@dataclass(frozen=True, slots=True)
class PositionRiskInput:
    symbol: str
    notional_usdt: Decimal
    leverage: Decimal
    liquidation_distance_pct: Decimal | None
    direction: str


@dataclass(frozen=True, slots=True)
class RiskCheckupReport:
    """AI 账户风险体检报告（0-100 分）。"""

    risk_score: int  # 0 无风险 -> 100 极度高危
    risk_level: str
    effective_leverage: Decimal
    top_concentration_pct: Decimal
    directional_skew_pct: Decimal
    min_liq_distance_pct: Decimal | None
    findings: list[str]
    recommendations: list[str]


class AiRiskCheckupEngine:
    """一键检测账户杠杆、单币集中度、同向相关性与强平风险。"""

    @staticmethod
    def inspect(
        *,
        equity_usdt: Decimal,
        positions: list[PositionRiskInput],
    ) -> RiskCheckupReport:
        if not positions or equity_usdt <= ZERO:
            return RiskCheckupReport(
                risk_score=10,
                risk_level="low",
                effective_leverage=ZERO,
                top_concentration_pct=ZERO,
                directional_skew_pct=ZERO,
                min_liq_distance_pct=None,
                findings=["当前账户空仓或无杠杆敞口"],
                recommendations=["保持合理仓位预算与逐仓止损设置。"],
            )

        total_notional = sum((abs(p.notional_usdt) for p in positions), ZERO)
        eff_lev = (total_notional / equity_usdt).quantize(Decimal("0.01"))
        max_notional = max(abs(p.notional_usdt) for p in positions)
        top_conc = (
            (max_notional / total_notional * _HUNDRED).quantize(Decimal("0.01"))
            if total_notional > ZERO
            else ZERO
        )
        long_n = sum((abs(p.notional_usdt) for p in positions if p.direction == "long"), ZERO)
        short_n = sum((abs(p.notional_usdt) for p in positions if p.direction == "short"), ZERO)
        skew = (
            (abs(long_n - short_n) / total_notional * _HUNDRED).quantize(Decimal("0.01"))
            if total_notional > ZERO
            else ZERO
        )
        liq_dists = [
            p.liquidation_distance_pct for p in positions if p.liquidation_distance_pct is not None
        ]
        min_liq = min(liq_dists) if liq_dists else None

        score = 15
        findings: list[str] = []
        recs: list[str] = []
        if eff_lev >= Decimal("5"):
            score += 30
            findings.append(f"账户有效总杠杆偏高 ({eff_lev}x)")
            recs.append("建议将有效总杠杆降至 3x 以下并切换至逐仓保证金模式。")
        if top_conc >= Decimal("60") and len(positions) >= 1:
            score += 20
            findings.append(f"单币种敞口集中度达 {top_conc}%")
            recs.append("分散仓位或降低高相关性山寨币同步做多暴露。")
        if skew >= Decimal("80"):
            score += 15
            findings.append(f"持仓方向高度同向倾斜 ({skew}%)，系统性贝塔风险集中")
            recs.append("建议增加对冲腿或开启 FOMC/高波动自动化降仓保护。")
        if min_liq is not None and min_liq <= Decimal("10"):
            score += 30
            findings.append(f"存在距强平价仅 {min_liq}% 的高危仓位")
            recs.append("立即追加保证金或开启 Lynx Guard 强平自动减仓规则。")

        score = min(100, score)
        level = (
            "critical"
            if score >= 75
            else ("high" if score >= 50 else ("medium" if score >= 30 else "low"))
        )
        if not findings:
            findings.append("当前组合杠杆、集中度与强平安全垫均处于健康区间。")
            recs.append("继续维持每笔 <= 2% 风险敞口并定期复核。")

        return RiskCheckupReport(
            risk_score=score,
            risk_level=level,
            effective_leverage=eff_lev,
            top_concentration_pct=top_conc,
            directional_skew_pct=skew,
            min_liq_distance_pct=min_liq,
            findings=findings,
            recommendations=recs,
        )


class VisualBlockCompiler:
    """可视化积木策略编辑器：自然语言 <-> 积木块 <-> 策略配置 JSON 编译。"""

    @staticmethod
    def compile_blocks(blocks: dict[str, Any]) -> dict[str, Any]:
        strategy_code = str(blocks.get("base_strategy") or "trend_following")
        indicators = blocks.get("indicators") or []
        conditions = blocks.get("conditions") or []
        actions = blocks.get("actions") or {}
        params: dict[str, Any] = dict(blocks.get("params") or {})
        for ind in indicators:
            if ind.get("name") == "ema_cross":
                params["fast_period"] = int(ind.get("fast", 12))
                params["slow_period"] = int(ind.get("slow", 26))
            elif ind.get("name") == "rsi":
                params["rsi_period"] = int(ind.get("period", 14))
                params["oversold"] = int(ind.get("oversold", 30))
                params["overbought"] = int(ind.get("overbought", 70))
        if actions.get("stop_loss_pct"):
            params["stop_loss_pct"] = str(actions["stop_loss_pct"])
        if actions.get("take_profit_pct"):
            params["take_profit_pct"] = str(actions["take_profit_pct"])

        return {
            "strategy_code": strategy_code,
            "symbol": str(blocks.get("symbol") or "BTC/USDT:USDT"),
            "timeframe": str(blocks.get("timeframe") or "1h"),
            "params": params,
            "entry_rules": conditions,
            "risk_actions": actions,
        }

    @staticmethod
    def natural_language_to_blocks(prompt: str) -> dict[str, Any]:
        txt = prompt.lower()
        is_grid = "网格" in prompt or "grid" in txt
        is_rsi = "rsi" in txt or "超卖" in prompt or "均值" in prompt
        if is_grid:
            return {
                "base_strategy": "futures_grid",
                "symbol": "ETH/USDT:USDT" if "eth" in txt else "BTC/USDT:USDT",
                "timeframe": "15m",
                "indicators": [{"name": "atr", "period": 14}],
                "conditions": [{"type": "regime", "value": "range"}],
                "actions": {"direction": "neutral", "grids": 20, "stop_loss_pct": "5.0"},
                "params": {"grid_count": 20, "lower_pct": "5", "upper_pct": "5"},
            }
        if is_rsi:
            return {
                "base_strategy": "mean_reversion",
                "symbol": "SOL/USDT:USDT" if "sol" in txt else "BTC/USDT:USDT",
                "timeframe": "15m",
                "indicators": [{"name": "rsi", "period": 14, "oversold": 30, "overbought": 70}],
                "conditions": [{"metric": "rsi14", "cmp": "<=", "value": "30"}],
                "actions": {
                    "order_type": "limit",
                    "stop_loss_pct": "2.5",
                    "take_profit_pct": "4.0",
                },
                "params": {"rsi_period": 14, "oversold": 30, "overbought": 70},
            }
        return {
            "base_strategy": "trend_following",
            "symbol": "ETH/USDT:USDT" if "eth" in txt else "BTC/USDT:USDT",
            "timeframe": "1h",
            "indicators": [{"name": "ema_cross", "fast": 12, "slow": 26}],
            "conditions": [{"metric": "ema12", "cmp": ">", "value": "ema26"}],
            "actions": {"order_type": "market", "stop_loss_pct": "2.0", "take_profit_pct": "6.0"},
            "params": {"entry_mode": "ema_cross", "fast_period": 12, "slow_period": 26},
        }
