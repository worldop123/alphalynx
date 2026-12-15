"""一站式模板与情景剧本中心 API 路由（资金测评、剧本、150+模板、AI人设、自动化与实证）。"""

from decimal import Decimal
from typing import Any

from alphalynx_engine.templates import (
    AI_EXPERT_PERSONAS,
    MARKET_PLAYBOOKS,
    OFFICIAL_TEMPLATE_CATALOG,
    QUIZ_QUESTIONS,
    RISK_AND_AUTOMATION_TEMPLATES,
    TemplateEvidenceEvaluator,
    adapt_template_for_capital,
    apply_market_playbook,
    evaluate_capital_quiz,
    get_template_by_id,
)
from alphalynx_shared.db.models import AuditLog
from alphalynx_shared.enums import RoleCode
from alphalynx_shared.exceptions import NotFoundError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.rate_limit import get_client_ip
from alphalynx_api.rbac import require_admin_totp, require_roles

templates_router = APIRouter(prefix="/api/v1/templates", tags=["templates-hub"])
admin_templates_router = APIRouter(prefix="/api/admin/v1/templates", tags=["admin-templates-hub"])

_USER_DEP = Depends(get_current_user)
_RLS_DEP = Depends(get_rls_session)
_ADMIN_OP_DEP = Depends(require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR))
_ADMIN_2FA_DEP = Depends(require_admin_totp)


class QuizEvaluationRequest(BaseModel):
    capital_tier: str = "starter_500"
    max_drawdown_tolerance: str = "low"
    horizon: str = "medium"
    monitoring_frequency: str = "daily"
    risk_style: str = "all_weather_barbell"
    capital_usdt: Decimal | None = Field(default=None, gt=ZERO)


class PlaybookApplyRequest(BaseModel):
    capital_usdt: Decimal = Field(gt=ZERO)


class TemplateAdaptRequest(BaseModel):
    available_capital_usdt: Decimal = Field(ge=ZERO)
    min_notional_usdt: Decimal = Field(default=Decimal("5"), gt=ZERO)


class TemplateEvidenceEvaluateRequest(BaseModel):
    template_id: str
    rolling_90d_return_pct: Decimal
    rolling_365d_return_pct: Decimal
    rolling_90d_drawdown_pct: Decimal = Field(ge=ZERO)
    historical_max_drawdown_pct: Decimal = Field(gt=ZERO)
    rolling_90d_sharpe: Decimal
    walk_forward_score: Decimal = Field(ge=ZERO, le=Decimal("1"))
    shadow_30d_return_pct: Decimal
    shadow_drawdown_pct: Decimal = Field(ge=ZERO)
    shadow_live_days: int = Field(default=30, ge=0)


@templates_router.get("/quiz/questions", response_model=ApiResponse[list[dict[str, Any]]])
async def get_capital_quiz_questions() -> ApiResponse[list[dict[str, Any]]]:
    """获取 5 题资金人格测评问卷。"""
    return success_response(QUIZ_QUESTIONS)


@templates_router.post("/quiz/evaluate", response_model=ApiResponse[dict[str, Any]])
async def submit_capital_quiz(body: QuizEvaluationRequest) -> ApiResponse[dict[str, Any]]:
    """根据 5 题测评评估匹配 L0–L4/S1/S2 赚U方案、历史回撤提示及推荐模板组合。"""
    res = evaluate_capital_quiz(body.model_dump(exclude_none=True))
    return success_response(
        {
            "recommended_scheme": res.recommended_scheme.value,
            "scheme_label_zh": res.scheme_label_zh,
            "tier_label": res.tier_label,
            "trading_mode": res.trading_mode.value,
            "historical_drawdown_range_pct": res.historical_drawdown_range_pct,
            "risk_sources_zh": res.risk_sources_zh,
            "drawdown_boundary_zh": res.drawdown_boundary_zh,
            "requires_risk_disclosure": res.requires_risk_disclosure,
            "capital_tier": res.capital_tier,
            "recommended_template_ids": list(res.recommended_template_ids),
            "suggested_vault_name": res.suggested_vault_name,
            "default_lockbox_pct": format(res.default_lockbox_pct, "f"),
            "summary_zh": res.summary_zh,
        }
    )


@templates_router.get("/playbooks", response_model=ApiResponse[list[dict[str, Any]]])
async def list_market_playbooks() -> ApiResponse[list[dict[str, Any]]]:
    """列出 6 大市场情景剧本（策略权重 + 专属风控 + IF→THEN 联动规则）。"""
    return success_response([pb.to_dict() for pb in MARKET_PLAYBOOKS.values()])


