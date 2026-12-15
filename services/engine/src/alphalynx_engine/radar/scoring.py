"""Lynx Radar 质量过滤、多因子评分分类、策略自动匹配、DeepSeek 15分钟全局缓存与历史归因。"""

import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from alphalynx_shared.db.models import RadarEventRecord, RadarSnapshot
from alphalynx_shared.enums import ExchangeId, MarketType, RadarOpportunityType, TradingMode
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_utc_ms, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.ai.client import LLMClientProtocol
from alphalynx_engine.radar.models import (
    HistoricalPerformanceStats,
    L1TickerSnapshot,
    RadarEvent,
    RadarFactorVector,
    RadarOpportunityReport,
    RadarQualityFilterConfig,
    RadarScoringWeights,
    StrategyRecommendation,
)

logger = get_logger(__name__)

_OPPORTUNITY_STRATEGY_MAP: dict[RadarOpportunityType, StrategyRecommendation] = {
    RadarOpportunityType.TREND_BREAKOUT: StrategyRecommendation(
        strategy_code="trend_following",
        recommended_mode=TradingMode.BALANCED,
        default_params={"entry_mode": "donchian", "trailing_stop_pct": "3.0"},
    ),
    RadarOpportunityType.RANGE_GRID: StrategyRecommendation(
        strategy_code="spot_grid",
        recommended_mode=TradingMode.STEADY,
        default_params={"grid_mode": "arithmetic", "grid_count": 12},
    ),
    RadarOpportunityType.FUNDING_ARB: StrategyRecommendation(
        strategy_code="funding_arbitrage",
        recommended_mode=TradingMode.CONSERVATIVE,
        default_params={"min_funding_rate": "0.0003", "margin_reserve_ratio": "0.35"},
    ),
    RadarOpportunityType.CROSS_EXCHANGE_SPREAD: StrategyRecommendation(
        strategy_code="cross_exchange_arbitrage",
        recommended_mode=TradingMode.STEADY,
        default_params={"min_net_spread_bps": "15"},
    ),
    RadarOpportunityType.OVERSOLD_BOUNCE: StrategyRecommendation(
        strategy_code="mean_reversion",
        recommended_mode=TradingMode.STEADY,
        default_params={"rsi_oversold": "28", "max_adx_trend": "28"},
    ),
    RadarOpportunityType.NEW_LISTING: StrategyRecommendation(
        strategy_code="momentum_breakout",
        recommended_mode=TradingMode.AGGRESSIVE,
        default_params={"volume_multiplier": "2.0", "stop_loss_pct": "5.0"},
    ),
    RadarOpportunityType.ANOMALY_ALERT: StrategyRecommendation(
        strategy_code="mean_reversion",
        recommended_mode=TradingMode.AGGRESSIVE,
        default_params={"stop_loss_pct": "3.5"},
    ),
}

_HIGH_RISK_ALERT_ONLY_TYPES: frozenset[RadarOpportunityType] = frozenset(
    {RadarOpportunityType.NEW_LISTING, RadarOpportunityType.ANOMALY_ALERT}
)


def match_strategy_for_opportunity(
    opp_type: RadarOpportunityType,
    *,
    last_price: Decimal = ZERO,
) -> StrategyRecommendation:
    """按机会类型匹配默认量化策略、交易模式与自适应价格区间参数。"""
    base = _OPPORTUNITY_STRATEGY_MAP.get(
        opp_type,
        StrategyRecommendation(
            strategy_code="trend_following",
            recommended_mode=TradingMode.STEADY,
        ),
    )
    params = dict(base.default_params)
    if opp_type == RadarOpportunityType.RANGE_GRID and last_price > ZERO:
        params["lower_price"] = str((last_price * Decimal("0.90")).quantize(Decimal("0.0001")))
        params["upper_price"] = str((last_price * Decimal("1.10")).quantize(Decimal("0.0001")))
    return StrategyRecommendation(
        strategy_code=base.strategy_code,
        recommended_mode=base.recommended_mode,
        default_params=params,
    )


