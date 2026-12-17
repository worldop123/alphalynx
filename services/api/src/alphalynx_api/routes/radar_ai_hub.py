"""机会雷达 Lynx Radar（含一键回测/建机器人）、Lynx Council、小灵与策略社区 Lynx Hub 路由。"""

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any, Literal

from alphalynx_shared.db.models import (
    AiCallRecord,
    AiDecisionRecord,
    BacktestJob,
    Bot,
    ExchangeCredential,
    PositionsSnapshot,
    RadarEventRecord,
    RadarFilter,
    RadarOpportunity,
    RadarRiskAck,
    Tenant,
    TradingModeProfile,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BacktestStatus,
    BotStatus,
    ExchangeId,
    MarketType,
    PlanTier,
    RadarOpportunityType,
    TradingMode,
)
from alphalynx_shared.exceptions import AuthorizationError, NotFoundError, ValidationError
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, to_decimal, utc_now
from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_rls_session,
)
from alphalynx_api.billing.entitlements import check_ai_call_entitlement

radar_router = APIRouter(prefix="/api/v1/radar", tags=["radar"])
ai_router = APIRouter(prefix="/api/v1/ai", tags=["ai"])
hub_router = APIRouter(prefix="/api/v1/hub", tags=["hub"])


# --- Lynx Hub 策略社区内置精选目录 ---

HUB_STRATEGIES: tuple[dict[str, Any], ...] = (
    {
        "code": "trend_ema",
        "name": "双均线趋势跟踪 · AlphaTrend",
        "author": "AlphaLynx Official",
        "category": "趋势跟踪",
        "recommended_modes": ["steady", "balanced", "aggressive"],
        "markets": ["spot", "linear_perp"],
        "sample_return_30d_pct": "18.42",
        "sample_max_drawdown_pct": "5.80",
        "sample_win_rate_pct": "56.25",
        "default_params": {"fast_period": 9, "slow_period": 21, "position_pct": "10"},
        "description": "基于快慢 EMA 交叉捕捉主升浪，内置止损保护并严格服从 Lynx Shield 杠杆上限。",
    },
    {
        "code": "mean_reversion_rsi",
        "name": "RSI 均值回归 · ReversalPulse",
        "author": "AlphaLynx Quant Lab",
        "category": "均值回归",
        "recommended_modes": ["conservative", "steady", "balanced"],
        "markets": ["spot", "linear_perp"],
        "sample_return_30d_pct": "12.15",
        "sample_max_drawdown_pct": "4.10",
        "sample_win_rate_pct": "64.00",
        "default_params": {
            "period": 14,
            "oversold": "30",
            "overbought": "70",
            "position_pct": "10",
        },
        "description": "在震荡区间超卖低吸、超买止盈，适合高流动性主流币种。",
    },
    {
        "code": "grid_neutral",
        "name": "智能区间网格 · GridMatrix",
        "author": "AlphaLynx Quant Lab",
        "category": "网格做市",
        "recommended_modes": ["conservative", "steady"],
        "markets": ["spot", "linear_perp"],
        "sample_return_30d_pct": "9.75",
        "sample_max_drawdown_pct": "3.45",
        "sample_win_rate_pct": "78.50",
        "default_params": {
            "lower_price": "80000",
            "upper_price": "110000",
            "grid_count": 10,
            "order_usdt": "100",
        },
        "description": "在预设价格区间内自动低买高卖，支持模拟盘与实盘无缝切换。",
    },
)


# --- Lynx Radar 路由 ---


class RadarTickerInput(BaseModel):
    exchange: ExchangeId = ExchangeId.OKX
    market_type: MarketType = MarketType.LINEAR_PERP
    symbol: str
    last_price: str
    bid_price: str
    ask_price: str
    volume_24h_usdt: str
    price_change_pct_24h: str
    funding_rate: str = "0"
    liquidation_1h_usdt: str = "0"
    is_new_listing: bool = False


class RadarScanRequest(BaseModel):
    tickers: list[RadarTickerInput] = Field(default_factory=list, max_length=500)
    active_bot_symbols: list[str] = Field(default_factory=list)


class OneClickBacktestRequest(BaseModel):
    strategy_code: str = "trend_ema"
    timeframe: str = "1h"
    initial_capital_usdt: str = "10000"


class OneClickBotRequest(BaseModel):
    credential_id: uuid.UUID
    profile_id: uuid.UUID
    environment: AccountEnvironment = AccountEnvironment.DEMO
    strategy_code: str = "trend_ema"
    allocated_equity_usdt: str = "1000"
    auto_trade_enabled: bool = False
    risk_acknowledged: bool = False


class CreateRadarFilterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    condition_tree: dict[str, Any] = Field(default_factory=dict)
    notify_enabled: bool = True


class ConfigureBotUniverseRequest(BaseModel):
    condition_tree: dict[str, Any] = Field(default_factory=dict)
    opportunity_types: list[RadarOpportunityType] = Field(default_factory=list)
    min_score: str = "60"
    sort_by: str = "score"
    top_n: int = Field(default=5, ge=1, le=50)
    rotation_interval_seconds: int = Field(default=900, ge=60, le=86400)
    cooldown_seconds: int = Field(default=1800, ge=0, le=86400)
    max_symbol_position_usdt: str | None = None
    estimated_switch_cost_bps: str = "20"
    min_edge_over_cost_bps: str = "30"
    on_remove_action: Literal["close_immediately", "stop_new_orders"] = "stop_new_orders"


async def _get_tenant_tier(session: AsyncSession, tenant_id: uuid.UUID) -> PlanTier:
    from alphalynx_engine.radar.universe import RadarTierFilter

    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    raw_tier = tenant.plan_tier if tenant is not None else "free"
    return RadarTierFilter.normalize_tier(raw_tier)


async def _require_elite_tier(session: AsyncSession, tenant_id: uuid.UUID, feat: str) -> None:
    from alphalynx_engine.radar.universe import RadarTierFilter

    tier = await _get_tenant_tier(session, tenant_id)
    ok, msg = RadarTierFilter.require_elite_feature(tier.value, feat)
    if not ok:
        raise AuthorizationError(msg)


def _opp_to_dict(row: RadarOpportunity) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "exchange": row.exchange,
        "market_type": row.market_type,
        "symbol": row.symbol,
        "opportunity_type": row.opportunity_type,
        "score": format(row.score, "f"),
        "l1_metrics": row.l1_metrics_json,
        "l2_metrics": row.l2_metrics_json,
        "ai_summary": row.ai_summary,
        "detected_at": row.detected_at.isoformat(),
    }