@templates_router.post("/playbooks/{code}/apply", response_model=ApiResponse[dict[str, Any]])
async def apply_playbook_endpoint(
    code: str,
    body: PlaybookApplyRequest,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """按用户资金规模一键展开指定市场情景剧本配置方案。"""
    _ = ctx
    return success_response(apply_market_playbook(code, capital_usdt=body.capital_usdt))


@templates_router.get("/catalog", response_model=ApiResponse[dict[str, Any]])
async def list_strategy_templates_catalog(
    request: Request,
    strategy_key: str | None = None,
    symbol: str | None = None,
    capital_tier: str | None = None,
    earn_tier: str | None = None,
) -> ApiResponse[dict[str, Any]]:
    """查询 150+ 官方策略参数模板库（附官方影子盘与滚动实证状态、衰退下架标记）。"""
    evidence_store: dict[str, dict[str, Any]] = getattr(
        request.app.state, "template_evidence_store", {}
    )
    items: list[dict[str, Any]] = []
    for tpl in OFFICIAL_TEMPLATE_CATALOG:
        if strategy_key and tpl.strategy_key != strategy_key:
            continue
        if symbol and tpl.symbol != symbol:
            continue
        if capital_tier and tpl.capital_tier_tag != capital_tier:
            continue
        if earn_tier and tpl.earn_tier != earn_tier:
            continue
        d = tpl.to_dict()
        ev = evidence_store.get(tpl.template_id)
        d["evidence"] = ev or {
            "recommendation_status": "recommended",
            "is_featured": True,
            "rank_weight": 100,
        }
        items.append(d)

    items.sort(key=lambda x: int(x["evidence"].get("rank_weight", 100)), reverse=True)
    return success_response({"total": len(items), "items": items})


@templates_router.post("/catalog/{template_id}/adapt", response_model=ApiResponse[dict[str, Any]])
async def adapt_catalog_template(
    template_id: str,
    body: TemplateAdaptRequest,
) -> ApiResponse[dict[str, Any]]:
    """检查官方模板是否兼容当前可用资金与交易所最小下单额，不足时拦截并推荐替代模板。"""
    tpl = get_template_by_id(template_id)
    if tpl is None:
        raise NotFoundError(f"未找到官方模板: {template_id}")
    return success_response(
        adapt_template_for_capital(
            tpl,
            available_capital_usdt=body.available_capital_usdt,
            min_notional_usdt=body.min_notional_usdt,
        )
    )


@templates_router.get("/ai-personas", response_model=ApiResponse[list[dict[str, Any]]])
async def list_ai_expert_personas() -> ApiResponse[list[dict[str, Any]]]:
    """列出 5 套 Lynx Council AI 专家人设模板。"""
    return success_response(list(AI_EXPERT_PERSONAS.values()))


@templates_router.get("/automation-presets", response_model=ApiResponse[dict[str, Any]])
async def list_risk_automation_presets() -> ApiResponse[dict[str, Any]]:
    """列出 30+ 风控与 IF→THEN 条件自动化预设模板。"""
    return success_response(
        {"total": len(RISK_AND_AUTOMATION_TEMPLATES), "items": RISK_AND_AUTOMATION_TEMPLATES}
    )


@admin_templates_router.post("/evidence/evaluate", response_model=ApiResponse[dict[str, Any]])
async def admin_evaluate_template_evidence(
    body: TemplateEvidenceEvaluateRequest,
    request: Request,
    ctx: TenantUserContext = _ADMIN_OP_DEP,
    _totp: None = _ADMIN_2FA_DEP,
    session: AsyncSession = _RLS_DEP,
) -> ApiResponse[dict[str, Any]]:
    """后台刷新并评估模板周度实证与衰退下架状态（写入审计日志并更新推荐排序）。"""
    tpl = get_template_by_id(body.template_id)
    if tpl is None:
        raise NotFoundError(f"未找到官方模板: {body.template_id}")

    evaluator = TemplateEvidenceEvaluator()
    rec = evaluator.evaluate_metrics(
        template_id=tpl.template_id,
        strategy_key=tpl.strategy_key,
        rolling_90d_return_pct=body.rolling_90d_return_pct,
        rolling_365d_return_pct=body.rolling_365d_return_pct,
        rolling_90d_drawdown_pct=body.rolling_90d_drawdown_pct,
        historical_max_drawdown_pct=body.historical_max_drawdown_pct,
        rolling_90d_sharpe=body.rolling_90d_sharpe,
        walk_forward_score=body.walk_forward_score,
        shadow_30d_return_pct=body.shadow_30d_return_pct,
        shadow_drawdown_pct=body.shadow_drawdown_pct,
        shadow_live_days=body.shadow_live_days,
    )
    payload = rec.to_dict()
    store: dict[str, dict[str, Any]] | None = getattr(
        request.app.state, "template_evidence_store", None
    )
    if store is None:
        store = {}
        request.app.state.template_evidence_store = store
    store[tpl.template_id] = payload

    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="template_evidence_evaluated",
            resource_type="strategy_template",
            resource_id=tpl.template_id,
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={"after": payload},
        )
    )
    return success_response(payload)