class ConfigurableQualityFilter:
    """后台可配质量过滤器：验证流动性/价差/±2%深度/上线天数/下架观察/插针/黑名单。"""

    def __init__(self, config: RadarQualityFilterConfig | None = None) -> None:
        self.config = config or RadarQualityFilterConfig()

    def update_config(self, config: RadarQualityFilterConfig) -> None:
        self.config = config

    def evaluate(
        self,
        ticker: L1TickerSnapshot,
        *,
        force_include: bool = False,
    ) -> tuple[bool, tuple[str, ...]]:
        """返回 (是否通过, 淘汰原因列表)；硬黑名单与下架币始终剔除并推送给风控引擎。"""
        reasons: list[str] = []
        sym_upper = ticker.symbol.upper()
        ex_sym = f"{ticker.exchange.value.lower()}:{sym_upper}"
        cfg = self.config

        if ticker.last_price <= ZERO or ticker.bid_price <= ZERO or ticker.ask_price <= ZERO:
            reasons.append("invalid_quote")
        if sym_upper in cfg.platform_blacklist or ex_sym in cfg.platform_blacklist:
            reasons.append("platform_blacklist")
        if sym_upper in cfg.delisting_symbols or ex_sym in cfg.delisting_symbols:
            reasons.append("delisting_list")
        if sym_upper in cfg.watchlist_symbols or ex_sym in cfg.watchlist_symbols:
            reasons.append("watchlist")
        if abs(ticker.spike_5m_pct) > cfg.max_spike_5m_pct:
            reasons.append("abnormal_spike")

        # 绝对禁止交易类（黑名单/下架/无效报价）即使 force_include 也不得放行
        hard_blocked = any(
            r in ("invalid_quote", "platform_blacklist", "delisting_list") for r in reasons
        )
        if hard_blocked:
            return False, tuple(reasons)
        if force_include:
            return True, ()

        if not ticker.is_new_listing:
            if ticker.listing_days < cfg.min_listing_days:
                reasons.append("insufficient_listing_days")
            if ticker.volume_24h_usdt < cfg.min_volume_24h_usdt:
                reasons.append("low_volume_24h")
        spread_pct = ((ticker.ask_price - ticker.bid_price) / ticker.last_price) * HUNDRED
        if spread_pct > cfg.max_spread_pct:
            reasons.append("wide_spread")
        if ticker.depth_2pct_usdt is not None and ticker.depth_2pct_usdt < cfg.min_depth_2pct_usdt:
            reasons.append("shallow_depth_2pct")

        return len(reasons) == 0, tuple(reasons)


