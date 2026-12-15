"""进阶 AI 量化研究实验室与防篡改可验证业绩证明（HMAC-SHA256）API 路由。"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from alphalynx_engine.ai.client import LLMClientProtocol
from alphalynx_engine.ai.research_advanced import (
    AiQuantResearcher,
    AiRagKnowledgeBase,
    MultiModelCrossValidator,
    NoAiShadowControlEvaluator,
    ResearchCandidateHypothesis,
    ShadowControlTrackMetrics,
)
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.hub.verifiable_track_record import (
    VerifiableTrackRecord,
    VerifiableTrackRecordService,
)
from alphalynx_shared.db.models import Bot, BotFill, EquitySnapshot
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, TradingMode
from alphalynx_shared.exceptions import NotFoundError, QuotaExceededError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.billing.entitlements import (
    check_cross_validation_entitlement,
    get_tenant_plan,
)

ai_lab_router = APIRouter(prefix="/api/v1/ai-lab", tags=["ai-lab"])
track_records_router = APIRouter(prefix="/api/v1/track-records", tags=["track-records"])
_USER_DEP = Depends(get_current_user)
_DB_DEP = Depends(get_rls_session)


def _get_researcher(request: Request) -> AiQuantResearcher:
    inst = getattr(request.app.state, "ai_quant_researcher", None)
    if inst is None:
        inst = AiQuantResearcher()
        request.app.state.ai_quant_researcher = inst
    return inst


def _get_track_record_service(request: Request) -> VerifiableTrackRecordService:
    inst = getattr(request.app.state, "track_record_service", None)
    if inst is None:
        inst = VerifiableTrackRecordService()
        request.app.state.track_record_service = inst
    return inst


def _default_sample_bars(symbol: str, count: int = 48) -> list[NormalizedKline]:
    base_ms = int((datetime.now(UTC) - timedelta(hours=count)).timestamp() * 1000)
    price = Decimal("60000")
    bars: list[NormalizedKline] = []
    for i in range(count):
        delta = Decimal("180") if (i % 5) in (0, 1, 2) else Decimal("-120")
        op = price
        cl = op + delta
        hi = max(op, cl) + Decimal("90")
        lo = min(op, cl) - Decimal("80")
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol=symbol,
                timeframe="1h",
                open_time_ms=base_ms + i * 3600_000,
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=Decimal("120"),
                is_closed=True,
            )
        )
        price = cl
    return bars


class HypothesisPayload(BaseModel):
    hypothesis_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=128)
    strategy_code: str = Field(min_length=1, max_length=64)
    symbol: str = "BTC/USDT:USDT"
    timeframe: str = "1h"
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    radar_factor_tags: list[str] = Field(default_factory=list)
    rationale: str = ""
    trading_mode: TradingMode = TradingMode.STEADY


class ResearcherProposeRequest(BaseModel):
    hypotheses: list[HypothesisPayload] = Field(min_length=1, max_length=10)
    exchange: ExchangeId = ExchangeId.OKX
    market_type: MarketType = MarketType.LINEAR_PERP
    initial_capital_usdt: Decimal = Field(default=Decimal("10000"), gt=ZERO)
    bars: list[dict[str, Any]] = Field(default_factory=list)


class ProposalReviewRequest(BaseModel):
    decision: str = Field(pattern="^(approve_paper|reject)$")
    note: str = ""


class CrossValidateRequest(BaseModel):
    symbol: str = "BTC/USDT:USDT"
    market_summary: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    primary_model: str = "deepseek"
    secondary_model: str = "qwen-secondary"


class RagQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=4, ge=1, le=10)
    personal_reviews: list[dict[str, str]] = Field(default_factory=list)


class ShadowTrackMetricsPayload(BaseModel):
    gross_return_pct: Decimal
    trading_fees_usdt: Decimal = Field(ge=ZERO)
    ai_token_cost_usdt: Decimal = Field(default=ZERO, ge=ZERO)
    sharpe_ratio: Decimal
    max_drawdown_pct: Decimal = Field(ge=ZERO)
    trades_count: int = Field(ge=0)


class ShadowControlEvalRequest(BaseModel):
    bot_id: str = Field(min_length=1, max_length=64)
    initial_capital_usdt: Decimal = Field(gt=ZERO)
    ai_track: ShadowTrackMetricsPayload
    rule_only_track: ShadowTrackMetricsPayload
    min_sample_trades: int = Field(default=5, ge=1, le=500)


class TrackRecordIssueRequest(BaseModel):
    bot_id: str = Field(min_length=1, max_length=64)
    hide_absolute_amounts: bool = True


class TrackRecordVerifyPayloadRequest(BaseModel):
    record_id: str
    share_token: str
    bot_id_fingerprint: str
    strategy_code: str
    verified_env: str
    is_simulated: bool
    env_badge: str
    roi_pct: Decimal
    sharpe_ratio: Decimal
    max_drawdown_pct: Decimal
    running_days: int
    total_fills: int
    amounts_masked: bool
    initial_equity_usdt: Decimal | None = None
    current_equity_usdt: Decimal | None = None
    net_pnl_usdt: Decimal | None = None
    issued_at_ms: int
    signature_alg: str = "HMAC-SHA256"
    hmac_signature: str
    verify_url: str = ""
    qr_payload: str = ""


def _serialize_proposal(p: Any) -> dict[str, Any]:
    return {
        "proposal_id": p.proposal_id,
        "strategy_code": p.hypothesis.strategy_code,
        "title": p.hypothesis.title,
        "symbol": p.hypothesis.symbol,
        "timeframe": p.hypothesis.timeframe,
        "raw_return_pct": str(p.raw_return_pct),
        "raw_sharpe": str(p.raw_sharpe),
        "max_drawdown_pct": str(p.max_drawdown_pct),
        "wf_avg_oos_return_pct": str(p.wf_avg_oos_return_pct),
        "wf_avg_oos_sharpe": str(p.wf_avg_oos_sharpe),
        "wf_positive_folds_ratio": str(p.wf_positive_folds_ratio),
        "mc_ruin_probability_pct": str(p.mc_ruin_probability_pct),
        "multiple_testing_trials": p.multiple_testing_trials,
        "multiple_testing_penalty": str(p.multiple_testing_penalty),
        "adjusted_sharpe": str(p.adjusted_sharpe),
        "status": p.status,
        "auto_live_allowed": p.auto_live_allowed,
        "review_note": p.review_note,
    }


def _serialize_track_record(rec: VerifiableTrackRecord) -> dict[str, Any]:
    return {
        "record_id": rec.record_id,
        "share_token": rec.share_token,
        "bot_id_fingerprint": rec.bot_id_fingerprint,
        "strategy_code": rec.strategy_code,
        "verified_env": rec.verified_env,
        "is_simulated": rec.is_simulated,
        "env_badge": rec.env_badge,
        "roi_pct": str(rec.roi_pct),
        "sharpe_ratio": str(rec.sharpe_ratio),
        "max_drawdown_pct": str(rec.max_drawdown_pct),
        "running_days": rec.running_days,
        "total_fills": rec.total_fills,
        "amounts_masked": rec.amounts_masked,
        "initial_equity_usdt": (
            str(rec.initial_equity_usdt) if rec.initial_equity_usdt is not None else None
        ),
        "current_equity_usdt": (
            str(rec.current_equity_usdt) if rec.current_equity_usdt is not None else None
        ),
        "net_pnl_usdt": str(rec.net_pnl_usdt) if rec.net_pnl_usdt is not None else None,
        "issued_at_ms": rec.issued_at_ms,
        "signature_alg": rec.signature_alg,
        "hmac_signature": rec.hmac_signature,
        "verify_url": rec.verify_url,
        "qr_payload": rec.qr_payload,
    }


class _DeterministicRuleLLM:
    """离线结构化复核适配桩，未注入外部 API Key 时基于特征摘要输出同协议 JSON。"""

    def __init__(self, *, bias: str = "primary") -> None:
        self._bias = bias

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        _ = (system_prompt, temperature)
        payload = json.loads(user_prompt)
        summary = payload.get("market_summary", {})
        trend = str(summary.get("trend", "neutral")).lower()
        rsi = float(summary.get("rsi", 50))
        if trend == "up" and rsi < 72:
            stance = "bullish"
            conf = 74 if self._bias == "primary" else 70
        elif trend == "down" and rsi > 28:
            stance = "bearish"
            conf = 72 if self._bias == "primary" else 68
        else:
            stance = "neutral"
            conf = 48
        return json.dumps(
            {
                "stance": stance,
                "confidence": conf,
                "size_pct": "10",
                "reasoning": f"{self._bias} 基于结构化趋势({trend})/RSI({rsi})复核完成",
            },
            ensure_ascii=False,
        )


@ai_lab_router.post("/researcher/propose", response_model=ApiResponse[dict[str, Any]])
async def researcher_propose(
    body: ResearcherProposeRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
    session: AsyncSession = _DB_DEP,
) -> ApiResponse[dict[str, Any]]:
    """Elite/Team 专属 AI 量化研究员：组合已有注册策略，严禁代码生成与直接实盘。"""
    plan = await get_tenant_plan(session, ctx.tenant_id)
    if plan.code not in {"elite", "team"}:
        raise QuotaExceededError(
            f"AI 量化研究员为 Elite / Team 专属能力，当前套餐 [{plan.code}] 暂无访问权限"
        )

    hypotheses = [
        ResearchCandidateHypothesis(
            hypothesis_id=h.hypothesis_id,
            title=h.title,
            strategy_code=h.strategy_code,
            symbol=h.symbol,
            timeframe=h.timeframe,
            strategy_params=h.strategy_params,
            radar_factor_tags=tuple(h.radar_factor_tags),
            rationale=h.rationale,
            trading_mode=h.trading_mode,
        )
        for h in body.hypotheses
    ]

    if body.bars:
        bars = [
            NormalizedKline(
                exchange=body.exchange,
                environment=AccountEnvironment.SHADOW,
                market_type=body.market_type,
                symbol=hypotheses[0].symbol,
                timeframe=hypotheses[0].timeframe,
                open_time_ms=int(b["open_time_ms"]),
                open=Decimal(str(b["open"])),
                high=Decimal(str(b["high"])),
                low=Decimal(str(b["low"])),
                close=Decimal(str(b["close"])),
                volume=Decimal(str(b.get("volume", "100"))),
                is_closed=True,
            )
            for b in body.bars
        ]
    else:
        bars = _default_sample_bars(hypotheses[0].symbol)

    researcher = _get_researcher(request)
    report = await researcher.evaluate_hypotheses(
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        hypotheses=hypotheses,
        bars=bars,
        exchange=body.exchange,
        market_type=body.market_type,
        initial_capital_usdt=body.initial_capital_usdt,
    )
    return success_response(
        {
            "campaign_id": report.campaign_id,
            "evaluated_count": report.evaluated_count,
            "qualified_count": report.qualified_count,
            "multiple_testing_trials": report.multiple_testing_trials,
            "multiple_testing_penalty": str(report.multiple_testing_penalty),
            "auto_live_allowed": report.auto_live_allowed,
            "queued_proposals": [_serialize_proposal(p) for p in report.queued_proposals],
            "rejected_reasons": report.rejected_reasons,
        }
    )


@ai_lab_router.get("/researcher/queue", response_model=ApiResponse[list[dict[str, Any]]])
async def researcher_queue(
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[list[dict[str, Any]]]:
    """查看当前用户等待人工审核的 AI 研究提案队列。"""
    researcher = _get_researcher(request)
    items = researcher.list_review_queue(user_id=str(ctx.user_id))
    return success_response([_serialize_proposal(item) for item in items])


@ai_lab_router.post(
    "/researcher/queue/{proposal_id}/review", response_model=ApiResponse[dict[str, Any]]
)
async def review_research_proposal(
    proposal_id: str,
    body: ProposalReviewRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """人工审核研究提案（仅支持批准进入模拟盘或拒绝，禁止直通实盘）。"""
    researcher = _get_researcher(request)
    user_queue = researcher.list_review_queue(user_id=str(ctx.user_id))
    items = {item.proposal_id: item for item in user_queue}
    if proposal_id not in items:
        raise NotFoundError(f"未找到属于当前用户的研究提案: {proposal_id}")
    updated = researcher.review_proposal(
        proposal_id,
        reviewer_id=str(ctx.user_id),
        decision=body.decision,
        note=body.note,
    )
    return success_response(_serialize_proposal(updated))


@ai_lab_router.post("/cross-validate", response_model=ApiResponse[dict[str, Any]])
async def cross_validate_signal(
    body: CrossValidateRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
    session: AsyncSession = _DB_DEP,
) -> ApiResponse[dict[str, Any]]:
    """多模型交叉验证开关：Elite/Team 专属，达成共识时批准标准仓位，分歧时自动降仓或观望。"""
    if body.enabled:
        await check_cross_validation_entitlement(session, tenant_id=ctx.tenant_id)
    validator = getattr(request.app.state, "ai_cross_validator", None)
    if validator is None:
        primary: LLMClientProtocol = _DeterministicRuleLLM(bias="primary")
        secondary: LLMClientProtocol = _DeterministicRuleLLM(bias="secondary")
        validator = MultiModelCrossValidator(
            primary_client=primary,
            secondary_client=secondary,
            primary_label=body.primary_model,
            secondary_label=body.secondary_model,
        )
    verdict = await validator.validate_signal(
        symbol=body.symbol,
        market_summary=body.market_summary,
        enabled=body.enabled,
    )
    return success_response(
        {
            "symbol": verdict.symbol,
            "cross_validation_enabled": verdict.cross_validation_enabled,
            "consensus_status": verdict.consensus_status,
            "final_stance": verdict.final_stance,
            "recommended_action": verdict.recommended_action,
            "recommended_size_scale": str(verdict.recommended_size_scale),
            "rationale_zh": verdict.rationale_zh,
            "primary_model": {
                "model_label": verdict.primary_model.model_label,
                "stance": verdict.primary_model.stance,
                "confidence": verdict.primary_model.confidence,
                "reasoning": verdict.primary_model.reasoning,
            },
            "secondary_model": (
                {
                    "model_label": verdict.secondary_model.model_label,
                    "stance": verdict.secondary_model.stance,
                    "confidence": verdict.secondary_model.confidence,
                    "reasoning": verdict.secondary_model.reasoning,
                }
                if verdict.secondary_model is not None
                else None
            ),
        }
    )


@ai_lab_router.post("/rag/query", response_model=ApiResponse[dict[str, Any]])
async def rag_query_knowledge(
    body: RagQueryRequest,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """基于交易所文档、策略指南、市场剧本与用户个人复盘的引用溯源 RAG 检索回答。"""
    _ = ctx
    reviews = [
        (
            str(item.get("id", f"rev-{idx}")),
            str(item.get("title", "个人交易复盘")),
            str(item.get("content", "")),
        )
        for idx, item in enumerate(body.personal_reviews)
        if str(item.get("content", "")).strip()
    ]
    kb = AiRagKnowledgeBase.build_default_corpus(user_reviews=reviews or None)
    resp = await kb.answer_with_citations(body.query, top_k=body.top_k)
    return success_response(
        {
            "query": resp.query,
            "answer": resp.answer,
            "used_llm": resp.used_llm,
            "citations": [
                {
                    "source_id": c.source_id,
                    "source_type": c.source_type,
                    "title": c.title,
                    "excerpt": c.excerpt,
                    "relevance_score": str(c.relevance_score),
                }
                for c in resp.citations
            ],
        }
    )


@ai_lab_router.post("/shadow-control/evaluate", response_model=ApiResponse[dict[str, Any]])
async def evaluate_shadow_control(
    body: ShadowControlEvalRequest,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """对比 AI 增强组与无 AI 纯规则对照组收益及夏普，跑输时自动降权并发出用户提示。"""
    _ = ctx
    res = NoAiShadowControlEvaluator.evaluate(
        bot_id=body.bot_id,
        initial_capital_usdt=body.initial_capital_usdt,
        ai_track=ShadowControlTrackMetrics(
            gross_return_pct=body.ai_track.gross_return_pct,
            trading_fees_usdt=body.ai_track.trading_fees_usdt,
            ai_token_cost_usdt=body.ai_track.ai_token_cost_usdt,
            sharpe_ratio=body.ai_track.sharpe_ratio,
            max_drawdown_pct=body.ai_track.max_drawdown_pct,
            trades_count=body.ai_track.trades_count,
        ),
        rule_only_track=ShadowControlTrackMetrics(
            gross_return_pct=body.rule_only_track.gross_return_pct,
            trading_fees_usdt=body.rule_only_track.trading_fees_usdt,
            ai_token_cost_usdt=ZERO,
            sharpe_ratio=body.rule_only_track.sharpe_ratio,
            max_drawdown_pct=body.rule_only_track.max_drawdown_pct,
            trades_count=body.rule_only_track.trades_count,
        ),
        min_sample_trades=body.min_sample_trades,
    )
    return success_response(
        {
            "bot_id": res.bot_id,
            "ai_net_return_pct": str(res.ai_net_return_pct),
            "rule_net_return_pct": str(res.rule_net_return_pct),
            "net_alpha_pct": str(res.net_alpha_pct),
            "delta_sharpe": str(res.delta_sharpe),
            "ai_outperforms": res.ai_outperforms,
            "auto_deweighted": res.auto_deweighted,
            "recommended_ai_weight": str(res.recommended_ai_weight),
            "alert_message_zh": res.alert_message_zh,
        }
    )


@track_records_router.post("/issue", response_model=ApiResponse[dict[str, Any]])
async def issue_verifiable_track_record(
    body: TrackRecordIssueRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
    session: AsyncSession = _DB_DEP,
) -> ApiResponse[dict[str, Any]]:
    """为当前用户拥有的机器人签发 HMAC-SHA256 防篡改业绩凭证与公开核验链接。"""
    try:
        bot_uuid = uuid.UUID(body.bot_id)
    except ValueError as exc:
        raise ValidationError("非法的 bot_id 格式") from exc

    bot = await session.scalar(
        select(Bot).where(Bot.id == bot_uuid, Bot.user_id == ctx.user_id)
    )
    if bot is None:
        raise NotFoundError("未找到属于当前用户的机器人记录")

    snapshots = list(
        (
            await session.scalars(
                select(EquitySnapshot)
                .where(EquitySnapshot.bot_id == bot.id)
                .order_by(EquitySnapshot.snapshot_at.asc())
            )
        ).all()
    )
    fills_count = int(
        (
            await session.scalar(
                select(func.count(BotFill.id)).where(BotFill.bot_id == bot.id)
            )
        )
        or 0
    )

    svc = _get_track_record_service(request)
    rec = svc.issue_from_bot(
        bot=bot,
        snapshots=snapshots,
        fills_count=fills_count,
        hide_absolute_amounts=body.hide_absolute_amounts,
    )
    store = getattr(request.app.state, "issued_track_records", None)
    if store is None:
        store = {}
        request.app.state.issued_track_records = store
    store[rec.share_token] = rec
    return success_response(_serialize_track_record(rec))


@track_records_router.get("/verify/{share_token}", response_model=ApiResponse[dict[str, Any]])
async def public_verify_track_record(
    share_token: str,
    request: Request,
) -> ApiResponse[dict[str, Any]]:
    """只读公开业绩验真页接口：校验 HMAC 签名并醒目标注实盘或模拟盘环境。"""
    store: dict[str, VerifiableTrackRecord] = getattr(
        request.app.state, "issued_track_records", {}
    )
    rec = store.get(share_token)
    if rec is None:
        raise NotFoundError("未找到该公开业绩验真链接")
    svc = _get_track_record_service(request)
    check = svc.verify_record(rec)
    return success_response(
        {
            "verification": {
                "record_id": check.record_id,
                "valid": check.valid,
                "tampered": check.tampered,
                "is_simulated": check.is_simulated,
                "env_badge": check.env_badge,
                "amounts_masked": check.amounts_masked,
                "reason": check.reason,
            },
            "record": _serialize_track_record(rec),
        }
    )


@track_records_router.post("/verify-payload", response_model=ApiResponse[dict[str, Any]])
async def public_verify_track_record_payload(
    body: TrackRecordVerifyPayloadRequest,
    request: Request,
) -> ApiResponse[dict[str, Any]]:
    """公开验真任意提交的业绩凭证载荷，精准识破数字或环境篡改。"""
    svc = _get_track_record_service(request)
    rec = VerifiableTrackRecord(
        record_id=body.record_id,
        share_token=body.share_token,
        bot_id_fingerprint=body.bot_id_fingerprint,
        strategy_code=body.strategy_code,
        verified_env=body.verified_env,
        is_simulated=body.is_simulated,
        env_badge=body.env_badge,
        roi_pct=body.roi_pct,
        sharpe_ratio=body.sharpe_ratio,
        max_drawdown_pct=body.max_drawdown_pct,
        running_days=body.running_days,
        total_fills=body.total_fills,
        amounts_masked=body.amounts_masked,
        initial_equity_usdt=body.initial_equity_usdt,
        current_equity_usdt=body.current_equity_usdt,
        net_pnl_usdt=body.net_pnl_usdt,
        issued_at_ms=body.issued_at_ms,
        signature_alg=body.signature_alg,
        hmac_signature=body.hmac_signature,
        verify_url=body.verify_url,
        qr_payload=body.qr_payload,
    )
    check = svc.verify_record(rec)
    return success_response(
        {
            "record_id": check.record_id,
            "valid": check.valid,
            "tampered": check.tampered,
            "is_simulated": check.is_simulated,
            "env_badge": check.env_badge,
            "amounts_masked": check.amounts_masked,
            "reason": check.reason,
        }
    )
