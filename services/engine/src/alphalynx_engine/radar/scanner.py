"""Lynx Radar 两级扫描流水线（兼容现有接口并全量串联 14 因子、风控禁止同步、AI 缓存与推送）。"""

from collections.abc import Awaitable, Callable
from decimal import Decimal

from alphalynx_shared.enums import ExchangeId, RadarOpportunityType
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now

from alphalynx_engine.radar.factors import IncrementalFactorEngine
from alphalynx_engine.radar.models import (
    L1TickerSnapshot,
    L2DepthSnapshot,
    RadarEvent,
    RadarOpportunityReport,
    RadarQualityFilterConfig,
    RadarScoringWeights,
    RotationDecision,
)
from alphalynx_engine.radar.scoring import (
    ConfigurableQualityFilter,
    RadarAiInterpreter,
    RadarScoringEngine,
)
from alphalynx_engine.radar.streams import L1StreamManager, L2SubscriptionManager
from alphalynx_engine.radar.universe import SavedFilterMatcher, publish_radar_updates
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk.audit import PlatformRiskController

L2Fetcher = Callable[[L1TickerSnapshot], Awaitable[L2DepthSnapshot | None]]
AiSummaryFn = Callable[[RadarOpportunityReport], Awaitable[str]]


class RadarQualityFilter(ConfigurableQualityFilter):
    """兼容构造函数的雷达质量过滤器。"""

    def __init__(
        self,
        *,
        min_volume_24h_usdt: Decimal = Decimal("500000"),
        max_spread_pct: Decimal = Decimal("0.5"),
        config: RadarQualityFilterConfig | None = None,
    ) -> None:
        effective = config or RadarQualityFilterConfig(
            min_volume_24h_usdt=min_volume_24h_usdt,
            max_spread_pct=max_spread_pct,
        )
        super().__init__(effective)

    def is_qualified(self, ticker: L1TickerSnapshot, *, force_include: bool = False) -> bool:
        passed, _ = self.evaluate(ticker, force_include=force_include)
        return passed


