"""单元测试：AI 量化研究员、多模型交叉验证、引用级 RAG、无 AI 对照组与防篡改 HMAC 业绩。"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from alphalynx_engine.ai import (
    AiQuantResearcher,
    AiRagKnowledgeBase,
    MultiModelCrossValidator,
    NoAiShadowControlEvaluator,
    ResearchCandidateHypothesis,
    ShadowControlTrackMetrics,
    assert_no_arbitrary_code,
    compute_multiple_testing_penalty,
)
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.hub import VerifiableTrackRecordService
from alphalynx_shared.db.models import Bot, EquitySnapshot
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, TradingMode
from alphalynx_shared.exceptions import ValidationError


def _make_bars(symbol: str = "BTC/USDT:USDT", count: int = 48) -> list[NormalizedKline]:
    base_ms = int((datetime.now(UTC) - timedelta(hours=count)).timestamp() * 1000)
    price = Decimal("60000")
    bars: list[NormalizedKline] = []
    for idx in range(count):
        step = Decimal("220") if idx % 4 in (0, 1, 2) else Decimal("-140")
        op = price
        cl = op + step
        hi = max(op, cl) + Decimal("80")
        lo = min(op, cl) - Decimal("70")
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol=symbol,
                timeframe="1h",
                open_time_ms=base_ms + idx * 3600_000,
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=Decimal("100"),
                is_closed=True,
            )
        )
        price = cl
    return bars


class _StubLLM:
    def __init__(self, response: str) -> None:
        self._resp = response

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        _ = (system_prompt, user_prompt, temperature)
        return self._resp


def test_quant_researcher_rejects_arbitrary_python_code_and_unregistered_strategy() -> None:
    researcher = AiQuantResearcher()
    with pytest.raises(ValidationError):
        assert_no_arbitrary_code("def run():\n    import os\n    return 1")

    with pytest.raises(ValidationError):
        assert_no_arbitrary_code({"nested": {"formula": "exec('import subprocess')"}})

    bad_code_hypothesis = ResearchCandidateHypothesis(
        hypothesis_id="h-bad-code",
        title="eval('1+1') exploit",
        strategy_code="trend_following",
        symbol="BTC/USDT:USDT",
        timeframe="1h",
    )
    with pytest.raises(ValidationError):
        researcher.validate_hypothesis(bad_code_hypothesis)

    unregistered = ResearchCandidateHypothesis(
        hypothesis_id="h-unknown",
        title="未注册策略",
        strategy_code="custom_unregistered_algo",
        symbol="BTC/USDT:USDT",
        timeframe="1h",
    )
    with pytest.raises(ValidationError):
        researcher.validate_hypothesis(unregistered)


@pytest.mark.asyncio
async def test_quant_researcher_backtest_multiple_testing_and_human_review_queue() -> None:
    researcher = AiQuantResearcher(
        min_adjusted_sharpe=Decimal("-10"),
        max_drawdown_limit_pct=Decimal("80"),
        max_ruin_prob_pct=Decimal("80"),
    )
    bars = _make_bars(count=48)
    hyps = [
        ResearchCandidateHypothesis(
            hypothesis_id="h-trend-1",
            title="趋势跟踪+多周期共振",
            strategy_code="trend_following",
            symbol="BTC/USDT:USDT",
            timeframe="1h",
            strategy_params={"entry_mode": "ema_cross", "fast_period": 5, "slow_period": 12},
            radar_factor_tags=("momentum_rank", "volume_surge"),
        ),
        ResearchCandidateHypothesis(
            hypothesis_id="h-dca-2",
            title="智能定投平滑吸筹",
            strategy_code="smart_dca",
            symbol="BTC/USDT:USDT",
            timeframe="1h",
            strategy_params={},
            radar_factor_tags=("rsi_oversold",),
        ),
    ]
    report = await researcher.evaluate_hypotheses(
        tenant_id="tenant-e7",
        user_id="user-elite",
        hypotheses=hyps,
        bars=bars,
    )
    assert report.evaluated_count == 2
    assert report.multiple_testing_trials == 2
    assert report.multiple_testing_penalty == compute_multiple_testing_penalty(2)
    assert report.multiple_testing_penalty > Decimal("0")
    assert report.auto_live_allowed is False
    assert report.qualified_count >= 1

    queued = researcher.list_review_queue(user_id="user-elite")
    assert len(queued) == report.qualified_count
    first = queued[0]
    assert first.status == "pending_human_review"
    assert first.auto_live_allowed is False

    approved = researcher.review_proposal(
        first.proposal_id,
        reviewer_id="user-elite",
        decision="approve_paper",
        note="仅允许先入模拟盘观察",
    )
    assert approved.status == "approved_paper"
    assert approved.auto_live_allowed is False


@pytest.mark.asyncio
async def test_multi_model_cross_validation_consensus_and_divergence() -> None:
    consensus_validator = MultiModelCrossValidator(
        primary_client=_StubLLM(
            '{"stance":"bullish","confidence":80,"size_pct":15,"reasoning":"突破确认"}'
        ),
        secondary_client=_StubLLM(
            '{"stance":"bullish","confidence":72,"size_pct":12,"reasoning":"资金流入配合"}'
        ),
    )
    res_ok = await consensus_validator.validate_signal(
        symbol="BTC/USDT:USDT",
        market_summary={"trend": "up", "rsi": 61},
        enabled=True,
    )
    assert res_ok.consensus_status == "consensus"
    assert res_ok.recommended_action == "open_long"
    assert res_ok.recommended_size_scale == Decimal("1")

    diverged_validator = MultiModelCrossValidator(
        primary_client=_StubLLM(
            '{"stance":"bullish","confidence":75,"size_pct":15,"reasoning":"短线做多"}'
        ),
        secondary_client=_StubLLM(
            '{"stance":"bearish","confidence":70,"size_pct":10,"reasoning":"费率过热风险"}'
        ),
    )
    res_conflict = await diverged_validator.validate_signal(
        symbol="BTC/USDT:USDT",
        market_summary={"trend": "up", "rsi": 79},
        enabled=True,
    )
    assert res_conflict.consensus_status == "diverged"
    assert res_conflict.recommended_action == "hold"
    assert res_conflict.recommended_size_scale == Decimal("0")

    partial_validator = MultiModelCrossValidator(
        primary_client=_StubLLM(
            '{"stance":"bullish","confidence":78,"size_pct":10,"reasoning":"偏多"}'
        ),
        secondary_client=_StubLLM(
            '{"stance":"neutral","confidence":55,"size_pct":0,"reasoning":"等待回踩"}'
        ),
    )
    res_partial = await partial_validator.validate_signal(
        symbol="BTC/USDT:USDT",
        market_summary={"trend": "up"},
        enabled=True,
    )
    assert res_partial.consensus_status == "partial_agreement"
    assert res_partial.recommended_size_scale == Decimal("0.40")


@pytest.mark.asyncio
async def test_rag_knowledge_base_returns_grounded_citations() -> None:
    kb = AiRagKnowledgeBase.build_default_corpus(
        user_reviews=[
            ("r-1", "上周追高复盘", "在 BTC 资金费率高于 0.08% 时追涨现货杠杆导致滑点亏损")
        ]
    )
    resp = await kb.answer_with_citations("网格策略适合什么行情以及资金费率复盘")
    assert len(resp.citations) >= 1
    prefixes = ("strategy:", "exchange_doc:", "user_review:", "playbook:")
    assert any(c.source_id.startswith(prefixes) for c in resp.citations)
    assert "[" in resp.answer and "]" in resp.answer


def test_no_ai_shadow_control_auto_deweights_when_ai_lags_rules() -> None:
    lagging = NoAiShadowControlEvaluator.evaluate(
        bot_id="bot-shadow-1",
        initial_capital_usdt=Decimal("1000"),
        ai_track=ShadowControlTrackMetrics(
            gross_return_pct=Decimal("4.00"),
            trading_fees_usdt=Decimal("10"),
            ai_token_cost_usdt=Decimal("25"),  # 净收益 0.50%
            sharpe_ratio=Decimal("0.85"),
            max_drawdown_pct=Decimal("8"),
            trades_count=12,
        ),
        rule_only_track=ShadowControlTrackMetrics(
            gross_return_pct=Decimal("5.00"),
            trading_fees_usdt=Decimal("10"),
            ai_token_cost_usdt=Decimal("0"),  # 净收益 4.00%
            sharpe_ratio=Decimal("1.40"),
            max_drawdown_pct=Decimal("6"),
            trades_count=12,
        ),
    )
    assert lagging.ai_outperforms is False
    assert lagging.auto_deweighted is True
    assert lagging.net_alpha_pct < Decimal("0")
    assert lagging.recommended_ai_weight == Decimal("0")
    assert lagging.alert_message_zh is not None


def test_verifiable_track_record_hmac_privacy_masking_and_tamper_detection() -> None:
    svc = VerifiableTrackRecordService()
    now = datetime.now(UTC)
    bot_live = Bot(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        credential_id=uuid.uuid4(),
        profile_id=uuid.uuid4(),
        exchange=ExchangeId.OKX.value,
        symbol="BTC/USDT",
        strategy_code="spot_grid",
        name="实盘网格测试",
        trading_mode=TradingMode.STEADY.value,
        environment=AccountEnvironment.LIVE.value,
        market_type=MarketType.SPOT.value,
        strategy_params={},
        allocated_equity_usdt=Decimal("5000"),
        current_equity_usdt=Decimal("5750"),
        peak_equity_usdt=Decimal("5800"),
        created_at=now - timedelta(days=12),
    )
    snaps = [
        EquitySnapshot(
            tenant_id=bot_live.tenant_id,
            user_id=bot_live.user_id,
            scope="bot",
            bot_id=bot_live.id,
            equity_usdt=Decimal("5000"),
            snapshot_at=now - timedelta(days=12),
        ),
        EquitySnapshot(
            tenant_id=bot_live.tenant_id,
            user_id=bot_live.user_id,
            scope="bot",
            bot_id=bot_live.id,
            equity_usdt=Decimal("5400"),
            snapshot_at=now - timedelta(days=6),
        ),
        EquitySnapshot(
            tenant_id=bot_live.tenant_id,
            user_id=bot_live.user_id,
            scope="bot",
            bot_id=bot_live.id,
            equity_usdt=Decimal("5750"),
            snapshot_at=now - timedelta(hours=1),
        ),
    ]
    masked_rec = svc.issue_from_bot(
        bot=bot_live,
        snapshots=snaps,
        fills_count=38,
        hide_absolute_amounts=True,
        now=now,
    )
    assert masked_rec.is_simulated is False
    assert "LIVE" in masked_rec.env_badge
    assert masked_rec.amounts_masked is True
    assert masked_rec.initial_equity_usdt is None
    assert masked_rec.current_equity_usdt is None
    assert masked_rec.net_pnl_usdt is None
    assert masked_rec.roi_pct == Decimal("15.00")
    assert svc.verify_record(masked_rec).valid is True

    # 篡改任何业绩数字或环境标志都必须被 HMAC 检出
    tampered = replace(masked_rec, roi_pct=Decimal("99.99"))
    check_tampered = svc.verify_record(tampered)
    assert check_tampered.valid is False
    assert check_tampered.tampered is True

    # 模拟盘醒目标识
    bot_demo = Bot(
        id=uuid.uuid4(),
        tenant_id=bot_live.tenant_id,
        user_id=bot_live.user_id,
        credential_id=bot_live.credential_id,
        profile_id=bot_live.profile_id,
        exchange=ExchangeId.OKX.value,
        symbol="ETH/USDT",
        strategy_code="smart_dca",
        name="模拟定投",
        trading_mode=TradingMode.CONSERVATIVE.value,
        environment=AccountEnvironment.DEMO.value,
        market_type=MarketType.SPOT.value,
        strategy_params={},
        allocated_equity_usdt=Decimal("1000"),
        current_equity_usdt=Decimal("1050"),
        peak_equity_usdt=Decimal("1050"),
        created_at=now - timedelta(days=5),
    )
    demo_rec = svc.issue_from_bot(
        bot=bot_demo,
        snapshots=[],
        fills_count=5,
        hide_absolute_amounts=False,
        now=now,
    )
    assert demo_rec.is_simulated is True
    assert "DEMO" in demo_rec.env_badge
    assert demo_rec.net_pnl_usdt == Decimal("50.00")
    assert svc.verify_record(demo_rec).valid is True
