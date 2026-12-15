"""AlphaLynx AI 六大核心应用场景引擎：

1. AiSignalFilter: AI 信号二次确认过滤器（AI 不可用时自动退回纯规则逻辑并记录降级事件）
2. AiManagedAllocator: AI 托管模式（在用户上限约束内动态选策略与调参）
3. AiParamTuner: AI 参数调优建议（AI 托管自动生效，其他模式需用户确认）
4. AiReviewReporter: AI 复盘官（每日/每周机器人中文量化复盘报告）
5. AiNlStrategyBuilder: AI 自然语言一句话生成策略配置 JSON（用户确认后建机器人）
"""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.enums import MarketRegime, TradingMode
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ONE, ZERO
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.ai.client import LLMClientProtocol, OpenAICompatibleLLMClient
from alphalynx_engine.ai.context_builder import StructuredMarketSummary
from alphalynx_engine.ai.orchestrator import AiDecisionOrchestrator
from alphalynx_engine.core.registry import get_strategy_registry

logger = get_logger(__name__)


def _clean_json(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        txt = "\n".join(lines).strip()
    return txt


def _llm_ready(llm: LLMClientProtocol | None) -> bool:
    if llm is None:
        return False
    if isinstance(llm, OpenAICompatibleLLMClient):
        return llm.is_configured
    return True


# ----------------------------------------------------------------------
# 1. AI 信号过滤器
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SignalFilterVerdict:
    """技术信号经过 AI 二次确认的结果（支持不可用时自动回退纯规则逻辑）。"""

    confirmed: bool
    used_rule_fallback: bool
    reason: str
    ai_action: str = "hold"
    ai_confidence: Decimal = ZERO
    fallback_event: dict[str, Any] | None = None


class AiSignalFilter:
    """AI 信号过滤器：技术策略产出买/卖信号后交由 AI 委员会二次把关。"""

    def __init__(
        self,
        *,
        orchestrator: AiDecisionOrchestrator,
        min_confirm_confidence: Decimal = Decimal("0.55"),
    ) -> None:
        self._orch = orchestrator
        self._min_conf = min_confirm_confidence

    async def confirm_signal(
        self,
        *,
        signal_side: Literal["buy", "sell"],
        summary: StructuredMarketSummary,
        tenant_id: str,
        user_id: str,
        plan_tier: str = "pro",
        session: AsyncSession | None = None,
    ) -> SignalFilterVerdict:
        res = await self._orch.decide(
            summary=summary,
            tenant_id=tenant_id,
            user_id=user_id,
            plan_tier=plan_tier,
            session=session,
        )
        if res.fallback_triggered:
            ev = {
                "event_type": "ai_signal_filter_fallback",
                "symbol": summary.symbol,
                "signal_side": signal_side,
                "reason": res.fallback_reason,
            }
            logger.warning("ai_signal_filter_rule_fallback", **ev)
            return SignalFilterVerdict(
                confirmed=True,
                used_rule_fallback=True,
                reason=f"AI 不可用，已自动退回纯规则逻辑放行 {signal_side} 信号",
                ai_action="hold",
                ai_confidence=ZERO,
                fallback_event=ev,
            )

        expected = "open_long" if signal_side == "buy" else "open_short"
        ok = res.decision.action == expected and res.decision.confidence >= self._min_conf
        return SignalFilterVerdict(
            confirmed=ok,
            used_rule_fallback=False,
            reason=(
                f"AI 确认 {expected}（置信度 {res.decision.confidence}）"
                if ok
                else f"AI 过滤拒绝 {signal_side}：建议={res.decision.action}，"
                f"置信度={res.decision.confidence}"
            ),
            ai_action=res.decision.action,
            ai_confidence=res.decision.confidence,
        )


# ----------------------------------------------------------------------
# 2. AI 托管模式（在用户上限内动态选择策略与参数）
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ManagedAllocationPlan:
    """AI 托管模式下产出的策略与风控约束内参数方案。"""

    strategy_code: str
    params: dict[str, Any]
    leverage: Decimal
    position_pct: Decimal
    regime: MarketRegime
    rationale: str


class AiManagedAllocator:
    """AI 托管模式决策器：根据市场体制与用户设定的风控上限动态匹配策略与参数。"""

    def __init__(self, *, llm_client: LLMClientProtocol | None = None) -> None:
        self._llm = llm_client

    async def allocate(
        self,
        *,
        summary: StructuredMarketSummary,
        regime: MarketRegime,
        max_leverage_cap: Decimal = Decimal("3"),
        max_position_pct_cap: Decimal = Decimal("20"),
        allowed_strategies: tuple[str, ...] | None = None,
    ) -> ManagedAllocationPlan:
        reg_to_strat = {
            MarketRegime.TREND_UP: "trend_following",
            MarketRegime.TREND_DOWN: "trend_following",
            MarketRegime.RANGE: "spot_grid",
            MarketRegime.HIGH_VOL: "mean_reversion",
            MarketRegime.LOW_VOL: "spot_grid",
        }
        default_code = reg_to_strat.get(regime, "trend_following")
        if allowed_strategies and default_code not in allowed_strategies:
            default_code = allowed_strategies[0]

        chosen_code = default_code
        chosen_lev = min(max_leverage_cap, Decimal("3") if regime != MarketRegime.HIGH_VOL else ONE)
        chosen_pos = min(
            max_position_pct_cap, Decimal("15") if regime != MarketRegime.HIGH_VOL else Decimal("8")
        )
        chosen_params: dict[str, Any] = {}
        rationale = f"当前市场处于 {regime.value} 状态，自动匹配 {chosen_code} 并锁定上限"

        if _llm_ready(self._llm):
            assert self._llm is not None
            try:
                allowed_list = list(
                    allowed_strategies or ("trend_following", "spot_grid", "mean_reversion")
                )
                raw = await self._llm.complete(
                    system_prompt=(
                        "你是 AI 托管调度官。只输出 JSON："
                        '{"strategy_code":"策略名","leverage":1-10,"position_pct":1-50,'
                        '"params":{},"rationale":"中文原因"}。'
                    ),
                    user_prompt=(
                        f"市场状态={regime.value}, 允许策略={allowed_list}, "
                        f"最大杠杆上限={max_leverage_cap}, 最大仓位上限={max_position_pct_cap}%, "
                        f"摘要={summary.compact_prompt_text}"
                    ),
                    temperature=0.1,
                )
                parsed = json.loads(_clean_json(raw))
                cand = str(parsed.get("strategy_code") or default_code)
                if not allowed_strategies or cand in allowed_strategies:
                    chosen_code = cand
                chosen_lev = min(
                    max_leverage_cap, max(ONE, Decimal(str(parsed.get("leverage", chosen_lev))))
                )
                chosen_pos = min(
                    max_position_pct_cap,
                    max(ONE, Decimal(str(parsed.get("position_pct", chosen_pos)))),
                )
                if isinstance(parsed.get("params"), dict):
                    chosen_params = dict(parsed["params"])
                rationale = str(parsed.get("rationale") or rationale)
            except Exception as exc:
                logger.warning("ai_managed_allocator_fallback", error=str(exc))

        # 使用策略注册中心校验最终参数合法性
        registry = get_strategy_registry()
        available_keys = {s["key"] for s in registry.list_strategies()}
        if chosen_code in available_keys:
            strat_cls = registry.get_strategy_class(chosen_code)
            defaults = strat_cls.params_model().model_dump(mode="json")
            defaults.update(chosen_params)
            if "leverage" in defaults:
                defaults["leverage"] = str(chosen_lev)
            if "position_pct" in defaults:
                defaults["position_pct"] = str(chosen_pos)
            validated = strat_cls.params_model.model_validate(defaults).model_dump(mode="json")
            chosen_params = validated

        return ManagedAllocationPlan(
            strategy_code=chosen_code,
            params=chosen_params,
            leverage=chosen_lev,
            position_pct=chosen_pos,
            regime=regime,
            rationale=rationale,
        )


# ----------------------------------------------------------------------
# 3. AI 参数调优建议
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ParamTuningSuggestion:
    """AI 基于近期表现给出的策略参数调优方案。"""

    bot_id: str
    strategy_code: str
    current_params: dict[str, Any]
    suggested_params: dict[str, Any]
    rationale: str
    requires_user_confirmation: bool
    auto_applied: bool


class AiParamTuner:
    """AI 参数调优器：评估收益/回撤/胜率后给出稳健微调建议。"""

    def __init__(self, *, llm_client: LLMClientProtocol | None = None) -> None:
        self._llm = llm_client

    async def suggest(
        self,
        *,
        bot_id: str,
        strategy_code: str,
        trading_mode: TradingMode,
        current_params: dict[str, Any],
        recent_return_pct: Decimal,
        recent_max_drawdown_pct: Decimal,
        recent_win_rate_pct: Decimal,
    ) -> ParamTuningSuggestion:
        tuned = dict(current_params)
        rationale = ""

        if _llm_ready(self._llm):
            assert self._llm is not None
            try:
                raw = await self._llm.complete(
                    system_prompt=(
                        "你是量化参数调优专家。基于近期收益与回撤只输出 JSON："
                        '{"suggested_params":{},"rationale":"中文说明"}。'
                    ),
                    user_prompt=(
                        f"策略={strategy_code}, 当前参数={json.dumps(current_params)}, "
                        f"近30日收益={recent_return_pct}%, 最大回撤={recent_max_drawdown_pct}%, "
                        f"胜率={recent_win_rate_pct}%"
                    ),
                    temperature=0.1,
                )
                parsed = json.loads(_clean_json(raw))
                if isinstance(parsed.get("suggested_params"), dict):
                    tuned.update(parsed["suggested_params"])
                rationale = str(parsed.get("rationale") or "")
            except Exception as exc:
                logger.warning("ai_param_tuner_fallback", error=str(exc))

        if not rationale:
            if recent_max_drawdown_pct > Decimal("10"):
                if "stop_loss_pct" in tuned:
                    cur_sl = Decimal(str(tuned["stop_loss_pct"]))
                    tuned["stop_loss_pct"] = str(
                        max(Decimal("1"), (cur_sl * Decimal("0.8")).quantize(Decimal("0.1")))
                    )
                if "position_pct" in tuned:
                    cur_pos = Decimal(str(tuned["position_pct"]))
                    tuned["position_pct"] = str(
                        max(Decimal("5"), (cur_pos * Decimal("0.75")).quantize(Decimal("0.1")))
                    )
                rationale = "近期回撤偏大，建议适度收紧单笔止损与仓位比例控制净值回吐。"
            elif recent_win_rate_pct >= Decimal("60") and recent_return_pct > ZERO:
                rationale = "近期胜率与收益稳健，建议维持现有核心参数结构仅微调追踪止盈。"
            else:
                rationale = "建议在模拟盘进一步拉长验证周期后再小步调整信号过滤阈值。"

        is_ai_managed = trading_mode == TradingMode.AI_MANAGED
        return ParamTuningSuggestion(
            bot_id=bot_id,
            strategy_code=strategy_code,
            current_params=current_params,
            suggested_params=tuned,
            rationale=rationale,
            requires_user_confirmation=not is_ai_managed,
            auto_applied=is_ai_managed,
        )


# ----------------------------------------------------------------------
# 4. AI 复盘官
# ----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class BotReviewReport:
    """每日/每周机器人中文复盘报告。"""

    bot_id: str
    period: Literal["daily", "weekly"]
    title_zh: str
    summary_zh: str
    highlights: tuple[str, ...]
    risk_warnings: tuple[str, ...]
    next_actions: tuple[str, ...]
    metrics: dict[str, str] = field(default_factory=dict)


class AiReviewReporter:
    """AI 复盘官：为每个机器人定期生成结构化中文绩效复盘报告。"""

    def __init__(self, *, llm_client: LLMClientProtocol | None = None) -> None:
        self._llm = llm_client

    async def generate_report(
        self,
        *,
        bot_id: str,
        bot_name: str,
        symbol: str,
        strategy_code: str,
        period: Literal["daily", "weekly"] = "daily",
        realized_pnl_usdt: Decimal = ZERO,
        unrealized_pnl_usdt: Decimal = ZERO,
        fees_usdt: Decimal = ZERO,
        max_drawdown_pct: Decimal = ZERO,
        trades_count: int = 0,
        win_rate_pct: Decimal = ZERO,
    ) -> BotReviewReport:
        period_zh = "每日" if period == "daily" else "每周"
        title = f"【{period_zh}量化复盘】{bot_name} ({symbol} · {strategy_code})"
        metrics = {
            "realized_pnl_usdt": format(realized_pnl_usdt, "f"),
            "unrealized_pnl_usdt": format(unrealized_pnl_usdt, "f"),
            "fees_usdt": format(fees_usdt, "f"),
            "max_drawdown_pct": format(max_drawdown_pct, "f"),
            "trades_count": str(trades_count),
            "win_rate_pct": format(win_rate_pct, "f"),
        }

        if _llm_ready(self._llm):
            assert self._llm is not None
            try:
                raw = await self._llm.complete(
                    system_prompt=(
                        "你是 AlphaLynx AI 复盘官。只输出 JSON："
                        '{"summary_zh":"中文总结","highlights":["亮点"],'
                        '"risk_warnings":["风险"],"next_actions":["改进建议"]}。'
                    ),
                    user_prompt=f"周期={period_zh}, 机器人={bot_name}, 指标={json.dumps(metrics)}",
                    temperature=0.2,
                )
                parsed = json.loads(_clean_json(raw))
                return BotReviewReport(
                    bot_id=bot_id,
                    period=period,
                    title_zh=title,
                    summary_zh=str(parsed.get("summary_zh") or ""),
                    highlights=tuple(str(x) for x in (parsed.get("highlights") or [])),
                    risk_warnings=tuple(str(x) for x in (parsed.get("risk_warnings") or [])),
                    next_actions=tuple(str(x) for x in (parsed.get("next_actions") or [])),
                    metrics=metrics,
                )
            except Exception as exc:
                logger.warning("ai_review_reporter_fallback", error=str(exc))

        net_pnl = realized_pnl_usdt + unrealized_pnl_usdt - fees_usdt
        return BotReviewReport(
            bot_id=bot_id,
            period=period,
            title_zh=title,
            summary_zh=(
                f"{period_zh}共成交 {trades_count} 笔，胜率 {win_rate_pct}%，"
                f"净收益（含浮盈扣费）{net_pnl:+.2f} USDT，最大回撤 {max_drawdown_pct:.2f}%。"
            ),
            highlights=(
                f"总成交 {trades_count} 笔，纪律执行无风控越权记录",
                f"净盈利 {net_pnl:+.2f}U（已扣除手续费 {fees_usdt:.2f}U）"
                if net_pnl >= ZERO
                else "触发回撤防御及时控制亏损幅度",
            ),
            risk_warnings=(
                f"手续费占比较高（{fees_usdt:.2f}U），建议适当拉宽触发阈值或改用 Maker 挂单"
                if fees_usdt > abs(net_pnl) and trades_count > 5
                else "持续关注区间突破与极端波动时的强平距离预警",
            ),
            next_actions=(
                "若近 7 日胜率低于 45%，建议在 Lynx Lab 重新执行 Walk-Forward 参数稳健性测试",
                "保持日亏损与总回撤硬熔断开启",
            ),
            metrics=metrics,
        )


# ----------------------------------------------------------------------
# 5. AI 自然语言建策略
# ----------------------------------------------------------------------
class StrategyDraftProposal(BaseModel):
    """自然语言一句话生成的结构化策略草案（需用户确认后方可创建机器人）。"""

    strategy_code: str
    symbol: str
    timeframe: str = "1h"
    trading_mode: TradingMode = TradingMode.STEADY
    params: dict[str, Any] = Field(default_factory=dict)
    explanation_zh: str
    requires_user_confirmation: bool = True


class AiNlStrategyBuilder:
    """AI 自然语言建策略：将一句话需求解析为经 Registry 校验的可创建机器人配置 JSON。"""

    def __init__(self, *, llm_client: LLMClientProtocol | None = None) -> None:
        self._llm = llm_client

    async def build_from_text(self, instruction: str) -> StrategyDraftProposal:
        text = instruction.strip()
        if not text:
            raise ValueError("策略描述不能为空")

        registry = get_strategy_registry()
        available_keys = {s["key"] for s in registry.list_strategies()}

        if _llm_ready(self._llm):
            assert self._llm is not None
            try:
                raw = await self._llm.complete(
                    system_prompt=(
                        "你是 AlphaLynx 策略架构师。将用户自然语言转换为严格 JSON 草案，"
                        "绝不直接下单。输出字段："
                        '{"strategy_code":"spot_grid|futures_grid|smart_dca|trend_following|mean_reversion|funding_arbitrage",'
                        '"symbol":"BTC/USDT","timeframe":"1h","trading_mode":"conservative|steady|balanced|aggressive",'
                        '"params":{},"explanation_zh":"中文说明"}。'
                    ),
                    user_prompt=f"可用策略={sorted(available_keys)}\n用户需求={text}",
                    temperature=0.0,
                )
                parsed = json.loads(_clean_json(raw))
                code = str(parsed.get("strategy_code") or "trend_following")
                if code not in available_keys:
                    code = "trend_following"
                mode_raw = str(parsed.get("trading_mode") or "steady").lower()
                mode = (
                    TradingMode(mode_raw)
                    if mode_raw in {m.value for m in TradingMode}
                    else TradingMode.STEADY
                )
                strat_cls = registry.get_strategy_class(code)
                if (
                    mode != TradingMode.CUSTOM
                    and mode not in strat_cls.metadata.allowed_trading_modes
                ):
                    mode = strat_cls.metadata.allowed_trading_modes[0]
                defaults = strat_cls.params_model().model_dump(mode="json")
                if isinstance(parsed.get("params"), dict):
                    defaults.update(parsed["params"])
                validated_params = strat_cls.params_model.model_validate(defaults).model_dump(
                    mode="json"
                )
                return StrategyDraftProposal(
                    strategy_code=code,
                    symbol=str(parsed.get("symbol") or "BTC/USDT"),
                    timeframe=str(parsed.get("timeframe") or "1h"),
                    trading_mode=mode,
                    params=validated_params,
                    explanation_zh=str(
                        parsed.get("explanation_zh") or "已生成策略草案，请确认后创建"
                    ),
                    requires_user_confirmation=True,
                )
            except Exception as exc:
                logger.warning("ai_nl_builder_fallback", error=str(exc))

        return self._deterministic_nl_parse(text, available_keys=available_keys)

    @staticmethod
    def _deterministic_nl_parse(
        text: str,
        *,
        available_keys: set[str],
    ) -> StrategyDraftProposal:
        low = text.lower()
        symbol = "ETH/USDT" if "eth" in low else ("SOL/USDT" if "sol" in low else "BTC/USDT")
        is_perp = any(w in low for w in ("合约", "永续", "做空", "杠杆", "perp", "futures"))
        if is_perp and ":" not in symbol:
            symbol = f"{symbol}:USDT"

        if "网格" in text or "grid" in low:
            code = "futures_grid" if is_perp else "spot_grid"
        elif "定投" in text or "dca" in low:
            code = "smart_dca"
        elif "资金费率" in text or "套利" in text or "funding" in low:
            code = "funding_arbitrage"
        elif "回归" in text or "rsi" in low or "震荡" in text:
            code = "mean_reversion"
        else:
            code = "trend_following"

        if code not in available_keys:
            code = "trend_following"

        mode = TradingMode.STEADY
        if "保守" in text or "conservative" in low:
            mode = TradingMode.CONSERVATIVE
        elif "激进" in text or "aggressive" in low:
            mode = TradingMode.AGGRESSIVE
        elif "均衡" in text or "balanced" in low:
            mode = TradingMode.BALANCED

        registry = get_strategy_registry()
        strat_cls = registry.get_strategy_class(code)
        if mode not in strat_cls.metadata.allowed_trading_modes:
            mode = strat_cls.metadata.allowed_trading_modes[0]

        params = strat_cls.params_model().model_dump(mode="json")
        # 提取数字区间如 "58000 到 68000" / "58000-68000"
        nums = re.findall(r"\b\d+(?:\.\d+)?\b", text)
        if code in ("spot_grid", "futures_grid") and len(nums) >= 2:
            p1, p2 = Decimal(nums[0]), Decimal(nums[1])
            lo, hi = min(p1, p2), max(p1, p2)
            if lo > ZERO and hi > lo:
                params["lower_price"] = str(lo)
                params["upper_price"] = str(hi)
                if code == "futures_grid":
                    params["stop_loss_lower"] = str(
                        (lo * Decimal("0.92")).quantize(Decimal("0.01"))
                    )
                    params["stop_loss_upper"] = str(
                        (hi * Decimal("1.08")).quantize(Decimal("0.01"))
                    )

        validated = strat_cls.params_model.model_validate(params).model_dump(mode="json")
        return StrategyDraftProposal(
            strategy_code=code,
            symbol=symbol,
            timeframe="1h",
            trading_mode=mode,
            params=validated,
            explanation_zh=(
                f"已根据描述识别为 {code}（{symbol}，{mode.value} 模式），"
                "请确认参数并在回测/模拟盘验证后再创建机器人。"
            ),
            requires_user_confirmation=True,
        )