class LynxRadarScanner:
    """机会雷达核心引擎：L1 100% 广扫 + 增量 14 因子 + L2 高分/持仓深扫 + 风控禁止联动。"""

    def __init__(
        self,
        *,
        quality_filter: RadarQualityFilter | None = None,
        l2_candidate_limit: int = 50,
        min_l1_score_for_l2: Decimal = Decimal("35"),
        scoring_weights: RadarScoringWeights | None = None,
        risk_controller: PlatformRiskController | None = None,
        ai_interpreter: RadarAiInterpreter | None = None,
        filter_matcher: SavedFilterMatcher | None = None,
    ) -> None:
        self._filter = quality_filter or RadarQualityFilter()
        self._l2_limit = l2_candidate_limit
        self._min_l1_score = min_l1_score_for_l2
        self._factor_engine = IncrementalFactorEngine()
        self._scoring = RadarScoringEngine(weights=scoring_weights)
        self._l1_streams = L1StreamManager()
        self._l2_subs = L2SubscriptionManager(top_n_per_exchange=l2_candidate_limit)
        self._risk_controller = risk_controller
        self._ai_interpreter = ai_interpreter
        self._filter_matcher = filter_matcher
        self.last_events: list[RadarEvent] = []
        self.last_forbidden_symbols: set[str] = set()

    @staticmethod
    def classify_opportunity(
        ticker: L1TickerSnapshot,
        l2: L2DepthSnapshot | None,
    ) -> RadarOpportunityType:
        """向后兼容的单标的分类方法。"""
        if ticker.is_new_listing:
            return RadarOpportunityType.NEW_LISTING
        if abs(ticker.funding_rate) >= Decimal("0.0005"):
            return RadarOpportunityType.FUNDING_ARBITRAGE
        if ticker.liquidation_1h_usdt >= Decimal("2000000"):
            return RadarOpportunityType.LIQUIDATION_CASCADE
        if l2 is not None and abs(l2.oi_change_1h_pct) >= Decimal("5"):
            return RadarOpportunityType.BREAKOUT
        if abs(ticker.price_change_pct_24h) >= Decimal("8"):
            return RadarOpportunityType.MOMENTUM
        return RadarOpportunityType.MEAN_REVERSION

    async def scan(
        self,
        *,
        l1_universe: list[L1TickerSnapshot],
        active_bot_symbols: set[str] | None = None,
        l2_fetcher: L2Fetcher | None = None,
        ai_summarizer: AiSummaryFn | None = None,
        bus: RedisEventBus | None = None,
        seq_tracker: ChannelSequenceTracker | None = None,
    ) -> list[RadarOpportunityReport]:
        """执行完整 L1→14因子→L2 深扫→评分→AI 缓存→风控联动→推送。"""
        active_set = active_bot_symbols or set()
        now_ms = to_utc_ms(utc_now())

        # 1. 质量过滤（未通过过滤的币记录并同步写入风控引擎禁止交易列表）
        qualified: list[L1TickerSnapshot] = []
        forbidden: set[str] = set()
        for ticker in l1_universe:
            is_bot_sym = ticker.symbol in active_set
            ok, reasons = self._filter.evaluate(ticker, force_include=is_bot_sym)
            if not ok:
                if any(
                    r
                    in (
                        "platform_blacklist",
                        "delisting_list",
                        "watchlist",
                        "abnormal_spike",
                        "low_volume_24h",
                        "wide_spread",
                        "shallow_depth_2pct",
                    )
                    for r in reasons
                ):
                    forbidden.add(ticker.symbol.upper())
                continue
            qualified.append(ticker)

        self.last_forbidden_symbols = forbidden
        if self._risk_controller is not None:
            await self._risk_controller.sync_forbidden_symbols(forbidden)

        # 2. L1 增量 14 因子与初评排序
        l1_factors_map = self._factor_engine.compute_batch(qualified)
        l1_reports: list[tuple[L1TickerSnapshot, RadarOpportunityReport, bool]] = []
        for ticker in qualified:
            key = (ticker.exchange, ticker.market_type, ticker.symbol)
            fv = l1_factors_map[key]
            is_bot_sym = ticker.symbol in active_set
            rep = self._scoring.score_one(ticker, fv, is_active_bot_symbol=is_bot_sym)
            l1_reports.append((ticker, rep, is_bot_sym))

        # 3. 选出 L2 深扫目标（每交易所 Top N + 机器人持仓标的，带滞后）
        l1_reports.sort(key=lambda pair: pair[1].score, reverse=True)
        selected_l2 = self._l2_subs.reconcile(
            reports=[pair[1] for pair in l1_reports],
            active_bot_symbols=active_set,
            now_ms=now_ms,
        )
        l2_target_keys = {(tgt.exchange, tgt.symbol) for tgt in selected_l2.active}

        l2_map: dict[tuple[ExchangeId, str], L2DepthSnapshot] = {}
        if l2_fetcher is not None:
            for ticker, rep, is_bot_sym in l1_reports:
                if is_bot_sym or (
                    (ticker.exchange, ticker.symbol) in l2_target_keys
                    and (rep.l1_score >= self._min_l1_score or rep.score >= self._min_l1_score)
                ):
                    l2_snap = await l2_fetcher(ticker)
                    if l2_snap is not None:
                        l2_map[(ticker.exchange, ticker.symbol)] = l2_snap

        # 4. 若拿到 L2 深度快照则增量刷新 14 因子并重算最终 0-100 综合分
        final_factors_map = (
            self._factor_engine.compute_batch(qualified, l2_map=l2_map)
            if l2_map
            else l1_factors_map
        )
        reports: list[RadarOpportunityReport] = []
        for ticker in qualified:
            key = (ticker.exchange, ticker.market_type, ticker.symbol)
            fv = final_factors_map[key]
            rep = self._scoring.score_one(
                ticker,
                fv,
                is_active_bot_symbol=(ticker.symbol in active_set),
            )
            if ai_summarizer is not None:
                custom_sum = await ai_summarizer(rep)
                rep = RadarOpportunityReport(
                    opportunity_id=rep.opportunity_id,
                    exchange=rep.exchange,
                    market_type=rep.market_type,
                    symbol=rep.symbol,
                    opportunity_type=rep.opportunity_type,
                    score=rep.score,
                    l1_score=rep.l1_score,
                    l2_score=rep.l2_score,
                    factors=rep.factors,
                    ai_summary=custom_sum,
                    is_active_bot_symbol=rep.is_active_bot_symbol,
                    detected_at_ms=rep.detected_at_ms,
                    last_price=rep.last_price,
                    recommended_strategy=rep.recommended_strategy,
                    recommended_mode=rep.recommended_mode,
                    recommended_params=rep.recommended_params,
                    ai_recommended_strategy=rep.ai_recommended_strategy,
                    ai_main_risk=rep.ai_main_risk,
                    auto_trade_allowed_by_default=rep.auto_trade_allowed_by_default,
                    historical_performance=rep.historical_performance,
                )
            reports.append(rep)

        reports.sort(key=lambda r: r.score, reverse=True)
        if self._ai_interpreter is not None:
            reports = await self._ai_interpreter.enrich_reports(reports, now_ms=now_ms)

        self.last_events = self._scoring.detect_state_changes(reports, now_ms=now_ms)
        filter_hits = (
            self._filter_matcher.match_batch(reports) if self._filter_matcher is not None else []
        )

        if bus is not None and seq_tracker is not None and reports:
            await publish_radar_updates(
                bus=bus,
                seq_tracker=seq_tracker,
                reports=reports,
                filter_hits=filter_hits,
                now_ms=now_ms,
            )

        return reports


class DynamicCoinPoolRotator:
    """兼容旧接口的动态币池轮动器。"""

    def __init__(
        self,
        *,
        max_pool_size: int = 5,
        min_enter_score: Decimal = Decimal("65"),
        min_keep_score: Decimal = Decimal("45"),
    ) -> None:
        self._max_size = max_pool_size
        self._min_enter = min_enter_score
        self._min_keep = min_keep_score

    def compute_rotation(
        self,
        *,
        current_pool: list[str],
        opportunities: list[RadarOpportunityReport],
    ) -> RotationDecision:
        score_map = {opp.symbol: opp.score for opp in opportunities}
        kept = [sym for sym in current_pool if score_map.get(sym, ZERO) >= self._min_keep]
        removed = [sym for sym in current_pool if sym not in kept]
        added: list[str] = []
        for opp in sorted(opportunities, key=lambda o: o.score, reverse=True):
            if len(kept) + len(added) >= self._max_size:
                break
            if opp.symbol in kept or opp.symbol in added:
                continue
            if opp.score >= self._min_enter:
                added.append(opp.symbol)
        return RotationDecision(
            keep=tuple(kept),
            add=tuple(added),
            remove=tuple(removed),
            final_pool=tuple(kept + added),
        )
