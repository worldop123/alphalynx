"""进阶 AI 量化研究、多模型交叉验证、引用级 RAG 知识库与无 AI 对照组评估器。

严格合规红线：
1. AI 量化研究员（Elite/Team 专属）绝不生成、拼接或执行任意 Python 代码；
   仅允许组合平台已注册的策略与结构化因子配置。
2. 回测 + 样本外 Walk-Forward + 蒙特卡洛压力测试 + 多重检验惩罚后，
   候选方案进入“人工审核队列”，严禁自动上实盘。
3. 多模型交叉验证支持 DeepSeek + 独立第二模型同向共识/分歧降仓，且永不向任何模型发送交易所密钥。
"""

import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from alphalynx_shared.enums import ExchangeId, MarketType, TradingMode
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_decimal, utc_now

from alphalynx_engine.ai.client import LLMClientProtocol
from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.backtest.validation import (
    MonteCarloReport,
    WalkForwardReport,
    monte_carlo_trade_shuffle,
    walk_forward_analyze,
)
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.strategies.builtin import STRATEGY_REGISTRY
from alphalynx_engine.templates.quiz_and_playbooks import MARKET_PLAYBOOKS

logger = get_logger(__name__)

# 严禁出现在研究员输入/假设/参数中的任意代码执行片段
_FORBIDDEN_CODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bdef\s+[a-zA-Z_]", re.IGNORECASE),
    re.compile(r"\bimport\s+[a-zA-Z_]", re.IGNORECASE),
    re.compile(r"\bfrom\s+[a-zA-Z_.]+\s+import\b", re.IGNORECASE),
    re.compile(r"\bclass\s+[a-zA-Z_]", re.IGNORECASE),
    re.compile(r"\b(eval|exec|compile|__import__)\s*\(", re.IGNORECASE),
    re.compile(r"\b(subprocess|os\.system|os\.popen|pty)\b", re.IGNORECASE),
    re.compile(r"\blambda\s+[a-zA-Z_*\s,]*:", re.IGNORECASE),
)


def assert_no_arbitrary_code(payload: Any) -> None:
    """递归扫描任意输入数据结构，彻底拦截 Python 代码生成或执行载荷。"""
    if isinstance(payload, str):
        for pat in _FORBIDDEN_CODE_PATTERNS:
            if pat.search(payload):
                raise ValidationError(
                    "AI 量化研究员禁止生成或执行任意 Python 代码，仅允许组合注册策略与结构化参数"
                )
        return
    if isinstance(payload, dict):
        for k, v in payload.items():
            assert_no_arbitrary_code(k)
            assert_no_arbitrary_code(v)
        return
    if isinstance(payload, (list, tuple, set)):
        for item in payload:
            assert_no_arbitrary_code(item)


def compute_multiple_testing_penalty(trials_count: int) -> Decimal:
    """按多重检验次数计算 Deflated / Bonferroni 过拟合惩罚项（纯 Decimal 确定性计算）。"""
    effective = max(1, trials_count)
    if effective == 1:
        return ZERO
    # 近似 Bonferroni / Bailey-Lopez de Prado 校正幅度：sqrt(2 * ln(N)) * 0.25
    raw_penalty = math.sqrt(2.0 * math.log(float(effective))) * 0.25
    return Decimal(f"{raw_penalty:.4f}")


@dataclass(frozen=True, slots=True)
class ResearchCandidateHypothesis:
    """结构化策略组合假设（严禁包含任何可执行代码，仅引用注册表 strategy_code）。"""

    hypothesis_id: str
    title: str
    strategy_code: str
    symbol: str
    timeframe: str
    strategy_params: dict[str, Any] = field(default_factory=dict)
    radar_factor_tags: tuple[str, ...] = ()
    rationale: str = ""
    trading_mode: TradingMode = TradingMode.STEADY