class RadarScoringEngine:
    """可调权重多因子评分、7 类机会识别与机会生命周期状态变更发布器。"""

    def __init__(self, weights: RadarScoringWeights | None = None) -> None:
        self.weights = weights or RadarScoringWeights()
        self._previous: dict[tuple[ExchangeId, MarketType, str], RadarOpportunityReport] = {}

    def update_weights(self, weights: RadarScoringWeights) -> None:
        self.weights = weights

    @staticmethod
    def classify(
        ticker: L1TickerSnapshot,
        fv: RadarFactorVector,
    ) -> RadarOpportunityType:
        """按主导因子精确划分为 7 类机会之一。"""
        if ticker.is_new_listing:
            return RadarOpportunityType.NEW_LISTING
        if fv.liquidation_cluster_usdt >= Decimal("2000000") or abs(ticker.spike_5m_pct) >= Decimal(
            "10"
        ):
            return RadarOpportunityType.ANOMALY_ALERT
        if fv.cross_exchange_spread_pct >= Decimal("0.35"):
            return RadarOpportunityType.CROSS_EXCHANGE_SPREAD
        if fv.funding_arb_net_annualized_pct >= Decimal("12"):
            return RadarOpportunityType.FUNDING_ARB
        if ticker.price_change_pct_24h <= Decimal("-6") and fv.orderbook_imbalance >= Decimal(
            "0.15"
        ):
            return RadarOpportunityType.OVERSOLD_BOUNCE
        if (
            fv.n_day_high_breakout_pct > ZERO
            or fv.volume_surge_mult >= Decimal("2.0")
            or abs(ticker.price_change_pct_24h) >= Decimal("7")
        ):
            return RadarOpportunityType.TREND_BREAKOUT
        return RadarOpportunityType.RANGE_GRID

    def score_one(
        self,
        ticker: L1TickerSnapshot,
        fv: RadarFactorVector,
        *,
        is_active_bot_symbol: bool = False,
        history_map: dict[RadarOpportunityType, HistoricalPerformanceStats] | None = None,
    ) -> RadarOpportunityReport:
        """按后台可调权重计算 0-100 综合分，自动绑定策略推荐并标记风险属性。"""
        w = self.weights
        mom_score = max(
            fv.momentum_rank_pct,
            min(abs(ticker.price_change_pct_24h) * Decimal("4"), HUNDRED),
        )
        vol_surge_score = min(fv.volume_surge_mult * Decimal("20"), HUNDRED)
        raw_brk = max(fv.n_day_high_breakout_pct, fv.n_day_low_breakout_pct) * Decimal("20")
        oi_trend = min(abs(fv.oi_change_pct) * Decimal("8"), HUNDRED)
        brk_score = min(max(raw_brk, oi_trend), HUNDRED)
        rel_btc_score = min(
            max(ZERO, fv.rel_strength_btc_pct + Decimal("10")) * Decimal("5"),
            HUNDRED,
        )
        vol_exp_score = min(fv.volatility_expansion_ratio * Decimal("40"), HUNDRED)
        fr_arb_score = min(fv.funding_arb_net_annualized_pct * Decimal("2.5"), HUNDRED)
        ob_score = min(
            abs(fv.orderbook_imbalance) * HUNDRED * Decimal("1.5")
            + min(abs(fv.oi_change_pct) * Decimal("3"), Decimal("30")),
            HUNDRED,
        )
        liq_score = min((fv.liquidation_cluster_usdt / Decimal("5000000")) * HUNDRED, HUNDRED)
        spread_basis_score = min(
            (fv.cross_exchange_spread_pct + abs(fv.spot_futures_basis_pct)) * Decimal("40"),
            HUNDRED,
        )

        liq_bonus = ZERO
        if ticker.volume_24h_usdt >= Decimal("100000000"):
            liq_bonus = Decimal("12")
        elif ticker.volume_24h_usdt >= Decimal("10000000"):
            liq_bonus = Decimal("8")
        elif ticker.volume_24h_usdt >= Decimal("1000000"):
            liq_bonus = Decimal("4")

        weighted = (
            mom_score * w.momentum_weight
            + vol_surge_score * w.volume_surge_weight
            + brk_score * w.breakout_weight
            + rel_btc_score * w.relative_btc_weight
            + vol_exp_score * w.volatility_weight
            + fr_arb_score * w.funding_arb_weight
            + ob_score * w.orderbook_micro_weight
            + liq_score * w.liquidation_anomaly_weight
            + spread_basis_score * w.spread_basis_weight
            + liq_bonus
        )
        if ticker.is_new_listing:
            weighted = max(weighted, Decimal("78"))

        final_score = max(ZERO, min(HUNDRED, weighted.quantize(Decimal("0.01"))))
        l1_score = max(
            ZERO,
            min(
                HUNDRED,
                (
                    mom_score * Decimal("0.4")
                    + vol_surge_score * Decimal("0.3")
                    + fr_arb_score * Decimal("0.3")
                ).quantize(Decimal("0.01")),
            ),
        )
        l2_score = max(
            ZERO,
            min(
                HUNDRED,
                ((ob_score * Decimal("0.6")) + (liq_score * Decimal("0.4"))).quantize(
                    Decimal("0.01")
                ),
            ),
        )

        opp_type = self.classify(ticker, fv)
        rec = match_strategy_for_opportunity(opp_type, last_price=ticker.last_price)
        hist = history_map.get(opp_type) if history_map else None

        return RadarOpportunityReport(
            opportunity_id=uuid.uuid4().hex,
            exchange=ticker.exchange,
            market_type=ticker.market_type,
            symbol=ticker.symbol,
            opportunity_type=opp_type,
            score=final_score,
            l1_score=l1_score,
            l2_score=l2_score,
            factors=fv.as_dict(),
            ai_summary=(
                f"{ticker.symbol} 综合分 {final_score}，归类 {opp_type.value}，"
                f"推荐策略 {rec.strategy_code}（{rec.recommended_mode.value}）"
            ),
            is_active_bot_symbol=is_active_bot_symbol,
            detected_at_ms=ticker.event_ts_ms or to_utc_ms(utc_now()),
            last_price=ticker.last_price,
            recommended_strategy=rec.strategy_code,
            recommended_mode=rec.recommended_mode,
            recommended_params=rec.default_params,
            ai_recommended_strategy=rec.strategy_code,
            auto_trade_allowed_by_default=(opp_type not in _HIGH_RISK_ALERT_ONLY_TYPES),
            historical_performance=hist,
        )

    def detect_state_changes(
        self,
        current_reports: list[RadarOpportunityReport],
        *,
        now_ms: int = 0,
    ) -> list[RadarEvent]:
        """对比上一帧机会列表，生成新出现 / 分数大幅变化 / 消失状态事件。"""
        ts_ms = now_ms or to_utc_ms(utc_now())
        cur_map = {(r.exchange, r.market_type, r.symbol): r for r in current_reports}
        events: list[RadarEvent] = []

        for key, rep in cur_map.items():
            prev = self._previous.get(key)
            if prev is None and rep.score >= self.weights.disappear_below_score:
                events.append(
                    RadarEvent(
                        event_id=uuid.uuid4().hex,
                        event_type="appeared",
                        exchange=rep.exchange,
                        market_type=rep.market_type,
                        symbol=rep.symbol,
                        opportunity_type=rep.opportunity_type,
                        prev_score=None,
                        new_score=rep.score,
                        payload={"recommended_strategy": rep.recommended_strategy},
                        occurred_at_ms=ts_ms,
                    )
                )
            elif (
                prev is not None
                and abs(rep.score - prev.score) >= self.weights.score_jump_threshold
            ):
                events.append(
                    RadarEvent(
                        event_id=uuid.uuid4().hex,
                        event_type="score_jump",
                        exchange=rep.exchange,
                        market_type=rep.market_type,
                        symbol=rep.symbol,
                        opportunity_type=rep.opportunity_type,
                        prev_score=prev.score,
                        new_score=rep.score,
                        payload={"delta": str(rep.score - prev.score)},
                        occurred_at_ms=ts_ms,
                    )
                )

        for key, prev in self._previous.items():
            cur = cur_map.get(key)
            if cur is None or cur.score < self.weights.disappear_below_score:
                events.append(
                    RadarEvent(
                        event_id=uuid.uuid4().hex,
                        event_type="disappeared",
                        exchange=prev.exchange,
                        market_type=prev.market_type,
                        symbol=prev.symbol,
                        opportunity_type=prev.opportunity_type,
                        prev_score=prev.score,
                        new_score=cur.score if cur is not None else ZERO,
                        payload={},
                        occurred_at_ms=ts_ms,
                    )
                )

        self._previous = cur_map
        return events