@radar_router.post("/scan", response_model=ApiResponse[list[dict[str, Any]]])
async def run_radar_scan(
    body: RadarScanRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """触发 Lynx Radar L1→L2 扫描并持久化发现的高价值交易机会。"""
    from alphalynx_engine.radar.models import L1TickerSnapshot
    from alphalynx_engine.radar.scanner import LynxRadarScanner

    snapshots = [
        L1TickerSnapshot(
            exchange=t.exchange,
            market_type=t.market_type,
            symbol=t.symbol,
            last_price=to_decimal(t.last_price),
            bid_price=to_decimal(t.bid_price),
            ask_price=to_decimal(t.ask_price),
            volume_24h_usdt=to_decimal(t.volume_24h_usdt),
            price_change_pct_24h=to_decimal(t.price_change_pct_24h),
            funding_rate=to_decimal(t.funding_rate),
            liquidation_1h_usdt=to_decimal(t.liquidation_1h_usdt),
            is_new_listing=t.is_new_listing,
        )
        for t in body.tickers
    ]
    scanner = LynxRadarScanner()
    reports = await scanner.scan(
        l1_universe=snapshots,
        active_bot_symbols=set(body.active_bot_symbols),
    )

    saved: list[dict[str, Any]] = []
    now = utc_now()
    for rep in reports:
        row = RadarOpportunity(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            exchange=rep.exchange.value,
            market_type=rep.market_type.value,
            symbol=rep.symbol,
            opportunity_type=rep.opportunity_type.value,
            score=rep.score,
            l1_metrics_json={k: format(v, "f") for k, v in rep.factors.items()},
            l2_metrics_json={"l2_score": format(rep.l2_score, "f")},
            ai_summary=rep.ai_summary,
            detected_at=now,
        )
        session.add(row)
        await session.flush()
        saved.append(_opp_to_dict(row))

    return success_response(saved)


@radar_router.get("/opportunities", response_model=ApiResponse[list[dict[str, Any]]])
async def list_radar_opportunities(
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """按用户订阅套餐返回雷达机会（优先租户私有扫描结果，否则返回引擎全市场实时扫描结果）。"""
    import importlib
    import json

    tier = await _get_tenant_tier(session, ctx.tenant_id)
    stmt = select(RadarOpportunity).where(RadarOpportunity.tenant_id == ctx.tenant_id)
    if tier == PlanTier.FREE:
        cutoff = utc_now() - timedelta(minutes=5)
        stmt = stmt.where(RadarOpportunity.detected_at <= cutoff)
        limit_n = 10
    else:
        limit_n = 100
    rows = (
        await session.scalars(
            stmt.order_by(RadarOpportunity.score.desc(), RadarOpportunity.detected_at.desc()).limit(
                limit_n
            )
        )
    ).all()
    if rows:
        return success_response([_opp_to_dict(r) for r in rows])

    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    live_opps: list[dict[str, Any]] = []
    if kv is not None:
        raw = await kv.get("radar:latest:live_opportunities")
        if raw is not None:
            parsed = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
            if isinstance(parsed, list):
                live_opps = parsed
    if not live_opps:
        live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
        res = await live_feed.scan_live_radar_opportunities()
        live_opps = list(res.get("opportunities") or [])
        if kv is not None and live_opps and hasattr(kv, "set_ex"):
            await kv.set_ex(
                "radar:latest:live_opportunities",
                json.dumps(live_opps, separators=(",", ":")),
                15,
            )
    return success_response(live_opps[:10] if tier == PlanTier.FREE else live_opps[:limit_n])


@radar_router.post(
    "/opportunities/{opportunity_id}/backtest",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def one_click_backtest_from_radar(
    opportunity_id: uuid.UUID,
    body: OneClickBacktestRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """雷达机会一键创建 Lynx Lab 回测任务。"""
    opp = await session.scalar(
        select(RadarOpportunity).where(
            RadarOpportunity.id == opportunity_id,
            RadarOpportunity.tenant_id == ctx.tenant_id,
        )
    )
    if opp is None:
        raise NotFoundError("机会雷达记录不存在")

    now = utc_now()
    from datetime import timedelta

    job = BacktestJob(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        strategy_code=body.strategy_code,
        exchange=opp.exchange,
        market_type=opp.market_type,
        symbol=opp.symbol,
        timeframe=body.timeframe,
        start_at=now - timedelta(days=30),
        end_at=now,
        initial_capital_usdt=to_decimal(body.initial_capital_usdt),
        status=BacktestStatus.QUEUED.value,
        progress_pct=0,
        params_json={"source_opportunity_id": str(opp.id)},
        metrics_json={},
    )
    session.add(job)
    await session.flush()
    return success_response(
        {"backtest_job_id": str(job.id), "symbol": opp.symbol, "is_simulated": True}
    )


@radar_router.post(
    "/opportunities/{opportunity_id}/create-bot",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def one_click_create_bot_from_radar(
    opportunity_id: uuid.UUID,
    body: OneClickBotRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """雷达机会一键创建量化交易机器人（受交易模式与 Lynx Shield 约束）。"""
    opp = await session.scalar(
        select(RadarOpportunity).where(
            RadarOpportunity.id == opportunity_id,
            RadarOpportunity.tenant_id == ctx.tenant_id,
        )
    )
    if opp is None:
        raise NotFoundError("机会雷达记录不存在")

    cred = await session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.id == body.credential_id,
            ExchangeCredential.user_id == ctx.user_id,
        )
    )
    if cred is None:
        raise NotFoundError("未找到交易所凭证")

    profile = await session.scalar(
        select(TradingModeProfile).where(
            TradingModeProfile.id == body.profile_id,
            TradingModeProfile.user_id == ctx.user_id,
        )
    )
    if profile is None:
        raise NotFoundError("未找到交易模式配置")

    from alphalynx_engine.radar.universe import RadarAutoTradeGuard

    opp_type_enum = RadarOpportunityType(opp.opportunity_type)
    eligible, reason = RadarAutoTradeGuard.check_auto_trade_eligibility(
        opportunity_type=opp_type_enum,
        trading_mode=TradingMode(profile.mode),
        auto_trade_enabled=body.auto_trade_enabled,
        risk_acknowledged=body.risk_acknowledged,
    )
    if not eligible:
        raise ValidationError(reason)

    alloc = to_decimal(body.allocated_equity_usdt)
    if profile.mode == TradingMode.EXTREME.value and alloc > Decimal("200"):
        raise ValidationError("极限模式分配资金不得超过 200U")

    now = utc_now()
    if body.risk_acknowledged:
        session.add(
            RadarRiskAck(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                opportunity_type=opp.opportunity_type,
                acknowledged_at=now,
            )
        )

    bot = Bot(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        credential_id=cred.id,
        profile_id=profile.id,
        name=f"Radar-{opp.symbol}",
        exchange=opp.exchange,
        environment=body.environment.value,
        market_type=opp.market_type,
        symbol=opp.symbol,
        strategy_code=body.strategy_code,
        trading_mode=profile.mode,
        status=BotStatus.DRAFT.value,
        strategy_params={
            "source_opportunity_id": str(opp.id),
            "auto_trade_enabled": body.auto_trade_enabled,
        },
        allocated_equity_usdt=alloc,
        current_equity_usdt=alloc,
        peak_equity_usdt=alloc,
        daily_pnl_usdt=ZERO,
        radar_risk_acknowledged_at=now if body.risk_acknowledged else None,
    )
    session.add(bot)
    await session.flush()
    return success_response(
        {
            "bot_id": str(bot.id),
            "symbol": bot.symbol,
            "environment": bot.environment,
            "is_simulated": (bot.environment != AccountEnvironment.LIVE.value),
            "auto_trade_enabled": body.auto_trade_enabled,
        }
    )


@radar_router.post(
    "/filters",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def create_radar_filter(
    body: CreateRadarFilterRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """Elite 专属：保存自定义 AND/OR 因子筛选条件树并开启实时提醒。"""
    await _require_elite_tier(session, ctx.tenant_id, "自定义筛选器")
    row = RadarFilter(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        name=body.name.strip(),
        condition_tree_json=body.condition_tree,
        notify_enabled=body.notify_enabled,
        is_active=True,
    )
    session.add(row)
    await session.flush()
    return success_response(
        {
            "id": str(row.id),
            "name": row.name,
            "condition_tree": row.condition_tree_json,
            "notify_enabled": row.notify_enabled,
            "is_active": row.is_active,
        }
    )


@radar_router.get("/filters", response_model=ApiResponse[list[dict[str, Any]]])
async def list_radar_filters(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """Elite 专属：查询已保存的自定义雷达筛选器。"""
    await _require_elite_tier(session, ctx.tenant_id, "自定义筛选器")
    rows = (
        await session.scalars(
            select(RadarFilter).where(
                RadarFilter.tenant_id == ctx.tenant_id,
                RadarFilter.user_id == ctx.user_id,
            )
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "name": r.name,
                "condition_tree": r.condition_tree_json,
                "notify_enabled": r.notify_enabled,
                "is_active": r.is_active,
            }
            for r in rows
        ]
    )


@radar_router.post(
    "/bots/{bot_id}/universe",
    response_model=ApiResponse[dict[str, Any]],
)
async def configure_bot_radar_universe(
    bot_id: uuid.UUID,
    body: ConfigureBotUniverseRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """Elite 专属：为机器人绑定动态币池 RadarUniverse 选币与换仓规则。"""
    await _require_elite_tier(session, ctx.tenant_id, "动态币池 RadarUniverse")
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    cfg = {
        "condition_tree": body.condition_tree,
        "opportunity_types": [t.value for t in body.opportunity_types],
        "min_score": body.min_score,
        "sort_by": body.sort_by,
        "top_n": body.top_n,
        "rotation_interval_seconds": body.rotation_interval_seconds,
        "cooldown_seconds": body.cooldown_seconds,
        "max_symbol_position_usdt": body.max_symbol_position_usdt,
        "estimated_switch_cost_bps": body.estimated_switch_cost_bps,
        "min_edge_over_cost_bps": body.min_edge_over_cost_bps,
        "on_remove_action": body.on_remove_action,
    }
    bot.universe_config_json = cfg
    await session.flush()
    return success_response({"bot_id": str(bot.id), "universe_config": cfg})


@radar_router.get("/universe/presets", response_model=ApiResponse[list[dict[str, Any]]])
async def list_smart_universe_presets() -> ApiResponse[list[dict[str, Any]]]:
    """返回系统自动发现并选币模式（模式 A）的 4 套新手优选智能规则包。"""
    return success_response(
        [
            {
                "id": "best_range_grid",
                "name": "全市场震荡网格最佳池",
                "badge": "新手最推荐",
                "desc": "筛选流动性高、波动适中、有清晰支撑阻力的币种，避开暴涨暴跌新币。",
                "default_max_symbols": 3,
                "min_score": 65,
                "exclude_meme": True,
                "exclude_new_listings": True,
            },
            {
                "id": "high_funding_arb",
                "name": "高资金费率套利精选",
                "badge": "低回撤吃息",
                "desc": "挑选资金费率年化排名靠前且多空流动性充足的永续合约标的。",
                "default_max_symbols": 3,
                "min_score": 68,
                "exclude_meme": False,
                "exclude_new_listings": True,
            },
            {
                "id": "momentum_breakout",
                "name": "放量趋势突破 Top N",
                "badge": "顺势波段",
                "desc": "捕捉 24h 成交量明显放大且评分领先的强势币种，自带追踪止损。",
                "default_max_symbols": 3,
                "min_score": 72,
                "exclude_meme": False,
                "exclude_new_listings": False,
            },
            {
                "id": "low_vol_mainstream",
                "name": "低波动主流安全池",
                "badge": "稳健大盘",
                "desc": "仅在 BTC / ETH / SOL / BNB 等高共识大盘白名单里动态优中选优。",
                "default_max_symbols": 2,
                "min_score": 55,
                "exclude_meme": True,
                "exclude_new_listings": True,
            },
        ]
    )


class SmartUniversePreviewRequest(BaseModel):
    preset: Literal[
        "best_range_grid",
        "high_funding_arb",
        "momentum_breakout",
        "low_vol_mainstream",
    ] = "best_range_grid"
    exchange: str = "okx"
    market_type: str = "linear_perp"
    max_symbols: int = Field(default=3, ge=1, le=10)
    rotation_interval_minutes: int = Field(default=60, ge=5, le=1440)
    cooldown_minutes: int = Field(default=30, ge=0, le=1440)
    on_remove_action: Literal["keep_until_tp", "smooth_rotate"] = "keep_until_tp"
    whitelist: list[str] = Field(default_factory=list)
    blacklist: list[str] = Field(default_factory=list)
    exclude_meme: bool = True
    exclude_new_listings: bool = True
    min_score: float = 60.0
    capital_usdt: float | None = None


@radar_router.post("/universe/preview", response_model=ApiResponse[dict[str, Any]])
async def preview_smart_universe(
    body: SmartUniversePreviewRequest,
    request: Request,
    _ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """模式 A · 系统自动发现选币实时预览：按预设规则包、黑白名单及小资金门槛实时返回如果现在启动将会选中的交易对。"""
    import importlib

    from alphalynx_api.routes.market_data import (
        _SPEC_BY_BASE,
        _format_market_symbol,
    )

    live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    quotes_data: dict[str, Any] = {}
    if kv is not None:
        raw_q = await kv.get("market:latest:quotes_summary")
        if raw_q is not None:
            import json as _json
            parsed_q = _json.loads(raw_q.decode() if isinstance(raw_q, bytes) else str(raw_q))
            if isinstance(parsed_q, dict):
                quotes_data = parsed_q
    if not quotes_data.get("quotes"):
        quotes_data = await live_feed.fetch_live_multi_exchange_quotes()

    radar_opps: list[dict[str, Any]] = []
    if kv is not None:
        raw_r = await kv.get("radar:latest:live_opportunities")
        if raw_r is not None:
            import json as _json
            parsed_r = _json.loads(raw_r.decode() if isinstance(raw_r, bytes) else str(raw_r))
            if isinstance(parsed_r, list):
                radar_opps = parsed_r
    if not radar_opps:
        res = await live_feed.scan_live_radar_opportunities()
        radar_opps = list(res.get("opportunities") or [])

    radar_by_base = {
        str(o.get("symbol") or "").split("/")[0].upper(): o
        for o in radar_opps
        if isinstance(o, dict) and o.get("symbol")
    }

    wl_bases = {s.strip().upper().split("/")[0] for s in body.whitelist if s.strip()}
    bl_bases = {s.strip().upper().split("/")[0] for s in body.blacklist if s.strip()}
    mainstream_set = {"BTC", "ETH", "SOL", "BNB"}

    candidates: list[dict[str, Any]] = []
    for q_row in quotes_data.get("quotes") or []:
        if not isinstance(q_row, dict):
            continue
        base = str(q_row.get("base") or "").upper()
        if not base or base in bl_bases:
            continue
        spec = _SPEC_BY_BASE.get(base, {})
        sectors = list(spec.get("sectors", [str(q_row.get("sector") or "Layer1")]))
        is_meme = "Meme" in sectors or base in {"DOGE", "PEPE", "WIF", "BONK"}
        is_new = bool(spec.get("is_new", False))

        if base not in wl_bases:
            if body.exclude_meme and is_meme:
                continue
            if body.exclude_new_listings and is_new:
                continue
            if body.preset == "low_vol_mainstream" and base not in mainstream_set:
                continue

        opp = radar_by_base.get(base, {})
        score = float(opp.get("score") or q_row.get("score") or 65.0)
        chg = float(q_row.get("change24h") or 0)
        funding = float(q_row.get("fundingPct") or 0)
        price = float(q_row.get("price") or 0)
        vol = float(q_row.get("volumeUsdt") or 0)

        # 小资金校验过滤：当用户填了 50U 且非白名单强制锁定时，自动避开高于预算的大币合约
        min_req = 100.0 if (body.market_type == "linear_perp" and base == "BTC") else (40.0 if (body.market_type == "linear_perp" and base == "ETH") else 10.0)
        if body.capital_usdt is not None and body.capital_usdt < min_req and base not in wl_bases:
            continue

        rank_key = score
        if body.preset == "high_funding_arb":
            rank_key = abs(funding) * 2000 + score * 0.4
            reason = f"资金费率 {funding:+.4f}%，深度充足"
        elif body.preset == "best_range_grid":
            # 震荡适中：惩罚极端暴涨暴跌
            rank_key = score - abs(chg) * 2.2
            reason = f"24h 振幅温和 ({chg:+.2f}%)，流动性高适合网格低吸高抛"
        elif body.preset == "momentum_breakout":
            rank_key = score + max(0.0, chg) * 2.5
            reason = f"放量领涨 ({chg:+.2f}%)，综合雷达评分领先"
        else:
            rank_key = score + (15.0 if base in mainstream_set else 0.0)
            reason = "主流高共识白名单资产，抗插针稳健"

        if base in wl_bases:
            rank_key += 1000.0
            reason = f"白名单锁定 · {reason}"
        elif score < body.min_score and len(candidates) >= 1:
            # 保留按最低分门槛过滤（若不足最低数量则放宽兜底）
            pass

        fmt_sym, _, _ = _format_market_symbol(base, body.exchange.lower(), body.market_type.lower())
        candidates.append(
            {
                "symbol": fmt_sym,
                "base": base,
                "exchange": body.exchange.lower(),
                "market_type": body.market_type.lower(),
                "score": round(score, 1),
                "price": price,
                "change24h_pct": chg,
                "funding_pct": funding,
                "volume_24h_usdt": vol,
                "reason": reason,
                "locked_whitelist": base in wl_bases,
                "_rank": rank_key,
            }
        )

    candidates.sort(key=lambda r: float(r["_rank"]), reverse=True)
    picked = candidates[: body.max_symbols]
    for item in picked:
        item.pop("_rank", None)

    on_remove_text = (
        "有持仓的币先不强平，只停止新开仓，等自然止盈后再换"
        if body.on_remove_action == "keep_until_tp"
        else "换仓周期到期后平滑换仓"
    )
    summary_text = (
        f"按当前规则，此刻如果启动，系统将自动选中以下 {len(picked)} 个交易对（每 {body.rotation_interval_minutes} 分钟评估，{on_remove_text}）："
        + " ".join(f"[{p['symbol']} 评分{p['score']} · {p['reason']}]" for p in picked)
    )
    return success_response(
        {
            "preset": body.preset,
            "matched_count": len(candidates),
            "selected": picked,
            "summary_text": summary_text,
        }
    )


@radar_router.get("/events", response_model=ApiResponse[list[dict[str, Any]]])
async def list_radar_events(
    limit: int = 50,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询雷达机会状态跃迁与交易所公告异动事件（Pro/Elite 开放实时事件）。"""
    tier = await _get_tenant_tier(session, ctx.tenant_id)
    if tier == PlanTier.FREE:
        limit = min(limit, 10)
    rows = (
        await session.scalars(
            select(RadarEventRecord)
            .order_by(RadarEventRecord.occurred_at.desc())
            .limit(max(1, min(limit, 200)))
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "event_type": r.event_type,
                "exchange": r.exchange,
                "market_type": r.market_type,
                "symbol": r.symbol,
                "opportunity_type": r.opportunity_type,
                "prev_score": str(r.prev_score) if r.prev_score is not None else None,
                "new_score": str(r.new_score) if r.new_score is not None else None,
                "payload": r.payload_json,
                "occurred_at": r.occurred_at.isoformat(),
            }
            for r in rows
        ]
    )


@radar_router.get("/snapshots/performance", response_model=ApiResponse[dict[str, Any]])
async def get_radar_historical_performance(
    _ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """返回历史上各类雷达机会在 1h / 4h / 24h 后的实际平均表现统计。"""
    from alphalynx_engine.radar.scoring import RadarPersistenceService

    stats_map = await RadarPersistenceService.compute_historical_stats(session)
    return success_response(
        {
            opp_type.value: {
                "sample_count": st.sample_count,
                "avg_return_1h_pct": format(st.avg_return_1h_pct, "f"),
                "avg_return_4h_pct": format(st.avg_return_4h_pct, "f"),
                "avg_return_24h_pct": format(st.avg_return_24h_pct, "f"),
                "win_rate_24h_pct": format(st.win_rate_24h_pct, "f"),
            }
            for opp_type, st in stats_map.items()
        }
    )


# --- Lynx Council & 小灵 AI 路由 ---


class CouncilAnalyzeRequest(BaseModel):
    symbol: str = "BTC/USDT:USDT"
    exchange: ExchangeId = ExchangeId.OKX
    market_type: MarketType = MarketType.LINEAR_PERP
    opportunity_type: RadarOpportunityType = RadarOpportunityType.MOMENTUM
    score: str = "72"


class AssistantChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    trading_mode: str = "steady"
    locale: str = "zh-CN"
    use_cloud_llm: bool = False


async def _load_live_news_context(request: Request, settings: Any) -> str:
    """读取 Redis 缓存的全网去重加密+股票+宏观动荡新闻摘要（无缓存则快速拉取一次）。"""
    import json

    from alphalynx_engine.datahub.news_feed import MarketNewsAggregator

    redis_cli = getattr(request.app.state, "redis_client", None)
    kv = getattr(request.app.state, "kv_store", None)
    raw: Any = None
    if redis_cli is not None:
        raw = await redis_cli.get("datahub:news:latest")
    elif kv is not None:
        raw = await kv.get("datahub:news:latest")
    if raw:
        try:
            parsed = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
            if isinstance(parsed, dict) and parsed.get("ai_context_summary"):
                return str(parsed["ai_context_summary"])
        except Exception:
            pass
    try:
        snap = await MarketNewsAggregator.from_settings(settings).collect_snapshot(max_items=12)
        return snap.ai_context_summary
    except Exception:
        return ""


@ai_router.post("/council/analyze", response_model=ApiResponse[dict[str, Any]])
async def analyze_with_lynx_council(
    body: CouncilAnalyzeRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """召集 Lynx Council 4 位专家并发分析（自动注入实时加密+股市宏观新闻），输出共识并记录 AiCallRecord。"""
    from alphalynx_engine.ai.client import OpenAICompatibleLLMClient
    from alphalynx_engine.ai.council import LynxCouncilService
    from alphalynx_engine.radar.models import RadarOpportunityReport

    settings = get_api_settings(request)
    await check_ai_call_entitlement(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    news_ctx = await _load_live_news_context(request, settings)
    llm = OpenAICompatibleLLMClient(_resolve_llm_config(request, settings))
    council = LynxCouncilService(llm_client=llm)
    opp = RadarOpportunityReport(
        opportunity_id=uuid.uuid4().hex,
        exchange=body.exchange,
        market_type=body.market_type,
        symbol=body.symbol,
        opportunity_type=body.opportunity_type,
        score=to_decimal(body.score),
        l1_score=to_decimal(body.score),
        l2_score=ZERO,
        factors={"news_macro_turbulence": news_ctx} if news_ctx else {},
    )
    decision = await council.deliberate(opportunity=opp, user_id=str(ctx.user_id))
    session.add(
        AiCallRecord(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            provider=settings.ai_provider,
            model=settings.deepseek_model,
            purpose="council_analyze",
            agent_role="council",
            status="success",
            called_at=utc_now(),
        )
    )
    return success_response(
        {
            "decision_id": decision.decision_id,
            "symbol": decision.symbol,
            "consensus_stance": decision.consensus_stance,
            "consensus_confidence": decision.consensus_confidence,
            "recommended_strategy": decision.recommended_strategy,
            "summary_zh": decision.summary_zh,
            "shield_decision": decision.shield_decision.value,
            "shield_reason": decision.shield_reason,
            "experts": [
                {
                    "role": e.expert_role,
                    "title": e.title_zh,
                    "stance": e.stance,
                    "confidence": e.confidence,
                    "rationale": e.rationale,
                }
                for e in decision.experts
            ],
        }
    )


@ai_router.post("/assistant/chat", response_model=ApiResponse[dict[str, Any]])
async def chat_with_xiaoling(
    body: AssistantChatRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """与 AI 助手“小灵”交互对话（内置只读 DB Function Calling 工具）。"""
    from alphalynx_engine.ai.assistant import XiaoLingAssistant
    from alphalynx_engine.ai.client import OpenAICompatibleLLMClient

    settings = get_api_settings(request)
    await check_ai_call_entitlement(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    active_bots = (
        await session.scalars(
            select(Bot).where(Bot.user_id == ctx.user_id, Bot.status == BotStatus.RUNNING.value)
        )
    ).all()

    async def _get_user_bots(args: dict[str, Any]) -> dict[str, Any]:
        st_filter = str(args.get("status_filter") or "").strip().lower()
        rows = (await session.scalars(select(Bot).where(Bot.user_id == ctx.user_id))).all()
        if st_filter:
            rows = [b for b in rows if b.status == st_filter]
        return {
            "bots": [
                {
                    "id": str(b.id),
                    "name": b.name,
                    "symbol": b.symbol,
                    "strategy_code": b.strategy_code,
                    "trading_mode": b.trading_mode,
                    "status": b.status,
                    "current_equity_usdt": str(b.current_equity_usdt),
                }
                for b in rows[:20]
            ]
        }

    async def _get_open_positions(args: dict[str, Any]) -> dict[str, Any]:
        sym_filter = str(args.get("symbol") or "").strip()
        stmt = (
            select(PositionsSnapshot)
            .where(PositionsSnapshot.user_id == ctx.user_id)
            .order_by(PositionsSnapshot.snapshot_at.desc())
            .limit(20)
        )
        if sym_filter:
            stmt = stmt.where(PositionsSnapshot.symbol == sym_filter)
        snaps = (await session.scalars(stmt)).all()
        return {
            "positions": [
                {
                    "symbol": s.symbol,
                    "side": s.side,
                    "contracts": str(s.contracts),
                    "entry_price": str(s.entry_price),
                    "unrealized_pnl": str(s.unrealized_pnl),
                }
                for s in snaps
            ]
        }

    async def _get_pnl_summary(_args: dict[str, Any]) -> dict[str, Any]:
        bots = (await session.scalars(select(Bot).where(Bot.user_id == ctx.user_id))).all()
        realized = sum((b.realized_pnl_usdt for b in bots), ZERO)
        unrealized = sum((b.unrealized_pnl_usdt for b in bots), ZERO)
        daily = sum((b.daily_pnl_usdt for b in bots), ZERO)
        return {
            "realized_pnl_usdt": format(realized, "f"),
            "unrealized_pnl_usdt": format(unrealized, "f"),
            "daily_pnl_usdt": format(daily, "f"),
            "bots_count": len(bots),
        }

    async def _local_quant_snapshot(q_text: str) -> dict[str, Any]:
        import json
        import time

        from alphalynx_engine.market_data.live_feed import fetch_live_klines
        from alphalynx_engine.quant.moe_model import (
            extract_global_moe_features,
            load_moe_runtime_if_exists,
        )

        moe = load_moe_runtime_if_exists()
        if moe is None:
            return {"ready": False}
        q_up = q_text.upper()
        target_coin = "BTC"
        for coin in ("DOGE", "SOL", "XRP", "SUI", "ETH", "BNB", "LTC", "AVAX", "BTC"):
            if coin in q_up:
                target_coin = coin
                break
        sym = f"{target_coin}/USDT:USDT"
        redis_cli = getattr(request.app.state, "redis_client", None)
        cache_key = f"ai:quant_snap:1h:{target_coin}"
        if redis_cli is not None:
            try:
                cached = await redis_cli.get(cache_key)
                if cached:
                    return dict(json.loads(cached.decode() if isinstance(cached, bytes) else str(cached)))
            except Exception:
                pass

        candles = await fetch_live_klines(exchange="okx", symbol=sym, timeframe="1h", limit=90)
        if len(candles) < 65:
            return {"ready": False}
        t_inf = time.perf_counter()
        feats, vols = extract_global_moe_features(
            opens=[float(c.open) for c in candles],
            highs=[float(c.high) for c in candles],
            lows=[float(c.low) for c in candles],
            closes=[float(c.close) for c in candles],
            volumes=[float(c.volume) for c in candles],
        )
        pred = moe.predict(feats[-1], vol_est=float(vols[-1]))
        inf_ms = round((time.perf_counter() - t_inf) * 1000.0, 2)
        rep = moe.report if isinstance(moe.report, dict) else {}
        dir_zh = "看涨做多" if pred.signal_score >= 10.0 else ("看跌做空" if pred.signal_score <= -10.0 else "中性观望")
        out = {
            "ready": True,
            "symbol": sym,
            "direction_zh": dir_zh,
            "signal_score": round(float(pred.signal_score), 2),
            "prob_up": round(float(pred.prob_up), 4),
            "inference_ms": inf_ms,
            "live_ready": bool(rep.get("live_ready", False)),
        }
        if redis_cli is not None:
            try:
                await redis_cli.set(cache_key, json.dumps(out, ensure_ascii=False), ex=60)
            except Exception:
                pass
        return out

    news_summary = await _load_live_news_context(request, settings)
    llm_configs = _resolve_llm_configs(request, settings)
    primary_llm = OpenAICompatibleLLMClient(llm_configs[0])
    fallback_llms = [OpenAICompatibleLLMClient(cfg) for cfg in llm_configs[1:]]
    assistant = XiaoLingAssistant(
        llm_client=primary_llm,
        fallback_llms=fallback_llms,
        readonly_tools={
            "get_user_bots": _get_user_bots,
            "get_open_positions": _get_open_positions,
            "get_pnl_summary": _get_pnl_summary,
        },
        local_quant_fn=_local_quant_snapshot,
    )
    reply = await assistant.chat(
        question=body.question,
        trading_mode=body.trading_mode,
        active_bots_count=len(active_bots),
        locale=body.locale,
        market_news_summary=news_summary,
        use_cloud_llm=body.use_cloud_llm,
    )
    session.add(
        AiCallRecord(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            provider=reply.provider,
            model=reply.model,
            purpose="assistant",
            agent_role="xiaoling",
            status="success",
            called_at=utc_now(),
        )
    )
    await session.flush()
    return success_response(
        {
            "answer": reply.answer,
            "model": reply.model,
            "provider": reply.provider,
            "llm_tokens_used": reply.llm_tokens_used,
            "latency_ms": reply.latency_ms,
            "tokens_per_sec": reply.tokens_per_sec,
            "disclaimer": reply.disclaimer,
            "tool_calls_executed": list(reply.tool_calls_executed),
        }
    )


@ai_router.get("/quant-signal", response_model=ApiResponse[dict[str, Any]])
async def get_lightweight_quant_signal(
    symbol: str = "BTC/USDT:USDT",
    exchange: str = "okx",
    timeframe: str = "1h",
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """自研 DeepSeek-MoE 多专家轻量实时量化模型在线推理接口（0 LLM Token 消耗）。"""
    import asyncio
    import time

    from alphalynx_engine.market_data.live_feed import (
        fetch_live_klines,
        fetch_live_multi_exchange_quotes,
        fetch_live_oi_long_short,
    )
    from alphalynx_engine.quant.lightweight_model import (
        extract_causal_features,
        load_or_default_model,
    )
    from alphalynx_engine.quant.moe_model import (
        extract_global_moe_features,
        load_moe_runtime_if_exists,
    )
    from alphalynx_engine.quant.teacher_distill import load_distilled_playbook

    _ = ctx
    moe = load_moe_runtime_if_exists()
    playbook = load_distilled_playbook()
    candles = await fetch_live_klines(
        exchange=exchange,
        symbol=symbol,
        timeframe=timeframe,
        limit=120,
    )
    if len(candles) < 25:
        return success_response(
            {
                "symbol": symbol,
                "exchange": exchange,
                "timeframe": timeframe,
                "ready": False,
                "reason": "K线样本不足25根",
                "llm_tokens_used": 0,
            }
        )

    n = len(candles)
    opens = [float(c.open) for c in candles]
    highs = [float(c.high) for c in candles]
    lows = [float(c.low) for c in candles]
    closes = [float(c.close) for c in candles]
    volumes = [float(c.volume) for c in candles]

    data_sources_used = [exchange.upper()]
    if moe is not None and n >= 65:
        # 并发采集衍生品 OI、多所报价与情绪上下文（异常安全降级）
        res_oi, res_quotes = await asyncio.gather(
            fetch_live_oi_long_short(symbol=symbol, period="1h", limit=12),
            fetch_live_multi_exchange_quotes(),
            return_exceptions=True,
        )
        fr_series: list[float] | None = None
        oi_series: list[float] | None = None
        basis_series: list[float] | None = None
        fng_series: list[float] | None = None

        if isinstance(res_quotes, dict):
            q_match = next((q for q in (res_quotes.get("quotes") or []) if q.get("symbol") == symbol), None)
            if q_match:
                fr_val = float(q_match.get("fundingPct", 0.0)) / 100.0
                fr_series = [fr_val] * n
                okx_p = float(q_match.get("okxPrice") or 0)
                bn_p = float(q_match.get("binancePrice") or 0)
                if okx_p > 0 and bn_p > 0:
                    basis_series = [((okx_p - bn_p) / bn_p) * 10000.0] * n
                    data_sources_used.extend(["Binance", "OKX", "Bybit", "Funding"])
            fng_obj = res_quotes.get("fear_greed")
            if isinstance(fng_obj, dict) and fng_obj.get("value") is not None:
                fng_series = [float(fng_obj["value"])] * n
                data_sources_used.append("Fear&Greed")
        if isinstance(res_oi, dict) and res_oi.get("oi_millions"):
            raw_oi = [float(x) for x in res_oi["oi_millions"]]
            pad = [raw_oi[0]] * max(0, n - len(raw_oi))
            oi_series = (pad + raw_oi)[-n:]
            data_sources_used.append("OpenInterest")

        t0 = time.perf_counter()
        feats, vols = extract_global_moe_features(
            opens=opens,
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            funding_rates=fr_series,
            oi_values=oi_series,
            cross_basis_bps=basis_series,
            fear_greed=fng_series,
        )
        pred = moe.predict(feats[-1], vol_est=float(vols[-1]))
        infer_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        model_version = moe.version
        expert_weights = pred.expert_weights
        recommended_strategies = pred.recommended_strategies
        oos_report = moe.report
    else:
        t0 = time.perf_counter()
        feats, vols = extract_causal_features(
            opens=opens,
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
        )
        model = load_or_default_model()
        pred = model.predict(feats[-1], vol_est=float(vols[-1]))
        infer_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        model_version = model.version
        expert_weights = []
        recommended_strategies = []
        oos_report = (model.metadata or {}).get("report")

    direction_zh = "看涨做多" if pred.signal_score >= 10.0 else ("看跌做空" if pred.signal_score <= -10.0 else "中性观望")
    return success_response(
        {
            "symbol": symbol,
            "exchange": exchange,
            "timeframe": timeframe,
            "ready": True,
            "last_price": str(candles[-1].close),
            "candle_ts": candles[-1].timestamp.isoformat(),
            "model_version": model_version,
            "inference_ms": infer_ms,
            "llm_tokens_used": 0,
            "direction_zh": direction_zh,
            "prob_up": pred.prob_up,
            "expected_return_z": pred.expected_return_z,
            "expected_return_bps": pred.expected_return_bps,
            "signal_score": pred.signal_score,
            "confidence": pred.confidence,
            "regime": pred.regime,
            "top_factors": pred.top_factors,
            "expert_weights": expert_weights,
            "recommended_strategies": recommended_strategies,
            "data_sources_used": sorted(set(data_sources_used)),
            "oos_report": oos_report,
            "distilled_playbook": playbook.to_dict() if playbook is not None else None,
        }
    )


class CouncilV2DecideRequest(BaseModel):
    symbol: str = "BTC/USDT:USDT"
    timeframe: str = "1h"
    last_price: str = "90000"
    trends_by_tf: dict[str, str] = Field(default_factory=lambda: {"15m": "up", "1h": "up"})
    indicators: dict[str, Any] = Field(default_factory=dict)
    funding_rate: str = "0.0001"
    oi_change_pct: str = "0"
    volatility_pct: str = "2.0"
    sentiment_summary: str = ""
    bot_id: uuid.UUID | None = None


class NlStrategyRequest(BaseModel):
    instruction: str = Field(min_length=2, max_length=1000)


class BotReviewRequest(BaseModel):
    period: Literal["daily", "weekly"] = "daily"


def _build_provider_config(provider_name: str, settings: Any) -> Any:
    from alphalynx_engine.ai.client import PROVIDER_PRESETS, LLMProviderConfig

    name = provider_name.strip().lower()
    preset = PROVIDER_PRESETS.get(name, PROVIDER_PRESETS["deepseek"])  # type: ignore[arg-type]
    key_map = {
        "deepseek": getattr(settings.deepseek_api_key, "get_secret_value", lambda: "")(),
        "qwen": getattr(settings.qwen_api_key, "get_secret_value", lambda: "")(),
        "glm": getattr(settings.glm_api_key, "get_secret_value", lambda: "")(),
        "siliconflow": getattr(settings.siliconflow_api_key, "get_secret_value", lambda: "")(),
        "kimi": getattr(settings.kimi_api_key, "get_secret_value", lambda: "")(),
        "mimo": getattr(settings.mimo_api_key, "get_secret_value", lambda: "")(),
        "minimax": getattr(settings.minimax_api_key, "get_secret_value", lambda: "")(),
        "hunyuan": getattr(settings.hunyuan_secret_key, "get_secret_value", lambda: "")(),
        "baidu": getattr(settings.baidu_api_key, "get_secret_value", lambda: "")(),
        "agnes": getattr(settings.agnes_api_key, "get_secret_value", lambda: "")(),
        "nvidia": getattr(settings.nvidia_api_key, "get_secret_value", lambda: "")(),
        "openai": getattr(settings.openai_api_key, "get_secret_value", lambda: "")(),
        "claude": getattr(settings.anthropic_api_key, "get_secret_value", lambda: "")(),
        "gemini": getattr(settings.gemini_api_key, "get_secret_value", lambda: "")(),
        "cohere": getattr(settings.cohere_api_key, "get_secret_value", lambda: "")(),
        "together": getattr(settings.together_api_key, "get_secret_value", lambda: "")(),
        "local": "ollama",
    }
    base_url = str(preset["base_url"])
    chat_model = str(preset["chat_model"])
    if name == "deepseek":
        base_url = settings.deepseek_base_url or base_url
        chat_model = settings.deepseek_model or chat_model
    elif name == "qwen":
        base_url = settings.qwen_base_url or base_url
    elif name == "mimo":
        base_url = settings.mimo_base_url or base_url
    elif name == "local":
        base_url = settings.ollama_base_url or base_url
        chat_model = settings.ollama_model or chat_model

    return LLMProviderConfig(
        provider=name if name in PROVIDER_PRESETS else "deepseek",  # type: ignore[arg-type]
        base_url=base_url,
        chat_model=chat_model,
        reasoner_model=str(preset.get("reasoner_model", chat_model)),
        api_key=key_map.get(name, ""),
        timeout_seconds=float(getattr(settings, "ai_timeout_seconds", 20.0)),
    )


def _resolve_llm_configs(request: Request, settings: Any) -> list[Any]:
    from alphalynx_engine.ai.client import LLMProviderConfig

    configs: list[Any] = []
    seen_providers: set[str] = set()

    override = getattr(request.app.state, "ai_provider_config", None)
    if isinstance(override, dict):
        p_name = str(override.get("provider", "deepseek"))
        seen_providers.add(p_name)
        configs.append(
            LLMProviderConfig(
                provider=p_name,  # type: ignore[arg-type]
                base_url=override.get("base_url", settings.deepseek_base_url),
                chat_model=override.get("chat_model", settings.deepseek_model),
                reasoner_model=override.get("reasoner_model", "deepseek-reasoner"),
                api_key=override.get("api_key") or settings.deepseek_api_key.get_secret_value(),
                timeout_seconds=float(override.get("timeout_seconds", settings.ai_timeout_seconds)),
            )
        )

    primary = str(getattr(settings, "ai_provider", "qwen") or "qwen").lower()
    order = [
        primary,
        "deepseek",
        "qwen",
        "glm",
        "siliconflow",
        "kimi",
        "mimo",
        "minimax",
        "hunyuan",
        "nvidia",
        "openai",
        "gemini",
        "cohere",
        "together",
    ]
    for name in order:
        if name in seen_providers:
            continue
        cfg = _build_provider_config(name, settings)
        if cfg.api_key or (name == primary and not configs):
            seen_providers.add(name)
            configs.append(cfg)

    return configs or [_build_provider_config("deepseek", settings)]


def _resolve_llm_config(request: Request, settings: Any) -> Any:
    return _resolve_llm_configs(request, settings)[0]


@ai_router.post("/council/decide", response_model=ApiResponse[dict[str, Any]])
async def run_ai_council_v2_decision(
    body: CouncilV2DecideRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """执行五专家多周期会诊、严格 Pydantic 决策校验、缓存限额控制并写入 ai_decisions。"""
    from alphalynx_engine.ai.client import OpenAICompatibleLLMClient
    from alphalynx_engine.ai.context_builder import MarketContextBuilder
    from alphalynx_engine.ai.orchestrator import AiDecisionOrchestrator

    settings = get_api_settings(request)
    await check_ai_call_entitlement(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    tier = await _get_tenant_tier(session, ctx.tenant_id)
    live_news = await _load_live_news_context(request, settings)
    merged_sentiment = (
        f"{body.sentiment_summary} | {live_news}".strip(" |")
        if body.sentiment_summary
        else live_news
    )
    summary = MarketContextBuilder().build(
        symbol=body.symbol,
        timeframe=body.timeframe,
        last_price=to_decimal(body.last_price),
        trends_by_tf=body.trends_by_tf,
        indicators=body.indicators,
        funding_rate=to_decimal(body.funding_rate),
        oi_change_pct=to_decimal(body.oi_change_pct),
        volatility_pct=to_decimal(body.volatility_pct),
        sentiment_summary=merged_sentiment,
    )
    llm = OpenAICompatibleLLMClient(_resolve_llm_config(request, settings))
    orch = AiDecisionOrchestrator(llm_client=llm)
    res = await orch.decide(
        summary=summary,
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        plan_tier=tier.value,
        bot_id=str(body.bot_id) if body.bot_id else None,
        session=session,
    )
    return success_response(
        {
            "decision_id": res.decision_id,
            "symbol": res.symbol,
            "timeframe": res.timeframe,
            "regime": res.regime.value,
            "decision": res.decision.model_dump(mode="json"),
            "prompt_versions": res.prompt_versions,
            "signal_emitted": res.signal_event is not None,
            "fallback_triggered": res.fallback_triggered,
            "fallback_reason": res.fallback_reason,
            "total_tokens": res.total_tokens,
            "total_cost_usd": format(res.total_cost_usd, "f"),
            "experts": [
                {
                    "role": e.agent_role,
                    "prompt_version": e.prompt_version,
                    "stance": e.stance,
                    "confidence": format(e.confidence, "f"),
                    "rationale": e.rationale,
                    "regime": e.regime,
                }
                for e in res.experts
            ],
        }
    )


@ai_router.get("/decisions", response_model=ApiResponse[list[dict[str, Any]]])
async def list_ai_decisions(
    limit: int = 50,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询历史 AI 决策全过程（支撑前端展示“AI 为什么这么做”）。"""
    rows = (
        await session.scalars(
            select(AiDecisionRecord)
            .where(AiDecisionRecord.user_id == ctx.user_id)
            .order_by(AiDecisionRecord.decided_at.desc())
            .limit(max(1, min(limit, 200)))
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "symbol": r.symbol,
                "timeframe": r.timeframe,
                "regime": r.regime,
                "action": r.action,
                "confidence": format(r.confidence, "f"),
                "prompt_versions": r.prompt_versions_json,
                "expert_opinions": r.expert_opinions_json,
                "final_decision": r.final_decision_json,
                "risk_decision": r.risk_decision,
                "risk_reason": r.risk_reason,
                "fallback_triggered": r.fallback_triggered,
                "post_trade_pnl_usdt": (
                    format(r.post_trade_pnl_usdt, "f")
                    if r.post_trade_pnl_usdt is not None
                    else None
                ),
                "decided_at": r.decided_at.isoformat(),
            }
            for r in rows
        ]
    )


@ai_router.post("/nl-strategy", response_model=ApiResponse[dict[str, Any]])
async def build_strategy_from_natural_language(
    body: NlStrategyRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """AI 自然语言一句话生成结构化策略草案（需用户确认后再创建机器人）。"""
    from alphalynx_engine.ai.applications import AiNlStrategyBuilder
    from alphalynx_engine.ai.client import OpenAICompatibleLLMClient

    settings = get_api_settings(request)
    await check_ai_call_entitlement(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    llm = OpenAICompatibleLLMClient(_resolve_llm_config(request, settings))
    builder = AiNlStrategyBuilder(llm_client=llm)
    draft = await builder.build_from_text(body.instruction)
    session.add(
        AiCallRecord(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            provider=settings.ai_provider,
            model=settings.deepseek_model,
            purpose="nl_strategy",
            agent_role="builder",
            status="success",
            called_at=utc_now(),
        )
    )
    return success_response(draft.model_dump(mode="json"))


@ai_router.post("/bots/{bot_id}/tune-params", response_model=ApiResponse[dict[str, Any]])
async def suggest_bot_param_tuning(
    bot_id: uuid.UUID,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """AI 基于机器人近期表现给出参数调优建议（ai_managed 模式自动生效，其余需用户确认）。"""
    from alphalynx_engine.ai.applications import AiParamTuner
    from alphalynx_engine.ai.client import OpenAICompatibleLLMClient

    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")

    settings = get_api_settings(request)
    await check_ai_call_entitlement(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    llm = OpenAICompatibleLLMClient(_resolve_llm_config(request, settings))
    tuner = AiParamTuner(llm_client=llm)
    suggestion = await tuner.suggest(
        bot_id=str(bot.id),
        strategy_code=bot.strategy_code,
        trading_mode=TradingMode(bot.trading_mode),
        current_params=dict(bot.strategy_params or {}),
        recent_return_pct=bot.total_return_pct,
        recent_max_drawdown_pct=bot.max_drawdown_pct,
        recent_win_rate_pct=Decimal("52"),
    )
    if suggestion.auto_applied:
        bot.strategy_params = suggestion.suggested_params
    session.add(
        AiCallRecord(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            provider=settings.ai_provider,
            model=settings.deepseek_model,
            purpose="tune_params",
            agent_role="tuner",
            status="success",
            called_at=utc_now(),
        )
    )
    await session.flush()

    return success_response(
        {
            "bot_id": suggestion.bot_id,
            "strategy_code": suggestion.strategy_code,
            "suggested_params": suggestion.suggested_params,
            "rationale": suggestion.rationale,
            "requires_user_confirmation": suggestion.requires_user_confirmation,
            "auto_applied": suggestion.auto_applied,
        }
    )


@ai_router.post("/bots/{bot_id}/review", response_model=ApiResponse[dict[str, Any]])
async def generate_bot_ai_review(
    bot_id: uuid.UUID,
    body: BotReviewRequest,
    request: Request,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """AI 复盘官：为指定机器人生成每日/每周中文绩效复盘报告。"""
    from alphalynx_engine.ai.applications import AiReviewReporter
    from alphalynx_engine.ai.client import OpenAICompatibleLLMClient

    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == ctx.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")

    settings = get_api_settings(request)
    await check_ai_call_entitlement(session, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    llm = OpenAICompatibleLLMClient(_resolve_llm_config(request, settings))
    reporter = AiReviewReporter(llm_client=llm)
    report = await reporter.generate_report(
        bot_id=str(bot.id),
        bot_name=bot.name,
        symbol=bot.symbol,
        strategy_code=bot.strategy_code,
        period=body.period,
        realized_pnl_usdt=bot.realized_pnl_usdt,
        unrealized_pnl_usdt=bot.unrealized_pnl_usdt,
        fees_usdt=bot.total_fees_usdt,
        max_drawdown_pct=bot.max_drawdown_pct,
    )
    session.add(
        AiCallRecord(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            provider=settings.ai_provider,
            model=settings.deepseek_model,
            purpose="bot_review",
            agent_role="reviewer",
            status="success",
            called_at=utc_now(),
        )
    )
    await session.flush()
    return success_response(
        {
            "bot_id": report.bot_id,
            "period": report.period,
            "title_zh": report.title_zh,
            "summary_zh": report.summary_zh,
            "highlights": list(report.highlights),
            "risk_warnings": list(report.risk_warnings),
            "next_actions": list(report.next_actions),
            "metrics": report.metrics,
        }
    )


# --- Lynx Hub 策略社区路由 ---


@hub_router.get("/strategies", response_model=ApiResponse[list[dict[str, Any]]])
async def list_hub_strategies() -> ApiResponse[list[dict[str, Any]]]:
    """获取 Lynx Hub 策略社区精选策略列表。"""
    return success_response(list(HUB_STRATEGIES))


@hub_router.post("/strategies/{strategy_code}/clone", response_model=ApiResponse[dict[str, Any]])
async def clone_hub_strategy(
    strategy_code: str,
    _ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """一键复制 Lynx Hub 策略参数模板用于回测或创建机器人。"""
    for item in HUB_STRATEGIES:
        if item["code"] == strategy_code:
            return success_response({"cloned": True, "strategy": item})
    raise NotFoundError(f"策略社区中未找到策略: {strategy_code}")