@dataclass(slots=True)
class ResearchReviewProposal:
    """进入人工审核队列的合格研究提案（显式禁止 auto_live_allowed）。"""

    proposal_id: str
    tenant_id: str
    user_id: str
    hypothesis: ResearchCandidateHypothesis
    raw_return_pct: Decimal
    raw_sharpe: Decimal
    max_drawdown_pct: Decimal
    wf_avg_oos_return_pct: Decimal
    wf_avg_oos_sharpe: Decimal
    wf_positive_folds_ratio: Decimal
    mc_ruin_probability_pct: Decimal
    multiple_testing_trials: int
    multiple_testing_penalty: Decimal
    adjusted_sharpe: Decimal
    status: str = "pending_human_review"  # pending_human_review | approved_paper | rejected
    auto_live_allowed: bool = False
    reviewer_id: str | None = None
    review_note: str = ""
    created_at: datetime = field(default_factory=lambda: utc_now())
    reviewed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ResearchCampaignReport:
    """单次 AI 量化研究实验报告（含全部淘汰/入队统计与过拟合惩罚计数）。"""

    campaign_id: str
    evaluated_count: int
    qualified_count: int
    multiple_testing_trials: int
    multiple_testing_penalty: Decimal
    queued_proposals: tuple[ResearchReviewProposal, ...]
    rejected_reasons: dict[str, str]
    auto_live_allowed: bool = False


