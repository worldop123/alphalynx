"""组合风控 VaR/CVaR、黑天鹅压力测试与 1–100x 行情回放练兵场 API 路由。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from alphalynx_engine.backtest.replay_lab import (
    MarketReplaySession,
    ReplayChallengeLeaderboard,
)
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.risk.portfolio_var import (
    PortfolioPositionInput,
    PortfolioRiskThresholds,
    PortfolioVarEngine,
)
from alphalynx_engine.risk.stress_test import (
    BlackSwanStressTester,
    StressScenarioSpec,
    list_builtin_stress_scenarios,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    TradingMode,
)
from alphalynx_shared.exceptions import NotFoundError, ValidationError
from alphalynx_shared.logging import get_logger
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ONE, ZERO
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError, ProgrammingError

from alphalynx_api.auth import TenantUserContext, get_current_user
from alphalynx_api.billing.entitlements import (
    check_replay_entitlement,
    check_stress_test_entitlement,
)

risk_lab_router = APIRouter(prefix="/api/v1/risk-lab", tags=["risk-lab"])
logger = get_logger(__name__)
_USER_DEP = Depends(get_current_user)


class PortfolioPositionPayload(BaseModel):
    account_id: str = "acct-1"
    exchange: str = "okx"
    symbol: str
    signed_quantity: Decimal
    mark_price: Decimal = Field(gt=ZERO)
    vault_id: str | None = None
    strategy_key: str | None = None
    leverage: Decimal = Field(default=ONE, ge=ONE)
    liquidation_price: Decimal | None = None


class PortfolioVarRequest(BaseModel):
    total_equity_usdt: Decimal = Field(gt=ZERO)
    positions: list[PortfolioPositionPayload] = Field(default_factory=list)
    historical_returns_by_symbol: dict[str, list[Decimal]] = Field(default_factory=dict)
    max_var_99_pct_of_equity: Decimal = Field(default=Decimal("15"), gt=ZERO)
    max_symbol_concentration_pct: Decimal = Field(default=Decimal("45"), gt=ZERO)
    max_avg_correlation: Decimal = Field(default=Decimal("0.80"), gt=ZERO, le=ONE)
    max_portfolio_leverage: Decimal = Field(default=Decimal("5"), gt=ZERO)


class CustomStressShock(BaseModel):
    code: str = "custom_shock"
    title: str = "自定义极端行情压力测试"
    btc_shock_pct: Decimal = Field(default=Decimal("-35.0"), ge=Decimal("-99"), le=Decimal("200"))
    eth_shock_pct: Decimal = Field(default=Decimal("-42.0"), ge=Decimal("-99"), le=Decimal("200"))
    altcoin_beta: Decimal = Field(default=Decimal("1.40"), ge=Decimal("0.5"), le=Decimal("3.0"))
    funding_rate_shock: Decimal = Field(default=Decimal("-0.0030"))
    delisted_symbols: list[str] = Field(default_factory=list)


class StressTestRunRequest(BaseModel):
    total_equity_usdt: Decimal = Field(gt=ZERO)
    positions: list[PortfolioPositionPayload] = Field(default_factory=list)
    scenario_code: str | None = None
    custom_shock: CustomStressShock | None = None


class ReplayBarPayload(BaseModel):
    symbol: str = "BTC/USDT"
    open_time_ms: int
    open: Decimal = Field(gt=ZERO)
    high: Decimal = Field(gt=ZERO)
    low: Decimal = Field(gt=ZERO)
    close: Decimal = Field(gt=ZERO)
    volume: Decimal = Field(default=Decimal("100"), ge=ZERO)


class ReplaySessionCreateRequest(BaseModel):
    symbol: str = "BTC/USDT"
    initial_capital_usdt: Decimal = Field(default=Decimal("10000"), gt=ZERO)
    speed_multiplier: int = Field(default=10, ge=1, le=100)
    trading_mode: TradingMode = TradingMode.BALANCED
    strategy_key: str | None = None
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    challenge_id: str | None = None
    bars: list[ReplayBarPayload] = Field(default_factory=list)


class ReplayStepRequest(BaseModel):
    bars_count: int | None = Field(default=None, ge=1, le=500)
    speed_multiplier: int | None = Field(default=None, ge=1, le=100)


class ReplayManualOrderRequest(BaseModel):
    side: OrderSide
    quantity: Decimal = Field(gt=ZERO)
    stop_loss_price: Decimal | None = Field(default=None, gt=ZERO)


class ReplaySubmitChallengeRequest(BaseModel):
    challenge_id: str = Field(min_length=2, max_length=64)
    display_name: str = Field(default="量化选手", min_length=1, max_length=64)


def _to_domain_positions(rows: list[PortfolioPositionPayload]) -> list[PortfolioPositionInput]:
    return [
        PortfolioPositionInput(
            account_id=r.account_id,
            exchange=r.exchange,
            symbol=r.symbol,
            signed_quantity=r.signed_quantity,
            mark_price=r.mark_price,
            vault_id=r.vault_id,
            strategy_key=r.strategy_key,
            leverage=r.leverage,
            liquidation_price=r.liquidation_price,
        )
        for r in rows
    ]


def _default_sample_bars(symbol: str, count: int = 30) -> list[NormalizedKline]:
    t0 = datetime(2024, 8, 4, 0, 0, tzinfo=UTC)
    bars: list[NormalizedKline] = []
    px = Decimal("62000")
    for i in range(count):
        delta = Decimal("-650") if i < 10 else Decimal("520")
        px = max(Decimal("1000"), px + delta)
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.SPOT,
                symbol=symbol,
                timeframe="1h",
                open_time_ms=int((t0 + timedelta(hours=i)).timestamp() * 1000),
                open=px,
                high=px * Decimal("1.008"),
                low=px * Decimal("0.992"),
                close=px,
                volume=Decimal("250"),
                is_closed=True,
            )
        )
    return bars


def _get_session_for_user(request: Request, session_id: str, user_id: str) -> MarketReplaySession:
    sessions: dict[str, tuple[str, MarketReplaySession]] = getattr(
        request.app.state, "replay_sessions", {}
    )
    entry = sessions.get(session_id)
    if entry is None or entry[0] != user_id:
        raise NotFoundError("回放会话不存在或无权访问")
    return entry[1]


@risk_lab_router.post("/portfolio-var", response_model=ApiResponse[dict[str, Any]])
async def calculate_portfolio_var(
    body: PortfolioVarRequest,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """计算跨账户、跨资金仓与跨策略的实时总敞口、相关性矩阵、VaR/CVaR 与联动降仓建议。"""
    _ = ctx
    eng = PortfolioVarEngine()
    rep = eng.evaluate(
        total_equity_usdt=body.total_equity_usdt,
        positions=_to_domain_positions(body.positions),
        historical_returns_by_symbol=body.historical_returns_by_symbol,
        thresholds=PortfolioRiskThresholds(
            max_var_99_pct_of_equity=body.max_var_99_pct_of_equity,
            max_symbol_concentration_pct=body.max_symbol_concentration_pct,
            max_avg_correlation=body.max_avg_correlation,
            max_portfolio_leverage=body.max_portfolio_leverage,
        ),
    )
    return success_response(rep.to_dict())


@risk_lab_router.get("/stress-test/scenarios", response_model=ApiResponse[list[dict[str, Any]]])
async def get_stress_scenarios() -> ApiResponse[list[dict[str, Any]]]:
    """获取内置 5 大历史黑天鹅压力测试情景（312/519/LUNA/FTX/日元套息闪崩）。"""
    return success_response(
        [
            {
                "code": s.code,
                "title": s.title,
                "btc_shock_pct": format(s.btc_shock_pct, "f"),
                "eth_shock_pct": format(s.eth_shock_pct, "f"),
                "altcoin_beta": format(s.altcoin_beta, "f"),
                "funding_rate_shock": format(s.funding_rate_shock, "f"),
                "delisted_symbols": list(s.delisted_symbols),
                "summary_zh": s.summary_zh,
            }
            for s in list_builtin_stress_scenarios()
        ]
    )


@risk_lab_router.post("/stress-test/run", response_model=ApiResponse[dict[str, Any]])
async def run_stress_test(
    body: StressTestRunRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """对真实持仓与运行策略执行内置黑天鹅或自定义极端冲击压力测试。"""
    sf = getattr(request.app.state, "public_session_factory", None)
    if sf is not None:
        try:
            async with sf() as session:
                await check_stress_test_entitlement(session, tenant_id=ctx.tenant_id)
        except (OperationalError, ProgrammingError) as exc:
            logger.debug("risk_lab_stateless_db_skip", error_type=type(exc).__name__)
    tester = BlackSwanStressTester()
    positions = _to_domain_positions(body.positions)

    if body.custom_shock is not None:
        spec = StressScenarioSpec(
            code=body.custom_shock.code,
            title=body.custom_shock.title,
            btc_shock_pct=body.custom_shock.btc_shock_pct,
            eth_shock_pct=body.custom_shock.eth_shock_pct,
            altcoin_beta=body.custom_shock.altcoin_beta,
            funding_rate_shock=body.custom_shock.funding_rate_shock,
            delisted_symbols=tuple(body.custom_shock.delisted_symbols),
        )
        rep = tester.run_scenario(
            total_equity_usdt=body.total_equity_usdt,
            positions=positions,
            scenario=spec,
        )
        return success_response({"reports": [rep.to_dict()]})

    scenarios = list_builtin_stress_scenarios()
    if body.scenario_code:
        matched = [s for s in scenarios if s.code == body.scenario_code]
        if not matched:
            raise NotFoundError(f"未找到黑天鹅情景: {body.scenario_code}")
        rep = tester.run_scenario(
            total_equity_usdt=body.total_equity_usdt,
            positions=positions,
            scenario=matched[0],
        )
        return success_response({"reports": [rep.to_dict()]})

    reports = tester.run_all_builtin(total_equity_usdt=body.total_equity_usdt, positions=positions)
    return success_response({"reports": [r.to_dict() for r in reports]})


@risk_lab_router.post("/replay/sessions", response_model=ApiResponse[dict[str, Any]])
async def create_replay_session(
    body: ReplaySessionCreateRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    """创建 1–100 倍速历史行情回放练兵场会话（按套餐校验每日次数上限）。"""
    day_key = f"{ctx.user_id}:{datetime.now(UTC).strftime('%Y-%m-%d')}"
    daily_counts: dict[str, int] | None = getattr(request.app.state, "replay_daily_counts", None)
    if daily_counts is None:
        daily_counts = {}
        request.app.state.replay_daily_counts = daily_counts
    today_count = daily_counts.get(day_key, 0)

    sf = getattr(request.app.state, "public_session_factory", None)
    if sf is not None:
        try:
            async with sf() as session:
                await check_replay_entitlement(
                    session, tenant_id=ctx.tenant_id, today_count=today_count
                )
        except (OperationalError, ProgrammingError) as exc:
            logger.debug("risk_lab_replay_stateless_db_skip", error_type=type(exc).__name__)
    daily_counts[day_key] = today_count + 1
    klines = (
        [
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.SPOT,
                symbol=b.symbol or body.symbol,
                timeframe="1h",
                open_time_ms=b.open_time_ms,
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
                is_closed=True,
            )
            for b in body.bars
        ]
        if body.bars
        else _default_sample_bars(body.symbol)
    )
    sess = MarketReplaySession(
        bars=klines,
        initial_capital_usdt=body.initial_capital_usdt,
        speed_multiplier=body.speed_multiplier,
        trading_mode=body.trading_mode,
        strategy_key=body.strategy_key,
        strategy_params=body.strategy_params,
        challenge_id=body.challenge_id,
    )
    sessions = getattr(request.app.state, "replay_sessions", None)
    if sessions is None:
        sessions = {}
        request.app.state.replay_sessions = sessions
    sessions[sess.session_id] = (str(ctx.user_id), sess)
    return success_response(
        {
            "session_id": sess.session_id,
            "symbol": sess.symbol,
            "speed_multiplier": sess.speed_multiplier,
            "total_bars": len(klines),
            "orderbook": sess.current_orderbook(),
        }
    )


@risk_lab_router.post(
    "/replay/sessions/{session_id}/step", response_model=ApiResponse[dict[str, Any]]
)
async def step_replay_session(
    session_id: str,
    body: ReplayStepRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    sess = _get_session_for_user(request, session_id, str(ctx.user_id))
    if body.speed_multiplier is not None:
        sess.set_speed(body.speed_multiplier)
    res = await sess.step(bars_count=body.bars_count)
    res["scorecard"] = sess.get_scorecard().to_dict()
    return success_response(res)


@risk_lab_router.post(
    "/replay/sessions/{session_id}/manual-order", response_model=ApiResponse[dict[str, Any]]
)
async def replay_manual_order(
    session_id: str,
    body: ReplayManualOrderRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    sess = _get_session_for_user(request, session_id, str(ctx.user_id))
    fill = sess.submit_manual_order(
        side=body.side,
        quantity=body.quantity,
        stop_loss_price=body.stop_loss_price,
    )
    return success_response(
        {
            "order_id": fill.order_id,
            "side": fill.side.value,
            "price": format(fill.price, "f"),
            "quantity": format(fill.quantity, "f"),
            "fee_usdt": format(fill.fee_usdt, "f"),
            "realized_pnl_usdt": format(fill.realized_pnl_usdt, "f"),
            "scorecard": sess.get_scorecard().to_dict(),
        }
    )


@risk_lab_router.post(
    "/replay/sessions/{session_id}/submit-challenge", response_model=ApiResponse[dict[str, Any]]
)
async def submit_replay_challenge(
    session_id: str,
    body: ReplaySubmitChallengeRequest,
    request: Request,
    ctx: TenantUserContext = _USER_DEP,
) -> ApiResponse[dict[str, Any]]:
    sess = _get_session_for_user(request, session_id, str(ctx.user_id))
    scorecard = sess.get_scorecard()
    if scorecard.bars_replayed <= 0:
        raise ValidationError("至少需要回放 1 根 K 线才能提交挑战赛成绩")
    boards = getattr(request.app.state, "replay_challenges", None)
    if boards is None:
        boards = {}
        request.app.state.replay_challenges = boards
    board = boards.get(body.challenge_id)
    if board is None:
        board = ReplayChallengeLeaderboard(body.challenge_id)
        boards[body.challenge_id] = board
    entry = board.submit(
        user_id=str(ctx.user_id),
        display_name=body.display_name,
        scorecard=scorecard,
    )
    return success_response(
        {
            "challenge_id": entry.challenge_id,
            "composite_score": format(entry.composite_score, "f"),
            "scorecard": entry.scorecard.to_dict(),
        }
    )


@risk_lab_router.get(
    "/replay/challenges/{challenge_id}/leaderboard",
    response_model=ApiResponse[list[dict[str, Any]]],
)
async def get_replay_challenge_leaderboard(
    challenge_id: str,
    request: Request,
) -> ApiResponse[list[dict[str, Any]]]:
    boards = getattr(request.app.state, "replay_challenges", {})
    board: ReplayChallengeLeaderboard | None = boards.get(challenge_id)
    return success_response(board.get_rankings() if board is not None else [])