class _AiCacheEntry:
    __slots__ = ("expires_at_ms", "main_risk", "recommended_strategy", "summary")

    def __init__(
        self,
        *,
        summary: str,
        recommended_strategy: str,
        main_risk: str,
        expires_at_ms: int,
    ) -> None:
        self.summary = summary
        self.recommended_strategy = recommended_strategy
        self.main_risk = main_risk
        self.expires_at_ms = expires_at_ms


class RadarAiInterpreter:
    """DeepSeek 每 15 分钟对每类前 N 个机会生成 JSON 解读，结果全局共享缓存。"""

    def __init__(
        self,
        *,
        llm_client: LLMClientProtocol | None = None,
        top_per_category: int = 3,
        cache_ttl_ms: int = 900_000,  # 15 分钟
    ) -> None:
        self._llm = llm_client
        self._top_k = max(1, top_per_category)
        self._ttl_ms = max(1000, cache_ttl_ms)
        self._cache: dict[tuple[RadarOpportunityType, str], _AiCacheEntry] = {}

    async def enrich_reports(
        self,
        reports: list[RadarOpportunityReport],
        *,
        now_ms: int = 0,
    ) -> list[RadarOpportunityReport]:
        ts_ms = now_ms or to_utc_ms(utc_now())

        # 按机会类型选出排名前 N 的候选触发缓存刷新
        grouped: dict[RadarOpportunityType, list[RadarOpportunityReport]] = {}
        for rep in reports:
            grouped.setdefault(rep.opportunity_type, []).append(rep)

        top_targets: set[tuple[RadarOpportunityType, str]] = set()
        for opp_type, items in grouped.items():
            items.sort(key=lambda r: r.score, reverse=True)
            for item in items[: self._top_k]:
                top_targets.add((opp_type, item.symbol))

        out: list[RadarOpportunityReport] = []
        for rep in reports:
            cache_key = (rep.opportunity_type, rep.symbol)
            entry = self._cache.get(cache_key)
            if cache_key in top_targets and (entry is None or ts_ms >= entry.expires_at_ms):
                entry = await self._generate_interpretation(rep, ts_ms=ts_ms)
                self._cache[cache_key] = entry

            if entry is not None:
                out.append(
                    RadarOpportunityReport(
                        opportunity_id=rep.opportunity_id,
                        exchange=rep.exchange,
                        market_type=rep.market_type,
                        symbol=rep.symbol,
                        opportunity_type=rep.opportunity_type,
                        score=rep.score,
                        l1_score=rep.l1_score,
                        l2_score=rep.l2_score,
                        factors=rep.factors,
                        ai_summary=entry.summary,
                        is_active_bot_symbol=rep.is_active_bot_symbol,
                        detected_at_ms=rep.detected_at_ms,
                        last_price=rep.last_price,
                        recommended_strategy=rep.recommended_strategy,
                        recommended_mode=rep.recommended_mode,
                        recommended_params=rep.recommended_params,
                        ai_recommended_strategy=entry.recommended_strategy,
                        ai_main_risk=entry.main_risk,
                        auto_trade_allowed_by_default=rep.auto_trade_allowed_by_default,
                        historical_performance=rep.historical_performance,
                    )
                )
            else:
                out.append(rep)
        return out

    async def _generate_interpretation(
        self,
        rep: RadarOpportunityReport,
        *,
        ts_ms: int,
    ) -> _AiCacheEntry:
        fallback_risk = (
            "高波动插针或流动性骤降风险"
            if rep.opportunity_type in _HIGH_RISK_ALERT_ONLY_TYPES
            else "方向反转或突发资金费率回归风险"
        )
        if self._llm is None:
            return _AiCacheEntry(
                summary=rep.ai_summary,
                recommended_strategy=rep.recommended_strategy,
                main_risk=fallback_risk,
                expires_at_ms=ts_ms + self._ttl_ms,
            )

        try:
            raw = await self._llm.complete(
                system_prompt=(
                    "你是 AlphaLynx 量化雷达分析师。严格只输出合法 JSON："
                    '{"summary":"一句话机会解读","recommended_strategy":"策略code","main_risk":"主要风险"}。'
                ),
                user_prompt=(
                    f"标的={rep.symbol}, 类型={rep.opportunity_type.value}, 评分={rep.score}, "
                    f"因子={json.dumps({k: str(v) for k, v in rep.factors.items()})}"
                ),
                temperature=0.1,
            )
            cleaned = raw.strip().removeprefix("```json").removesuffix("```").strip()
            parsed = json.loads(cleaned)
            return _AiCacheEntry(
                summary=str(parsed.get("summary") or rep.ai_summary),
                recommended_strategy=str(
                    parsed.get("recommended_strategy") or rep.recommended_strategy
                ),
                main_risk=str(parsed.get("main_risk") or fallback_risk),
                expires_at_ms=ts_ms + self._ttl_ms,
            )
        except Exception as exc:
            logger.warning("radar_ai_interpret_fallback", symbol=rep.symbol, error=str(exc))
            return _AiCacheEntry(
                summary=rep.ai_summary,
                recommended_strategy=rep.recommended_strategy,
                main_risk=fallback_risk,
                expires_at_ms=ts_ms + self._ttl_ms,
            )