class AiQuantResearcher:
    """AI 量化研究员：基于 DataHub 与雷达因子组合注册策略并完成过拟合防线校验。"""

    def __init__(
        self,
        *,
        backtest_engine: BacktestEngine | None = None,
        min_adjusted_sharpe: Decimal = Decimal("0.10"),
        max_drawdown_limit_pct: Decimal = Decimal("30"),
        max_ruin_prob_pct: Decimal = Decimal("15"),
    ) -> None:
        self._engine = backtest_engine or BacktestEngine()
        self._min_adjusted_sharpe = min_adjusted_sharpe
        self._max_dd_pct = max_drawdown_limit_pct
        self._max_ruin_prob_pct = max_ruin_prob_pct
        self._review_queue: dict[str, ResearchReviewProposal] = {}
        self._trials_by_user: dict[str, int] = {}

    def validate_hypothesis(self, hypothesis: ResearchCandidateHypothesis) -> None:
        """校验假设绝不含代码执行文本且 strategy_code 在平台白名单注册表中。"""
        assert_no_arbitrary_code(hypothesis.title)
        assert_no_arbitrary_code(hypothesis.rationale)
        assert_no_arbitrary_code(hypothesis.radar_factor_tags)
        assert_no_arbitrary_code(hypothesis.strategy_params)
        registered_keys = {item["key"] for item in get_strategy_registry().list_strategies()}
        if (
            hypothesis.strategy_code not in STRATEGY_REGISTRY
            and hypothesis.strategy_code not in registered_keys
        ):
            raise ValidationError(
                f"策略标识 [{hypothesis.strategy_code}] 未在注册中心登记，"
                "AI 研究员仅能组合现有内置策略"
            )

    def get_user_trial_count(self, user_id: str) -> int:
        return self._trials_by_user.get(user_id, 0)

    def list_review_queue(self, *, user_id: str | None = None) -> list[ResearchReviewProposal]:
        items = list(self._review_queue.values())
        if user_id is not None:
            items = [item for item in items if item.user_id == user_id]
        return sorted(items, key=lambda item: item.created_at, reverse=True)

    def review_proposal(
        self,
        proposal_id: str,
        *,
        reviewer_id: str,
        decision: str,
        note: str = "",
    ) -> ResearchReviewProposal:
        proposal = self._review_queue.get(proposal_id)
        if proposal is None:
            raise ValidationError(f"未找到研究审核提案 [{proposal_id}]")
        normalized = decision.strip().lower()
        if normalized not in {"approve_paper", "reject"}:
            raise ValidationError("人工审核仅支持 approve_paper（允许进入模拟盘）或 reject")
        proposal.status = "approved_paper" if normalized == "approve_paper" else "rejected"
        # 无论人工何时审批，AI 研究产出的策略严禁跳过模拟盘直接自动上实盘
        proposal.auto_live_allowed = False
        proposal.reviewer_id = reviewer_id
        proposal.review_note = note.strip()
        proposal.reviewed_at = utc_now()
        return proposal

    async def evaluate_hypotheses(
        self,
        *,
        tenant_id: str,
        user_id: str,
        hypotheses: list[ResearchCandidateHypothesis],
        bars: list[NormalizedKline],
        exchange: ExchangeId = ExchangeId.OKX,
        market_type: MarketType = MarketType.LINEAR_PERP,
        initial_capital_usdt: Decimal = Decimal("10000"),
    ) -> ResearchCampaignReport:
        """对结构化研究假设执行回测 + Walk-Forward + 蒙特卡洛 + 多重检验惩罚。"""
        if not hypotheses:
            raise ValidationError("至少需要提交一个结构化策略假设")
        if len(bars) < 20:
            raise ValidationError("AI 量化研究员验证至少需要 20 根历史 K 线样本")

        for h in hypotheses:
            self.validate_hypothesis(h)

        prior_trials = self._trials_by_user.get(user_id, 0)
        total_trials = prior_trials + len(hypotheses)
        self._trials_by_user[user_id] = total_trials
        penalty = compute_multiple_testing_penalty(total_trials)

        queued: list[ResearchReviewProposal] = []
        rejected: dict[str, str] = {}

        for h in hypotheses:
            cfg = BacktestConfig(
                strategy_code=h.strategy_code,
                strategy_params=dict(h.strategy_params),
                exchange=exchange,
                market_type=market_type,
                symbol=h.symbol,
                timeframe=h.timeframe,
                initial_capital_usdt=initial_capital_usdt,
                trading_mode=h.trading_mode,
            )
            bt = await self._engine.run(cfg, bars)
            wf: WalkForwardReport = await walk_forward_analyze(
                engine=self._engine,
                base_config=cfg,
                bars=bars,
                n_splits=3,
                optimize_each_fold=False,
            )
            trade_pnls = [t.net_pnl_usdt for t in bt.trades]
            mc: MonteCarloReport = monte_carlo_trade_shuffle(
                trade_pnls_usdt=trade_pnls,
                initial_capital_usdt=initial_capital_usdt,
                simulations=120,
                seed=42,
            )

            raw_sharpe = bt.metrics.sharpe_ratio
            adjusted_sharpe = (raw_sharpe - penalty).quantize(Decimal("0.0001"))

            fail_reasons: list[str] = []
            if bt.metrics.max_drawdown_pct > self._max_dd_pct:
                fail_reasons.append(
                    f"最大回撤 {bt.metrics.max_drawdown_pct}% 超过阈值 {self._max_dd_pct}%"
                )
            if mc.ruin_probability_pct > self._max_ruin_prob_pct:
                fail_reasons.append(
                    f"蒙特卡洛爆仓风险 {mc.ruin_probability_pct}% "
                    f"超过上限 {self._max_ruin_prob_pct}%"
                )
            if adjusted_sharpe < self._min_adjusted_sharpe:
                fail_reasons.append(
                    f"多重检验校正夏普 {adjusted_sharpe} 低于准入门槛 {self._min_adjusted_sharpe}"
                )

            if fail_reasons:
                rejected[h.hypothesis_id] = "；".join(fail_reasons)
                continue

            proposal = ResearchReviewProposal(
                proposal_id=f"res-{uuid.uuid4().hex[:12]}",
                tenant_id=tenant_id,
                user_id=user_id,
                hypothesis=h,
                raw_return_pct=bt.total_return_pct,
                raw_sharpe=raw_sharpe,
                max_drawdown_pct=bt.metrics.max_drawdown_pct,
                wf_avg_oos_return_pct=wf.avg_oos_return_pct,
                wf_avg_oos_sharpe=wf.avg_oos_sharpe,
                wf_positive_folds_ratio=wf.positive_folds_ratio,
                mc_ruin_probability_pct=mc.ruin_probability_pct,
                multiple_testing_trials=total_trials,
                multiple_testing_penalty=penalty,
                adjusted_sharpe=adjusted_sharpe,
                status="pending_human_review",
                auto_live_allowed=False,
            )
            self._review_queue[proposal.proposal_id] = proposal
            queued.append(proposal)

        return ResearchCampaignReport(
            campaign_id=f"cmp-{uuid.uuid4().hex[:10]}",
            evaluated_count=len(hypotheses),
            qualified_count=len(queued),
            multiple_testing_trials=total_trials,
            multiple_testing_penalty=penalty,
            queued_proposals=tuple(queued),
            rejected_reasons=rejected,
            auto_live_allowed=False,
        )


