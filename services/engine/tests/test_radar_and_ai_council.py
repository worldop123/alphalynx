"""tests/test_radar_and_ai_council.py — Lynx Radar 两级扫描、轮动与 Lynx Council/小灵测试。"""

import json
from decimal import Decimal

from alphalynx_engine.ai.assistant import XiaoLingAssistant
from alphalynx_engine.ai.council import LynxCouncilService
from alphalynx_engine.radar.models import L1TickerSnapshot, L2DepthSnapshot
from alphalynx_engine.radar.scanner import DynamicCoinPoolRotator, LynxRadarScanner
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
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
from tests.test_realtime_and_streams import _InMemoryRedisStream


class _MockLLM:
    def __init__(self, reply_text: str) -> None:
        self._reply = reply_text

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        _ = (system_prompt, user_prompt, temperature)
        return self._reply


async def test_lynx_radar_two_stage_scan_and_coin_pool_rotation() -> None:
    redis_mock = _InMemoryRedisStream()
    bus = RedisEventBus(redis_mock)  # type: ignore[arg-type]
    seq = ChannelSequenceTracker()
    scanner = LynxRadarScanner(l2_candidate_limit=2, min_l1_score_for_l2=Decimal("40"))

    universe = [
        # 高分动量币
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.LINEAR_PERP,
            symbol="SOL/USDT:USDT",
            last_price=Decimal("210"),
            bid_price=Decimal("209.9"),
            ask_price=Decimal("210.1"),
            volume_24h_usdt=Decimal("200000000"),
            price_change_pct_24h=Decimal("18"),
            funding_rate=Decimal("0.0002"),
        ),
        # 新币上线（低历史成交量但强制保留并加分）
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.SPOT,
            symbol="LYNX/USDT",
            last_price=Decimal("1.5"),
            bid_price=Decimal("1.499"),
            ask_price=Decimal("1.501"),
            volume_24h_usdt=Decimal("200000"),
            price_change_pct_24h=Decimal("24"),
            is_new_listing=True,
        ),
        # 垃圾币（高点差低流动性，应被质量过滤器剔除）
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.SPOT,
            symbol="ILLIQ/USDT",
            last_price=Decimal("1"),
            bid_price=Decimal("0.90"),
            ask_price=Decimal("1.10"),
            volume_24h_usdt=Decimal("1000"),
            price_change_pct_24h=Decimal("50"),
        ),
        # 机器人正在交易的低波币（强制纳入 L2 深扫）
        L1TickerSnapshot(
            exchange=ExchangeId.OKX,
            market_type=MarketType.LINEAR_PERP,
            symbol="BTC/USDT:USDT",
            last_price=Decimal("95000"),
            bid_price=Decimal("94999"),
            ask_price=Decimal("95001"),
            volume_24h_usdt=Decimal("1500000000"),
            price_change_pct_24h=Decimal("1.2"),
        ),
    ]

    l2_called_for: list[str] = []

    async def _fetch_l2(ticker: L1TickerSnapshot) -> L2DepthSnapshot:
        l2_called_for.append(ticker.symbol)
        return L2DepthSnapshot(
            symbol=ticker.symbol,
            bid_depth_top5_usdt=Decimal("800000"),
            ask_depth_top5_usdt=Decimal("200000"),
            aggressive_buy_ratio=Decimal("0.78"),
            oi_change_1h_pct=Decimal("7.5"),
        )

    reports = await scanner.scan(
        l1_universe=universe,
        active_bot_symbols={"BTC/USDT:USDT"},
        l2_fetcher=_fetch_l2,
        bus=bus,
        seq_tracker=seq,
    )

    assert "ILLIQ/USDT" not in l2_called_for
    assert "BTC/USDT:USDT" in l2_called_for
    assert any(r.opportunity_type == RadarOpportunityType.NEW_LISTING for r in reports)
    assert len(redis_mock.entries) == 1

    # 动态币池轮动
    rotator = DynamicCoinPoolRotator(
        max_pool_size=2,
        min_enter_score=Decimal("50"),
        min_keep_score=Decimal("45"),
    )
    rot = rotator.compute_rotation(
        current_pool=["OLDCOIN/USDT", "BTC/USDT:USDT"],
        opportunities=reports,
    )
    assert "OLDCOIN/USDT" in rot.remove
    assert len(rot.final_pool) == 2


async def test_lynx_council_respects_shield_veto_and_xiaoling_assistant() -> None:
    shield = LynxShield(signing_secret="shield-signing-secret-at-least-32-bytes")
    mock_llm = _MockLLM(
        json.dumps({"stance": "bullish", "confidence": 85, "rationale": "动量与深度均走强"})
    )
    council = LynxCouncilService(llm_client=mock_llm, shield=shield)

    scanner = LynxRadarScanner()
    opp = (
        await scanner.scan(
            l1_universe=[
                L1TickerSnapshot(
                    exchange=ExchangeId.OKX,
                    market_type=MarketType.LINEAR_PERP,
                    symbol="BTC/USDT:USDT",
                    last_price=Decimal("95000"),
                    bid_price=Decimal("94995"),
                    ask_price=Decimal("95005"),
                    volume_24h_usdt=Decimal("500000000"),
                    price_change_pct_24h=Decimal("16"),
                    funding_rate=Decimal("0.0008"),
                )
            ]
        )
    )[0]

    # AI 建议 10x 杠杆，但用户处于稳健模式（上限 3x） -> 必须被 Lynx Shield 一票否决！
    unsafe_ai_intent = OrderIntent(
        intent_id="ai-intent-1",
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.001"),
        price=None,
        reference_price=Decimal("95000"),
        leverage=Decimal("10"),
        strategy_code="trend_ema",
        ai_assisted=True,
    )
    steady = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("trend_ema",))
    acct = AccountRiskSnapshot(Decimal("10000"), Decimal("10000"), Decimal("10000"), Decimal("0"))

    decision = await council.deliberate(
        opportunity=opp,
        proposed_intent=unsafe_ai_intent,
        policy=steady,
        account=acct,
    )
    assert len(decision.experts) == 4
    assert decision.consensus_stance == "bullish"
    assert decision.shield_decision == RiskDecision.REJECTED
    assert decision.shield_rule_code == "MAX_LEVERAGE_EXCEEDED"
    assert decision.approved_token is None

    # 小灵 AI 助手（含离线降级测试）
    assistant = XiaoLingAssistant(llm_client=None)
    reply = await assistant.chat(question="稳健模式最大杠杆是多少？", trading_mode="steady")
    assert "Lynx Shield" in reply.answer
    assert "Lynx Shield" in reply.disclaimer

    # DeepSeekClient HTTP Mock Transport 真实调用链测试
    import httpx
    from alphalynx_engine.ai.client import DeepSeekClient

    def _ds_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "DeepSeek 测试回复"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ds_handler)) as hc:
        ds = DeepSeekClient(api_key="ds-test-key", http_client=hc)
        ds_assistant = XiaoLingAssistant(llm_client=ds)
        ds_reply = await ds_assistant.chat(question="分析 BTC")
        assert ds_reply.answer == "DeepSeek 测试回复"
        assert ds_reply.model == "deepseek-chat"