class RadarPersistenceService:
    """持久化每分钟 radar_snapshots、radar_events，并统计历史 1h/4h/24h 事后表现。"""

    @staticmethod
    async def save_minute_snapshots(
        session: AsyncSession,
        reports: list[RadarOpportunityReport],
        *,
        captured_at: datetime | None = None,
    ) -> int:
        ts = (captured_at or utc_now()).replace(second=0, microsecond=0)
        for rep in reports:
            session.add(
                RadarSnapshot(
                    captured_at=ts,
                    exchange=rep.exchange.value,
                    market_type=rep.market_type.value,
                    symbol=rep.symbol,
                    opportunity_type=rep.opportunity_type.value,
                    score=rep.score,
                    price=rep.last_price if rep.last_price > ZERO else ONE,
                    factors_json={k: format(v, "f") for k, v in rep.factors.items()},
                )
            )
        await session.flush()
        return len(reports)

    @staticmethod
    async def save_events(
        session: AsyncSession,
        events: list[RadarEvent],
    ) -> int:
        for ev in events:
            session.add(
                RadarEventRecord(
                    event_type=ev.event_type,
                    exchange=ev.exchange.value,
                    market_type=ev.market_type.value,
                    symbol=ev.symbol,
                    opportunity_type=ev.opportunity_type.value if ev.opportunity_type else None,
                    prev_score=ev.prev_score,
                    new_score=ev.new_score,
                    payload_json=ev.payload,
                )
            )
        await session.flush()
        return len(events)

    @staticmethod
    async def evaluate_outcomes(
        session: AsyncSession,
        *,
        latest_prices: dict[tuple[str, str], Decimal],
        now: datetime | None = None,
    ) -> int:
        """回填历史 radar_snapshots 在 1h / 4h / 24h 后的实际涨跌幅。"""
        ref_now = now or utc_now()
        rows = (
            await session.scalars(
                select(RadarSnapshot).where(RadarSnapshot.outcome_evaluated_at.is_(None)).limit(500)
            )
        ).all()
        updated = 0
        for row in rows:
            cap = row.captured_at
            if cap.tzinfo is None:
                from datetime import UTC

                cap = cap.replace(tzinfo=UTC)
            cur_px = latest_prices.get((row.exchange, row.symbol))
            if cur_px is None or row.price <= ZERO:
                continue
            ret_pct = ((cur_px - row.price) / row.price) * HUNDRED
            elapsed = ref_now - cap
            if elapsed >= timedelta(hours=1) and row.return_1h_pct is None:
                row.return_1h_pct = ret_pct
            if elapsed >= timedelta(hours=4) and row.return_4h_pct is None:
                row.return_4h_pct = ret_pct
            if elapsed >= timedelta(hours=24) and row.return_24h_pct is None:
                row.return_24h_pct = ret_pct
                row.outcome_evaluated_at = ref_now
            updated += 1
        await session.flush()
        return updated

    @staticmethod
    async def compute_historical_stats(
        session: AsyncSession,
    ) -> dict[RadarOpportunityType, HistoricalPerformanceStats]:
        """汇总各类信号在 1h / 4h / 24h 后的平均收益率与 24h 胜率（展示“该类信号历史表现”）。"""
        rows = (
            await session.scalars(
                select(RadarSnapshot).where(RadarSnapshot.return_1h_pct.is_not(None))
            )
        ).all()
        buckets: dict[str, list[RadarSnapshot]] = {}
        for row in rows:
            buckets.setdefault(row.opportunity_type, []).append(row)

        stats: dict[RadarOpportunityType, HistoricalPerformanceStats] = {}
        for opp_str, items in buckets.items():
            try:
                opp_enum = RadarOpportunityType(opp_str)
            except ValueError:
                continue
            r1 = [r.return_1h_pct for r in items if r.return_1h_pct is not None]
            r4 = [r.return_4h_pct for r in items if r.return_4h_pct is not None]
            r24 = [r.return_24h_pct for r in items if r.return_24h_pct is not None]
            avg1 = (sum(r1, ZERO) / Decimal(len(r1))) if r1 else ZERO
            avg4 = (sum(r4, ZERO) / Decimal(len(r4))) if r4 else ZERO
            avg24 = (sum(r24, ZERO) / Decimal(len(r24))) if r24 else ZERO
            wins24 = sum(1 for v in r24 if v > ZERO)
            wr24 = (Decimal(wins24) / Decimal(len(r24)) * HUNDRED) if r24 else ZERO
            stats[opp_enum] = HistoricalPerformanceStats(
                opportunity_type=opp_enum,
                sample_count=len(items),
                avg_return_1h_pct=avg1.quantize(Decimal("0.01")),
                avg_return_4h_pct=avg4.quantize(Decimal("0.01")),
                avg_return_24h_pct=avg24.quantize(Decimal("0.01")),
                win_rate_24h_pct=wr24.quantize(Decimal("0.01")),
            )
        return stats