@dataclass(frozen=True, slots=True)
class ModelStanceSummary:
    """单个 LLM 模型在交叉验证中的结构化判断。"""

    model_label: str
    stance: str  # bullish | bearish | neutral
    confidence: int  # 0-100
    suggested_size_pct: Decimal
    reasoning: str


@dataclass(frozen=True, slots=True)
class CrossValidationVerdict:
    """多模型交叉验证最终输出：一致则维持仓位，分歧则自动降仓或观望。"""

    symbol: str
    cross_validation_enabled: bool
    consensus_status: str  # disabled | consensus | partial_agreement | diverged
    final_stance: str  # bullish | bearish | neutral
    recommended_action: str  # open_long | open_short | hold
    recommended_size_scale: Decimal
    primary_model: ModelStanceSummary
    secondary_model: ModelStanceSummary | None
    rationale_zh: str


def _parse_model_stance(raw: str, *, model_label: str) -> ModelStanceSummary:
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`").lstrip("json").strip()
    try:
        obj = json.loads(text)
    except Exception:
        return ModelStanceSummary(
            model_label=model_label,
            stance="neutral",
            confidence=35,
            suggested_size_pct=ZERO,
            reasoning=text[:240] if text else "模型输出未按 JSON 返回，按观望处理",
        )
    stance = str(obj.get("stance", "neutral")).strip().lower()
    if stance not in {"bullish", "bearish", "neutral"}:
        stance = "neutral"
    conf = max(0, min(100, int(obj.get("confidence", 50))))
    try:
        size_pct = to_decimal(obj.get("size_pct", "5") or "5")
    except Exception:
        size_pct = Decimal("5")
    reasoning = str(obj.get("reasoning", "")).strip() or "结构化评估完成"
    return ModelStanceSummary(
        model_label=model_label,
        stance=stance,
        confidence=conf,
        suggested_size_pct=max(ZERO, min(HUNDRED, size_pct)),
        reasoning=reasoning,
    )


class MultiModelCrossValidator:
    """多模型交叉验证引擎（DeepSeek 主决策 + 独立第二模型复核共识/分歧降仓）。"""

    _SYS_PROMPT = (
        "你是量化风控复核模型。请严格返回 JSON："
        '{"stance":"bullish|bearish|neutral","confidence":0-100,"size_pct":0-100,"reasoning":"简述"}。'
        "禁止输出任何代码或承诺收益词汇。"
    )

    def __init__(
        self,
        *,
        primary_client: LLMClientProtocol,
        secondary_client: LLMClientProtocol | None = None,
        primary_label: str = "deepseek",
        secondary_label: str = "qwen-secondary",
        min_consensus_confidence: int = 55,
    ) -> None:
        self._primary = primary_client
        self._secondary = secondary_client
        self._primary_label = primary_label
        self._secondary_label = secondary_label
        self._min_conf = min_consensus_confidence

    async def validate_signal(
        self,
        *,
        symbol: str,
        market_summary: dict[str, Any],
        enabled: bool = True,
    ) -> CrossValidationVerdict:
        """对关键开平仓信号执行单模型或双模型交叉验证。"""
        assert_no_arbitrary_code(market_summary)
        user_prompt = json.dumps(
            {"symbol": symbol, "market_summary": market_summary},
            ensure_ascii=False,
            default=str,
        )
        primary_raw = await self._primary.complete(
            system_prompt=self._SYS_PROMPT,
            user_prompt=user_prompt,
            temperature=0.1,
        )
        primary_summary = _parse_model_stance(primary_raw, model_label=self._primary_label)

        if not enabled or self._secondary is None:
            action = (
                "open_long"
                if primary_summary.stance == "bullish"
                else ("open_short" if primary_summary.stance == "bearish" else "hold")
            )
            is_confident = primary_summary.confidence >= self._min_conf
            return CrossValidationVerdict(
                symbol=symbol,
                cross_validation_enabled=False,
                consensus_status="disabled",
                final_stance=primary_summary.stance,
                recommended_action=action if is_confident else "hold",
                recommended_size_scale=ONE if is_confident else ZERO,
                primary_model=primary_summary,
                secondary_model=None,
                rationale_zh="多模型交叉验证未启用或未配置第二模型，沿用主模型裁决",
            )

        secondary_raw = await self._secondary.complete(
            system_prompt=self._SYS_PROMPT,
            user_prompt=user_prompt,
            temperature=0.1,
        )
        secondary_summary = _parse_model_stance(secondary_raw, model_label=self._secondary_label)

        # 一致且置信度均达标 -> 满仓位比例通过
        if (
            primary_summary.stance == secondary_summary.stance
            and primary_summary.stance in {"bullish", "bearish"}
            and primary_summary.confidence >= self._min_conf
            and secondary_summary.confidence >= self._min_conf
        ):
            action = "open_long" if primary_summary.stance == "bullish" else "open_short"
            return CrossValidationVerdict(
                symbol=symbol,
                cross_validation_enabled=True,
                consensus_status="consensus",
                final_stance=primary_summary.stance,
                recommended_action=action,
                recommended_size_scale=ONE,
                primary_model=primary_summary,
                secondary_model=secondary_summary,
                rationale_zh=(
                    f"{self._primary_label} 与 {self._secondary_label} 方向一致"
                    f"（{primary_summary.stance}），批准标准仓位"
                ),
            )

        # 方向直接对立（bullish vs bearish）-> 强制观望 hold
        if {primary_summary.stance, secondary_summary.stance} == {"bullish", "bearish"}:
            return CrossValidationVerdict(
                symbol=symbol,
                cross_validation_enabled=True,
                consensus_status="diverged",
                final_stance="neutral",
                recommended_action="hold",
                recommended_size_scale=ZERO,
                primary_model=primary_summary,
                secondary_model=secondary_summary,
                rationale_zh=(
                    f"{self._primary_label}（{primary_summary.stance}）与 "
                    f"{self._secondary_label}（{secondary_summary.stance}）出现方向冲突，自动降级为观望"
                ),
            )

        # 一方偏方向、另一方观望或置信度偏低 -> 自动缩减仓位至 0.40
        dominant = (
            primary_summary.stance
            if primary_summary.stance in {"bullish", "bearish"}
            else secondary_summary.stance
        )
        if dominant in {"bullish", "bearish"} and max(
            primary_summary.confidence, secondary_summary.confidence
        ) >= self._min_conf:
            action = "open_long" if dominant == "bullish" else "open_short"
            return CrossValidationVerdict(
                symbol=symbol,
                cross_validation_enabled=True,
                consensus_status="partial_agreement",
                final_stance=dominant,
                recommended_action=action,
                recommended_size_scale=Decimal("0.40"),
                primary_model=primary_summary,
                secondary_model=secondary_summary,
                rationale_zh="双模型未达成完全同向高置信共识，已自动将建议仓位系数下调至 0.40",
            )

        return CrossValidationVerdict(
            symbol=symbol,
            cross_validation_enabled=True,
            consensus_status="diverged",
            final_stance="neutral",
            recommended_action="hold",
            recommended_size_scale=ZERO,
            primary_model=primary_summary,
            secondary_model=secondary_summary,
            rationale_zh="双模型均保持谨慎或置信度不足，保持观望",
        )


@dataclass(frozen=True, slots=True)
class KnowledgeDocumentChunk:
    """RAG 知识库中的单个检索文档切片。"""

    source_id: str
    source_type: str  # exchange_doc | strategy_guide | playbook | user_review
    title: str
    content: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RagCitation:
    """RAG 回答附带的可追溯来源引用。"""

    source_id: str
    source_type: str
    title: str
    excerpt: str
    relevance_score: Decimal


@dataclass(frozen=True, slots=True)
class RagQueryResponse:
    """带引用溯源的 RAG 问答输出。"""

    query: str
    answer: str
    citations: tuple[RagCitation, ...]
    used_llm: bool = False


def _tokenize_bilingual(text: str) -> set[str]:
    lowered = text.lower()
    tokens: set[str] = set()
    # 英文/数字词元
    for word in re.findall(r"[a-z0-9_/-]{2,}", lowered):
        tokens.add(word)
    # 中文双字切片与单字补充，兼顾短词与专业术语
    cjk_seqs = re.findall(r"[\u4e00-\u9fff]+", lowered)
    for seq in cjk_seqs:
        for ch in seq:
            tokens.add(ch)
        for i in range(len(seq) - 1):
            tokens.add(seq[i : i + 2])
    return tokens


class AiRagKnowledgeBase:
    """检索增强生成（RAG）知识库：索引交易所文档、策略说明、市场剧本与用户个人复盘。"""

    def __init__(self, chunks: list[KnowledgeDocumentChunk] | None = None) -> None:
        self._chunks: list[KnowledgeDocumentChunk] = list(chunks or [])
        self._chunk_tokens: list[set[str]] = [
            _tokenize_bilingual(f"{c.title} {' '.join(c.tags)} {c.content}") for c in self._chunks
        ]

    @classmethod
    def build_default_corpus(
        cls,
        *,
        docs_root: Path | None = None,
        user_reviews: list[tuple[str, str, str]] | None = None,
    ) -> "AiRagKnowledgeBase":
        """自动构建涵盖交易所规则、策略库说明、市场剧本与个人复盘的默认知识库。"""
        chunks: list[KnowledgeDocumentChunk] = []

        # 1. docs/exchanges.md 官方规则与地址摘要
        candidate_doc = (
            (docs_root / "exchanges.md")
            if docs_root is not None
            else Path(__file__).resolve().parents[5] / "docs" / "exchanges.md"
        )
        if candidate_doc.exists():
            raw = candidate_doc.read_text(encoding="utf-8", errors="ignore")
            sections = re.split(r"\n(?=##\s+)", raw)
            for idx, sec in enumerate(sections):
                lines = [ln.strip() for ln in sec.strip().splitlines() if ln.strip()]
                if not lines:
                    continue
                heading = lines[0].lstrip("#").strip()
                body = "\n".join(lines[1:])[:1200]
                if body:
                    chunks.append(
                        KnowledgeDocumentChunk(
                            source_id=f"exchange_doc:{idx + 1}",
                            source_type="exchange_doc",
                            title=f"交易所文档 · {heading}",
                            content=body,
                            tags=("exchange", heading.lower()),
                        )
                    )

        # 2. 策略注册表说明（覆盖全部 EventDriven 与 BaseStrategy 注册策略）
        for s_item in get_strategy_registry().list_strategies():
            code = str(s_item.get("key", ""))
            name = str(s_item.get("name", code))
            category = str(s_item.get("category", ""))
            tiers = ",".join(str(t) for t in (s_item.get("allowed_earn_tiers") or ()))
            regimes = ",".join(str(r) for r in (s_item.get("suitable_regimes") or ()))
            desc = str(s_item.get("description", ""))
            chunks.append(
                KnowledgeDocumentChunk(
                    source_id=f"strategy:{code}",
                    source_type="strategy_guide",
                    title=f"策略指南 · {name}",
                    content=(
                        f"策略: {name} ({code}) | 分类: {category} | "
                        f"适用方案: {tiers} | 适用行情: {regimes} | 说明: {desc}"
                    ),
                    tags=(code, category),
                )
            )

        # 3. 市场情景剧本
        for pb in MARKET_PLAYBOOKS.values():
            weights_desc = ", ".join(str(w.get("strategy_key", "")) for w in pb.strategy_weights)
            pb_text = (
                f"情景: {pb.name_zh} ({pb.code}) | {pb.subtitle_zh} | "
                f"风险提示: {pb.risk_warning_zh} | 组合建议: {weights_desc}"
            )
            chunks.append(
                KnowledgeDocumentChunk(
                    source_id=f"playbook:{pb.code}",
                    source_type="playbook",
                    title=f"市场剧本 · {pb.name_zh}",
                    content=pb_text,
                    tags=(pb.code, "playbook", pb.recommended_scheme.value),
                )
            )

        # 4. 用户个人复盘记录
        if user_reviews:
            for rid, title, content in user_reviews:
                chunks.append(
                    KnowledgeDocumentChunk(
                        source_id=f"user_review:{rid}",
                        source_type="user_review",
                        title=title,
                        content=content,
                        tags=("review", "personal"),
                    )
                )

        return cls(chunks=chunks)

    def add_chunk(self, chunk: KnowledgeDocumentChunk) -> None:
        self._chunks.append(chunk)
        self._chunk_tokens.append(
            _tokenize_bilingual(f"{chunk.title} {' '.join(chunk.tags)} {chunk.content}")
        )

    def search(self, query: str, *, top_k: int = 4) -> list[RagCitation]:
        """基于双语词元交并比检索最相关的知识片段。"""
        q_tokens = _tokenize_bilingual(query)
        if not q_tokens or not self._chunks:
            return []

        scored: list[tuple[Decimal, KnowledgeDocumentChunk]] = []
        for chunk, doc_tokens in zip(self._chunks, self._chunk_tokens, strict=True):
            overlap = len(q_tokens & doc_tokens)
            if overlap == 0:
                continue
            title_tokens = _tokenize_bilingual(chunk.title)
            title_bonus = len(q_tokens & title_tokens) * 2
            denom = max(1.0, math.sqrt(float(len(q_tokens) * len(doc_tokens))))
            score_raw = (overlap + title_bonus) / denom
            scored.append((Decimal(f"{score_raw:.4f}"), chunk))

        scored.sort(key=lambda item: item[0], reverse=True)
        citations: list[RagCitation] = []
        for score, chunk in scored[: max(1, top_k)]:
            citations.append(
                RagCitation(
                    source_id=chunk.source_id,
                    source_type=chunk.source_type,
                    title=chunk.title,
                    excerpt=chunk.content[:220],
                    relevance_score=score,
                )
            )
        return citations

    async def answer_with_citations(
        self,
        query: str,
        *,
        top_k: int = 4,
        llm_client: LLMClientProtocol | None = None,
    ) -> RagQueryResponse:
        """检索知识片段并生成附带引用标注的中文解答。"""
        citations = self.search(query, top_k=top_k)
        if not citations:
            return RagQueryResponse(
                query=query,
                answer="知识库中未检索到直接匹配的规则或策略说明，请尝试补充交易所或策略关键词。",
                citations=(),
                used_llm=False,
            )

        if llm_client is not None:
            context_lines = [
                f"[{c.source_id}] {c.title}: {c.excerpt}" for c in citations
            ]
            raw = await llm_client.complete(
                system_prompt=(
                    "你是 AlphaLynx 灵犀问答助手。严格依据给定知识片段回答问题，"
                    "每条核心结论后用 [source_id] 标明来源，禁止编造数据或承诺稳赚收益。"
                ),
                user_prompt=f"问题：{query}\n\n参考资料：\n" + "\n".join(context_lines),
                temperature=0.1,
            )
            return RagQueryResponse(
                query=query,
                answer=raw.strip(),
                citations=tuple(citations),
                used_llm=True,
            )

        bullets = [f"- [{c.source_id}] **{c.title}**：{c.excerpt}" for c in citations]
        return RagQueryResponse(
            query=query,
            answer="根据平台知识库与文档检索结果，为你整理如下依据：\n" + "\n".join(bullets),
            citations=tuple(citations),
            used_llm=False,
        )


@dataclass(frozen=True, slots=True)
class ShadowControlTrackMetrics:
    """单组对照实验（AI 增强组 或 纯规则对照组）运行绩效输入。"""

    gross_return_pct: Decimal
    trading_fees_usdt: Decimal
    ai_token_cost_usdt: Decimal
    sharpe_ratio: Decimal
    max_drawdown_pct: Decimal
    trades_count: int


@dataclass(frozen=True, slots=True)
class ShadowControlEvaluation:
    """AI vs 无 AI 纯规则对照组收益差与自动降权决策结果。"""

    bot_id: str
    ai_net_return_pct: Decimal
    rule_net_return_pct: Decimal
    net_alpha_pct: Decimal
    delta_sharpe: Decimal
    ai_outperforms: bool
    auto_deweighted: bool
    recommended_ai_weight: Decimal
    alert_message_zh: str | None


class NoAiShadowControlEvaluator:
    """无 AI 对照组（Shadow Control Group）自动评估器。"""

    @staticmethod
    def evaluate(
        *,
        bot_id: str,
        initial_capital_usdt: Decimal,
        ai_track: ShadowControlTrackMetrics,
        rule_only_track: ShadowControlTrackMetrics,
        min_sample_trades: int = 5,
    ) -> ShadowControlEvaluation:
        if initial_capital_usdt <= ZERO:
            raise ValidationError("评估基准资金 initial_capital_usdt 必须大于 0")

        ai_cost_pct = (
            ((ai_track.trading_fees_usdt + ai_track.ai_token_cost_usdt) / initial_capital_usdt)
            * HUNDRED
        )
        rule_cost_pct = (rule_only_track.trading_fees_usdt / initial_capital_usdt) * HUNDRED

        ai_net = (ai_track.gross_return_pct - ai_cost_pct).quantize(Decimal("0.01"))
        rule_net = (rule_only_track.gross_return_pct - rule_cost_pct).quantize(Decimal("0.01"))
        net_alpha = (ai_net - rule_net).quantize(Decimal("0.01"))
        delta_sharpe = (ai_track.sharpe_ratio - rule_only_track.sharpe_ratio).quantize(
            Decimal("0.0001")
        )

        # 交易笔数不足时不草率降权，维持标准观测权重
        if min(ai_track.trades_count, rule_only_track.trades_count) < min_sample_trades:
            return ShadowControlEvaluation(
                bot_id=bot_id,
                ai_net_return_pct=ai_net,
                rule_net_return_pct=rule_net,
                net_alpha_pct=net_alpha,
                delta_sharpe=delta_sharpe,
                ai_outperforms=True,
                auto_deweighted=False,
                recommended_ai_weight=ONE,
                alert_message_zh=(
                    f"对照样本不足 {min_sample_trades} 笔，暂保持 AI 当前辅助权重并继续平行观察"
                ),
            )

        outperforms = net_alpha > ZERO and delta_sharpe > ZERO
        if outperforms:
            return ShadowControlEvaluation(
                bot_id=bot_id,
                ai_net_return_pct=ai_net,
                rule_net_return_pct=rule_net,
                net_alpha_pct=net_alpha,
                delta_sharpe=delta_sharpe,
                ai_outperforms=True,
                auto_deweighted=False,
                recommended_ai_weight=ONE,
                alert_message_zh=None,
            )

        # 未能跑赢纯规则（净超额收益 <= 0 或夏普未提升）：自动降权并发送告警
        new_weight = ZERO if net_alpha <= Decimal("-2.00") else Decimal("0.25")
        alert = (
            f"无 AI 对照组告警：扣除交易费与 Token 成本后，AI 组净收益 ({ai_net}%) 未能跑赢纯规则组"
            f" ({rule_net}%)，net_alpha={net_alpha}% / delta_sharpe={delta_sharpe}。"
            f"系统已自动将 AI 信号权重降为 {new_weight}。"
        )
        logger.warning(
            "no_ai_shadow_control_deweighted",
            bot_id=bot_id,
            net_alpha_pct=str(net_alpha),
            delta_sharpe=str(delta_sharpe),
            new_weight=str(new_weight),
        )
        return ShadowControlEvaluation(
            bot_id=bot_id,
            ai_net_return_pct=ai_net,
            rule_net_return_pct=rule_net,
            net_alpha_pct=net_alpha,
            delta_sharpe=delta_sharpe,
            ai_outperforms=False,
            auto_deweighted=True,
            recommended_ai_weight=new_weight,
            alert_message_zh=alert,
        )
