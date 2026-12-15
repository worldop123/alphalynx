"""tests/test_radar_full_pipeline.py — Lynx Radar 全链路与 5500 对压测测试。"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from alphalynx_engine.radar import (
    AnnouncementMonitor,
    ConditionTreeEvaluator,
    IncrementalFactorEngine,
    L1StreamManager,
    L1TickerSnapshot,
    L2DepthSnapshot,
    L2SubscriptionManager,
    LynxRadarScanner,
    RadarAiInterpreter,
    RadarAutoTradeGuard,
    RadarPersistenceService,
    RadarQualityFilter,
    RadarQualityFilterConfig,
    RadarScoringEngine,
    RadarScoringWeights,
    RadarTierFilter,
    RadarUniverseManager,
    RadarUniverseRule,
    SavedFilterMatcher,
)
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk.audit import PlatformRiskController
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RiskEvaluationContext,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RadarOpportunityType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.types import ONE, ZERO
from tests.test_realtime_and_streams import _InMemoryRedisStream


class _CountingLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.calls = 0
        self._payload = payload

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        _ = (system_prompt, user_prompt, temperature)
        self.calls += 1
        return json.dumps(self._payload, ensure_ascii=False)


def test_l1_streams_aggregate_sharding_and_dynamic_new_listing() -> None:
    mgr = L1StreamManager(default_shard_limit=2)
    markets = [
        (ExchangeId.BINANCE, MarketType.LINEAR_PERP, "BTC/USDT:USDT"),
        (ExchangeId.BINANCE, MarketType.LINEAR_PERP, "ETH/USDT:USDT"),
        (ExchangeId.OKX, MarketType.SPOT, "BTC/USDT"),
        (ExchangeId.OKX, MarketType.SPOT, "ETH/USDT"),
        (ExchangeId.OKX, MarketType.SPOT, "SOL/USDT"),
    ]
    shards = mgr.sync_markets(markets)
    bn_shards = [s for s in shards if s.exchange == ExchangeId.BINANCE]
    okx_shards = [s for s in shards if s.exchange == ExchangeId.OKX]
    assert len(bn_shards) == 1
    assert bn_shards[0].mode == "all_market_aggregate"
    assert "!miniTicker@arr" in bn_shards[0].streams_or_symbols
    assert "!markPrice@arr@1s" in bn_shards[0].streams_or_symbols
    assert "!forceOrder@arr" in bn_shards[0].streams_or_symbols
    assert len(okx_shards) == 1 and okx_shards[0].mode == "sharded_tickers"

    # 新币上线事件到达后自动加入订阅集合；下架自动移出
    mgr.on_symbol_diff(
        event_type="new_listing",
        exchange=ExchangeId.OKX,
        market_type=MarketType.SPOT,
        symbol="LYNX/USDT",
    )
    assert mgr.total_subscribed_symbols == 6

    # 验证 Binance 全市场聚合流解析（markPrice + forceOrder + miniTicker）
    mgr.ingest_binance_mark_price_arr([{"s": "BTCUSDT", "r": "0.0005", "p": "95100"}])
    mgr.ingest_binance_force_order_arr({"o": {"s": "BTCUSDT", "p": "95000", "q": "10"}})
    snaps = mgr.parse_binance_mini_ticker_arr(
        [
            {
                "s": "BTCUSDT",
                "c": "95000",
                "o": "90000",
                "h": "96000",
                "l": "89500",
                "q": "500000000",
                "E": 1234,
            }
        ]
    )
    assert len(snaps) == 1
    assert snaps[0].symbol == "BTC/USDT:USDT"
    assert snaps[0].funding_rate == Decimal("0.0005")
    assert snaps[0].liquidation_1h_usdt == Decimal("950000")

    mgr.on_symbol_diff(
        event_type="delisted",
        exchange=ExchangeId.OKX,
        market_type=MarketType.SPOT,
        symbol="LYNX/USDT",
    )
    assert mgr.total_subscribed_symbols == 5


def test_l2_subscription_manager_top_n_active_bots_and_hysteresis() -> None:
    sub_mgr = L2SubscriptionManager(
        top_n_per_exchange=2,
        hysteresis_rank_buffer=1,
        min_hold_ms=60_000,
    )
    engine = RadarScoringEngine()

    def _rep(sym: str, score: str) -> Any:
        snap = L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.LINEAR_PERP,
            symbol=sym,
            last_price=Decimal("100"),
            bid_price=Decimal("99.9"),
            ask_price=Decimal("100.1"),
            volume_24h_usdt=Decimal("5000000"),
            price_change_pct_24h=Decimal("5"),
        )
        from alphalynx_engine.radar.models import RadarFactorVector

        rep = engine.score_one(snap, RadarFactorVector())
        from dataclasses import replace

        return replace(rep, score=Decimal(score))

    # 初始订阅 Top 2 (A, B) + 机器人持仓 Z
    d1 = sub_mgr.reconcile(
        reports=[
            _rep("A/USDT", "90"),
            _rep("B/USDT", "80"),
            _rep("C/USDT", "70"),
            _rep("D/USDT", "60"),
            _rep("Z/USDT", "20"),
        ],
        active_bot_symbols={"Z/USDT"},
        now_ms=1_000,
    )
    active_syms_1 = {t.symbol for t in d1.active}
    assert active_syms_1 == {"A/USDT", "B/USDT", "Z/USDT"}

    # B 跌至第 3 名（在 buffer=1 内且未满最短驻留期）-> 不退订 B，避免频繁切换
    d2 = sub_mgr.reconcile(
        reports=[
            _rep("A/USDT", "90"),
            _rep("C/USDT", "85"),
            _rep("B/USDT", "75"),
            _rep("D/USDT", "60"),
        ],
        active_bot_symbols={"Z/USDT"},
        now_ms=20_000,
    )
    assert "B/USDT" in {t.symbol for t in d2.active}
    assert len(d2.unsubscribe_remove) == 0

    # 超过驻留期且 B 跌至第 4 名（超出 Top2+buffer1）-> 正式退订 B，D 进入 Top2
    d3 = sub_mgr.reconcile(
        reports=[
            _rep("A/USDT", "90"),
            _rep("D/USDT", "88"),
            _rep("C/USDT", "85"),
            _rep("B/USDT", "50"),
        ],
        active_bot_symbols={"Z/USDT"},
        now_ms=100_000,
    )
    assert "B/USDT" in {t.symbol for t in d3.unsubscribe_remove}
    assert "D/USDT" in {t.symbol for t in d3.active}


async def test_announcement_monitor_okx_binance_rss_and_deepseek() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if "okx.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "code": "0",
                    "data": [
                        {
                            "totalPage": "1",
                            "details": [
                                {
                                    "annId": "okx-1",
                                    "title": "OKX will list LYNX (LYNX) for spot trading",
                                    "url": "https://www.okx.com/help/1",
                                    "pTime": "1700000000000",
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "data": {
                    "catalogs": [
                        {
                            "articles": [
                                {
                                    "id": 9001,
                                    "code": "bn-delist",
                                    "title": "Binance Will Delist BADCOIN on 2026-12-20",
                                    "releaseDate": 1700000005000,
                                }
                            ]
                        }
                    ]
                }
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    llm = _CountingLLM(
        {"category": "new_listing", "symbols": ["LYNX"], "summary": "OKX 即将上线 LYNX 现货"}
    )
    monitor = AnnouncementMonitor(http_client=client, llm_client=llm)

    okx_events = await monitor.poll_okx()
    assert len(okx_events) == 1
    assert okx_events[0].category == "new_listing"
    assert "LYNX" in okx_events[0].symbols
    assert okx_events[0].classified_by == "deepseek"

    # 重复轮询去重
    assert await monitor.poll_okx() == []

    monitor_kw = AnnouncementMonitor(http_client=client, llm_client=None)
    bn_events = await monitor_kw.poll_binance(catalog_ids=(161,))
    assert len(bn_events) == 1
    assert bn_events[0].category == "delisting"

    rss_xml = """<rss><channel><item>
      <title>Scheduled Wallet Maintenance for SOL Network</title>
      <link>https://binance.com/maint</link>
      <guid>rss-1</guid>
      <description>Wallet upgrade maintenance</description>
    </item></channel></rss>"""
    rss_events = await monitor_kw.parse_rss_feed(rss_xml)
    assert len(rss_events) == 1 and rss_events[0].category == "maintenance"
    await client.aclose()


async def test_quality_filter_syncs_forbidden_symbols_to_lynx_shield() -> None:
    ctrl = PlatformRiskController()
    qf = RadarQualityFilter(
        config=RadarQualityFilterConfig(
            min_volume_24h_usdt=Decimal("500000"),
            max_spread_pct=Decimal("0.5"),
            min_depth_2pct_usdt=Decimal("20000"),
            min_listing_days=3,
            max_spike_5m_pct=Decimal("20"),
            delisting_symbols=frozenset({"DELIST/USDT"}),
            watchlist_symbols=frozenset({"WATCH/USDT"}),
            platform_blacklist=frozenset({"SCAM/USDT"}),
        )
    )
    scanner = LynxRadarScanner(quality_filter=qf, risk_controller=ctrl)

    universe = [
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.SPOT,
            symbol="SOL/USDT",
            last_price=Decimal("200"),
            bid_price=Decimal("199.9"),
            ask_price=Decimal("200.1"),
            volume_24h_usdt=Decimal("50000000"),
            price_change_pct_24h=Decimal("6"),
            depth_2pct_usdt=Decimal("300000"),
            listing_days=100,
        ),
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.SPOT,
            symbol="SCAM/USDT",
            last_price=Decimal("1"),
            bid_price=Decimal("0.999"),
            ask_price=Decimal("1.001"),
            volume_24h_usdt=Decimal("10000000"),
            price_change_pct_24h=Decimal("30"),
            depth_2pct_usdt=Decimal("100000"),
        ),
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.SPOT,
            symbol="THIN/USDT",
            last_price=Decimal("2"),
            bid_price=Decimal("1.999"),
            ask_price=Decimal("2.001"),
            volume_24h_usdt=Decimal("1000000"),
            price_change_pct_24h=Decimal("3"),
            depth_2pct_usdt=Decimal("5000"),  # < 20000 深度不足
        ),
    ]
    reports = await scanner.scan(l1_universe=universe)
    assert [r.symbol for r in reports] == ["SOL/USDT"]
    assert "SCAM/USDT" in ctrl.snapshot().forbidden_symbols
    assert "THIN/USDT" in ctrl.snapshot().forbidden_symbols

    # 验证 LynxShield 对禁止交易标的拒绝开仓，但放行 reduce_only 平仓
    shield = LynxShield(signing_secret="shield-secret-at-least-32-bytes-ok")
    policy = RiskPolicy.from_mode(TradingMode.STEADY)
    acc = AccountRiskSnapshot(
        Decimal("10000"),
        Decimal("10000"),
        Decimal("10000"),
        ZERO,
    )
    res_open = shield.evaluate(
        OrderIntent(
            intent_id="i-scam-open",
            tenant_id="t",
            user_id="u",
            bot_id="b",
            credential_id="c",
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.DEMO,
            market_type=MarketType.SPOT,
            symbol="SCAM/USDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("100"),
            price=None,
            reference_price=Decimal("1"),
            stop_loss_price=Decimal("0.95"),
        ),
        policy=policy,
        account=acc,
        context=RiskEvaluationContext(platform=ctrl.snapshot()),
    )
    assert res_open.decision == RiskDecision.REJECTED
    assert res_open.rule_code == "PLATFORM_FORBIDDEN_SYMBOL"
    res_close = shield.evaluate(
        OrderIntent(
            intent_id="i-scam-close",
            tenant_id="t",
            user_id="u",
            bot_id="b",
            credential_id="c",
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.DEMO,
            market_type=MarketType.SPOT,
            symbol="SCAM/USDT",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=Decimal("100"),
            price=None,
            reference_price=Decimal("1"),
            reduce_only=True,
        ),
        policy=policy,
        account=acc,
        context=RiskEvaluationContext(platform=ctrl.snapshot()),
    )
    assert res_close.decision == RiskDecision.APPROVED


def test_all_14_incremental_factors_and_7_classifications_and_strategy_matching() -> None:
    fe = IncrementalFactorEngine()
    # 先注入 5 帧历史形成滚动窗口基线
    for _step in range(5):
        fe.compute_batch(
            [
                L1TickerSnapshot(
                    exchange=ExchangeId.OKX,
                    market_type=MarketType.SPOT,
                    symbol="BTC/USDT",
                    last_price=Decimal("90000"),
                    bid_price=Decimal("89995"),
                    ask_price=Decimal("90005"),
                    volume_24h_usdt=Decimal("1000000000"),
                    price_change_pct_24h=Decimal("1"),
                    bar_volume=Decimal("40000000"),
                    bar_high=Decimal("90500"),
                    bar_low=Decimal("89500"),
                ),
                L1TickerSnapshot(
                    exchange=ExchangeId.OKX,
                    market_type=MarketType.LINEAR_PERP,
                    symbol="SOL/USDT:USDT",
                    last_price=Decimal("200"),
                    bid_price=Decimal("199.9"),
                    ask_price=Decimal("200.1"),
                    volume_24h_usdt=Decimal("50000000"),
                    price_change_pct_24h=Decimal("2"),
                    funding_rate=Decimal("0.0002"),
                    bar_volume=Decimal("1000000"),
                    bar_high=Decimal("202"),
                    bar_low=Decimal("198"),
                ),
                L1TickerSnapshot(
                    exchange=ExchangeId.BINANCE,
                    market_type=MarketType.SPOT,
                    symbol="SOL/USDT",
                    last_price=Decimal("200"),
                    bid_price=Decimal("199.8"),
                    ask_price=Decimal("200.0"),
                    volume_24h_usdt=Decimal("80000000"),
                    price_change_pct_24h=Decimal("2"),
                ),
            ]
        )

    # 第 6 帧：SOL 放量突破 N 日高点、强势领涨 BTC、跨所正价差、OI/多空比/强平/大单/基差齐全
    l2_sol = L2DepthSnapshot(
        symbol="SOL/USDT:USDT",
        bid_depth_top5_usdt=Decimal("900000"),
        ask_depth_top5_usdt=Decimal("300000"),
        aggressive_buy_ratio=Decimal("0.75"),
        oi_change_1h_pct=Decimal("8.5"),
        long_short_ratio=Decimal("1.65"),
        large_trade_net_flow_usdt=Decimal("1200000"),
    )
    fv_map = fe.compute_batch(
        [
            L1TickerSnapshot(
                exchange=ExchangeId.OKX,
                market_type=MarketType.SPOT,
                symbol="BTC/USDT",
                last_price=Decimal("90000"),
                bid_price=Decimal("89995"),
                ask_price=Decimal("90005"),
                volume_24h_usdt=Decimal("1000000000"),
                price_change_pct_24h=Decimal("1"),
            ),
            L1TickerSnapshot(
                exchange=ExchangeId.OKX,
                market_type=MarketType.LINEAR_PERP,
                symbol="SOL/USDT:USDT",
                last_price=Decimal("212"),
                bid_price=Decimal("211.9"),
                ask_price=Decimal("212.1"),
                mark_price=Decimal("212.5"),
                spot_reference_price=Decimal("210"),
                volume_24h_usdt=Decimal("120000000"),
                price_change_pct_24h=Decimal("9"),
                funding_rate=Decimal("0.0005"),
                liquidation_1h_usdt=Decimal("600000"),
                bar_volume=Decimal("4000000"),
                bar_high=Decimal("215"),
                bar_low=Decimal("202"),
            ),
            L1TickerSnapshot(
                exchange=ExchangeId.BINANCE,
                market_type=MarketType.SPOT,
                symbol="SOL/USDT",
                last_price=Decimal("210"),
                bid_price=Decimal("209.9"),
                ask_price=Decimal("210.0"),
                volume_24h_usdt=Decimal("80000000"),
                price_change_pct_24h=Decimal("8"),
            ),
        ],
        l2_map={(ExchangeId.OKX, "SOL/USDT:USDT"): l2_sol},
    )
    sol_fv = fv_map[(ExchangeId.OKX, MarketType.LINEAR_PERP, "SOL/USDT:USDT")]
    assert sol_fv.volume_surge_mult > Decimal("2")
    assert sol_fv.n_day_high_breakout_pct > ZERO
    assert sol_fv.momentum_rank_pct == Decimal("100")
    assert sol_fv.rel_strength_btc_pct == Decimal("8")
    assert sol_fv.volatility_expansion_ratio > ONE
    assert sol_fv.funding_annualized_pct > Decimal("50")
    assert sol_fv.funding_arb_net_annualized_pct > Decimal("50")
    assert sol_fv.oi_change_pct == Decimal("8.5")
    assert sol_fv.long_short_ratio == Decimal("1.65")
    assert sol_fv.liquidation_cluster_usdt == Decimal("600000")
    assert sol_fv.orderbook_imbalance == Decimal("0.5")
    assert sol_fv.large_trade_net_flow_usdt == Decimal("1200000")
    assert sol_fv.cross_exchange_spread_pct > Decimal("0.8")
    assert sol_fv.spot_futures_basis_pct > ONE

    # 校验后台可调权重评分 + 状态跃迁事件
    se = RadarScoringEngine(weights=RadarScoringWeights(score_jump_threshold=Decimal("5")))
    rep = se.score_one(
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.LINEAR_PERP,
            symbol="SOL/USDT:USDT",
            last_price=Decimal("212"),
            bid_price=Decimal("211.9"),
            ask_price=Decimal("212.1"),
            volume_24h_usdt=Decimal("120000000"),
            price_change_pct_24h=Decimal("9"),
            is_new_listing=False,
        ),
        sol_fv,
    )
    assert ZERO <= rep.score <= Decimal("100")
    assert rep.recommended_strategy in (
        "cross_exchange_arbitrage",
        "trend_following",
        "funding_arbitrage",
    )
    evs1 = se.detect_state_changes([rep], now_ms=1000)
    assert len(evs1) == 1 and evs1[0].event_type == "appeared"
    evs2 = se.detect_state_changes([], now_ms=2000)
    assert len(evs2) == 1 and evs2[0].event_type == "disappeared"


async def test_ai_15min_global_cache_persistence_outcomes_and_universe_controls(
    tmp_path: Path,
) -> None:
    # 1. DeepSeek 15 分钟全局共享缓存
    llm = _CountingLLM(
        {
            "summary": "资金费率显著走高且多头深度占优",
            "recommended_strategy": "funding_arbitrage",
            "main_risk": "费率快速回落风险",
        }
    )
    interp = RadarAiInterpreter(llm_client=llm, top_per_category=1, cache_ttl_ms=900_000)
    scanner = LynxRadarScanner(ai_interpreter=interp)
    snap = L1TickerSnapshot(
        exchange=ExchangeId.OKX,
        market_type=MarketType.LINEAR_PERP,
        symbol="ETH/USDT:USDT",
        last_price=Decimal("3200"),
        bid_price=Decimal("3199.5"),
        ask_price=Decimal("3200.5"),
        volume_24h_usdt=Decimal("800000000"),
        price_change_pct_24h=Decimal("4"),
        funding_rate=Decimal("0.0006"),
    )
    r1 = await scanner.scan(l1_universe=[snap])
    r2 = await scanner.scan(l1_universe=[snap])
    assert llm.calls == 1  # 第二次命中 15 分钟全局共享缓存
    assert r1[0].ai_summary == r2[0].ai_summary == "资金费率显著走高且多头深度占优"
    assert r2[0].ai_main_risk == "费率快速回落风险"

    # 2. TimescaleDB radar_snapshots / radar_events 落库与 1h/4h/24h 事后表现评估
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'radar_persist.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)
    t_past = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    async with sf() as sess, sess.begin():
        await RadarPersistenceService.save_minute_snapshots(sess, r1, captured_at=t_past)
        await RadarPersistenceService.save_events(sess, scanner.last_events)
        updated = await RadarPersistenceService.evaluate_outcomes(
            sess,
            latest_prices={("okx", "ETH/USDT:USDT"): Decimal("3520")},  # +10%
            now=t_past + timedelta(hours=25),
        )
        assert updated == 1
        stats = await RadarPersistenceService.compute_historical_stats(sess)
        st = stats[r1[0].opportunity_type]
        assert st.sample_count == 1
        assert st.avg_return_24h_pct == Decimal("10.00")
        assert st.win_rate_24h_pct == Decimal("100.00")
    await engine.dispose()

    # 3. AND/OR 条件树筛选器 + 实时增量匹配 + RadarUniverse 动态币池冷却期与换币成本校验
    tree = {
        "op": "AND",
        "rules": [
            {"factor": "score", "cmp": ">=", "value": "30"},
            {
                "op": "OR",
                "rules": [
                    {"factor": "funding_arb_net_annualized_pct", "cmp": ">=", "value": "10"},
                    {"factor": "volume_surge_mult", "cmp": ">", "value": "5"},
                ],
            },
        ],
    }
    assert ConditionTreeEvaluator.matches(tree, r1[0]) is True

    matcher = SavedFilterMatcher()
    matcher.register_filter(filter_id="f1", user_id="u-elite", tree=tree)
    hits = matcher.match_batch(r1)
    assert len(hits) == 1 and hits[0]["matched"][0]["symbol"] == "ETH/USDT:USDT"

    # Centrifugo radar:opportunities 与用户条件命中提醒通道广播
    redis_mock = _InMemoryRedisStream()
    bus = RedisEventBus(redis_mock)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    scanner_push = LynxRadarScanner(filter_matcher=matcher)
    delayed_snap = L1TickerSnapshot(
        exchange=ExchangeId.OKX,
        market_type=MarketType.LINEAR_PERP,
        symbol="ETH/USDT:USDT",
        last_price=Decimal("3200"),
        bid_price=Decimal("3199.5"),
        ask_price=Decimal("3200.5"),
        volume_24h_usdt=Decimal("800000000"),
        price_change_pct_24h=Decimal("4"),
        funding_rate=Decimal("0.0006"),
        event_ts_ms=1_000,  # 超过 5 分钟延迟窗口以同时验证 radar:free 延迟推送
    )
    await scanner_push.scan(l1_universe=[delayed_snap], bus=bus, seq_tracker=seq)
    channels = [
        json.loads(entry[1][b"envelope"].decode())["channel"] for entry in redis_mock.entries
    ]
    assert "radar:opportunities" in channels
    assert "radar:free" in channels
    assert "user:u-elite" in channels

    # RadarUniverse 轮动规则（冷却期 + 换币成本）
    uni_mgr = RadarUniverseManager()
    rule = RadarUniverseRule(
        min_score=Decimal("30"),
        top_n=1,
        rotation_interval_seconds=60,
        cooldown_seconds=3600,
        estimated_switch_cost_bps=Decimal("500"),  # 高换币成本门坎 5% (= 5分)
        min_edge_over_cost_bps=Decimal("500"),
        on_remove_action="close_immediately",
    )
    rot1 = uni_mgr.evaluate_rotation(
        bot_id="bot-uni-1",
        rule=rule,
        current_pool=["OLD/USDT"],
        opportunities=r1,
        now_ms=1_000_000,
    )
    assert rot1.removal_action == "close_immediately"
    assert "OLD/USDT" in rot1.remove

    # 套餐延迟过滤与高危机会安全门禁
    assert (
        len(RadarTierFilter.filter_for_tier(r1, plan_tier="free", now_ms=r1[0].detected_at_ms)) == 0
    )
    assert (
        len(RadarTierFilter.filter_for_tier(r1, plan_tier="pro", now_ms=r1[0].detected_at_ms)) == 1
    )
    ok_steady, _ = RadarAutoTradeGuard.check_auto_trade_eligibility(
        opportunity_type=RadarOpportunityType.NEW_LISTING,
        trading_mode=TradingMode.STEADY,
        auto_trade_enabled=True,
        risk_acknowledged=True,
    )
    assert ok_steady is False
    ok_no_ack, _ = RadarAutoTradeGuard.check_auto_trade_eligibility(
        opportunity_type=RadarOpportunityType.ANOMALY_ALERT,
        trading_mode=TradingMode.AGGRESSIVE,
        auto_trade_enabled=True,
        risk_acknowledged=False,
    )
    assert ok_no_ack is False
    ok_pass, _ = RadarAutoTradeGuard.check_auto_trade_eligibility(
        opportunity_type=RadarOpportunityType.NEW_LISTING,
        trading_mode=TradingMode.AGGRESSIVE,
        auto_trade_enabled=True,
        risk_acknowledged=True,
    )
    assert ok_pass is True


def test_benchmark_5_exchanges_5500_symbols_under_2_seconds() -> None:
    from scripts.benchmark_radar_5000 import run_benchmark

    res = run_benchmark(num_per_exchange=1100, max_allowed_seconds=2.0)
    assert res["exchanges"] == 5
    assert res["total_symbols"] == 5500
    assert float(res["elapsed_seconds"]) < 2.0
