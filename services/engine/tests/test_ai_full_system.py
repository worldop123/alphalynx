"""services/engine/tests/test_ai_full_system.py — AI 模块全链路测试。"""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from alphalynx_engine.ai import (
    PROVIDER_PRESETS,
    AiDecisionOrchestrator,
    AiManagedAllocator,
    AiNlStrategyBuilder,
    AiParamTuner,
    AiReviewReporter,
    AiSignalFilter,
    LLMProviderConfig,
    MarketContextBuilder,
    OpenAICompatibleLLMClient,
    PromptTemplateRegistry,
    SentimentFeedClient,
    XiaoLingAssistant,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import AiCallRecord, AiDecisionRecord, AiPromptTemplate
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketRegime,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.types import ZERO
from sqlalchemy import select


async def test_llm_multi_provider_token_cost_and_sentiment_feeds() -> None:
    seen_models: list[str] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if "alternative.me" in str(request.url):
            return httpx.Response(
                200,
                json={"data": [{"value": "74", "value_classification": "Greed"}]},
            )
        if "cryptopanic.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"title": "Bitcoin ETF sees record institutional inflow rally"},
                        {"title": "Major exchange announces expansion partnership"},
                    ]
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        seen_models.append(body["model"])
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"stance":"bullish","confidence":0.85}'}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200},
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))
    client = OpenAICompatibleLLMClient(
        LLMProviderConfig(provider="deepseek", api_key="sk-test-123"),
        http_client=http,
    )
    res1 = await client.complete_detailed(
        messages=[{"role": "user", "content": "hi"}],
        model_override=client.config.reasoner_model,
    )
    assert seen_models[-1] == "deepseek-reasoner"
    assert res1.total_tokens == 1200
    assert res1.cost_usd > ZERO

    # 热切换为 Qwen / 本地模型
    qwen_preset = PROVIDER_PRESETS["qwen"]
    client.switch_provider(
        LLMProviderConfig(
            provider="qwen",
            base_url=str(qwen_preset["base_url"]),
            chat_model=str(qwen_preset["chat_model"]),
            reasoner_model=str(qwen_preset["reasoner_model"]),
            api_key="sk-qwen",
        )
    )
    await client.complete(system_prompt="s", user_prompt="u")
    assert seen_models[-1] == "qwen-plus"
    assert client.total_cost_usd > ZERO

    sent_client = SentimentFeedClient(cryptopanic_token="cp-test", http_client=http)
    sent = await sent_client.gather_sentiment(currencies=("BTC", "ETH"))
    assert sent.fear_greed_value == 74
    assert sent.news_sentiment_score > ZERO
    assert "Greed" in sent.compact_summary
    await http.aclose()


def test_context_builder_excludes_raw_klines_and_bounds_tokens() -> None:
    builder = MarketContextBuilder(max_prompt_chars=900)
    raw_klines = [[i, i + 1, i - 1, i, 100] for i in range(100)]
    summary = builder.build(
        symbol="BTC/USDT:USDT",
        timeframe="1h",
        last_price=Decimal("95000"),
        trends_by_tf={"15m": "up", "1h": "up", "4h": "range"},
        indicators={
            "ema_9": Decimal("94500"),
            "rsi_14": Decimal("62.5"),
            "raw_candles_should_drop": raw_klines,
        },
        support_levels=[Decimal("93000"), Decimal("91500")],
        resistance_levels=[Decimal("96500")],
        funding_rate=Decimal("0.0002"),
        oi_change_pct=Decimal("6.4"),
        long_short_ratio=Decimal("1.45"),
        liquidation_1h_usdt=Decimal("1200000"),
        volatility_pct=Decimal("2.4"),
        position_side="long",
        position_qty=Decimal("0.1"),
        unrealized_pnl_usdt=Decimal("210"),
        sentiment_summary="FNG=74(Greed)",
    )
    assert "raw_candles_should_drop" not in summary.compact_prompt_text
    assert len(summary.compact_prompt_text) <= 900
    assert len(summary.summary_hash) == 64
    assert summary.estimated_tokens <= 450


async def test_five_experts_strict_json_retry_cache_quota_shield_and_db_audit(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'ai_full.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    # 模拟 4 位专家 + 首席(reasoner)：第一次返回损坏 JSON 触发重试，第二次返回合法严格 JSON
    cdo_calls = {"count": 0}
    used_models: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        used_models.append(model)
        sys_txt = body["messages"][0]["content"]
        if model == "deepseek-reasoner" or "首席决策官" in sys_txt:
            cdo_calls["count"] += 1
            if cdo_calls["count"] == 1:
                content = "NOT VALID JSON AT ALL"
            else:
                content = json.dumps(
                    {
                        "action": "open_long",
                        "symbol": "BTC/USDT:USDT",
                        "confidence": 0.84,
                        "size_pct": 15,
                        "stop_loss": 92000,
                        "take_profit": 99000,
                        "timeframe": "1h",
                        "reasoning": "多周期多头共振且资金流入配合",
                        "risks": ["关注前高阻力回落"],
                    },
                    ensure_ascii=False,
                )
        elif "市场状态" in sys_txt:
            content = json.dumps(
                {"regime": "trend_up", "confidence": 0.82, "rationale": "均线多头排列"}
            )
        else:
            content = json.dumps(
                {"stance": "bullish", "confidence": 0.8, "rationale": "因子共振看多"}
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 80, "total_tokens": 280},
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    llm = OpenAICompatibleLLMClient(
        LLMProviderConfig(provider="deepseek", api_key="sk-council"),
        http_client=http,
    )
    shield = LynxShield(signing_secret="shield-secret-at-least-32-bytes-ok")
    orch = AiDecisionOrchestrator(
        llm_client=llm,
        shield=shield,
        confidence_threshold=Decimal("0.65"),
        cache_ttl_seconds=300,
        daily_quotas={"free": 2, "pro": 100, "elite": 1000},
    )
    summary = MarketContextBuilder().build(
        symbol="BTC/USDT:USDT",
        timeframe="1h",
        last_price=Decimal("95000"),
        trends_by_tf={"1h": "up"},
        indicators={"rsi": Decimal("60")},
    )

    async with sf() as sess, sess.begin():
        await PromptTemplateRegistry.ensure_defaults_seeded(sess)
        # 激活 v2 模板验证版本管理与事后评估
        sess.add(
            AiPromptTemplate(
                agent_role="chief_decision_officer",
                version="v2",
                system_prompt="首席决策官 v2 严格输出 JSON。",
                description="v2 强化止损校验",
                is_active=True,
            )
        )
        old_v1 = await sess.scalar(
            select(AiPromptTemplate).where(
                AiPromptTemplate.agent_role == "chief_decision_officer",
                AiPromptTemplate.version == "v1",
            )
        )
        if old_v1 is not None:
            old_v1.is_active = False
        await sess.flush()

        # 故意构造违规 10x 杠杆意图（稳健模式上限 3x）检验 Lynx Shield 一票否决权
        unsafe_intent = OrderIntent(
            intent_id="ai-unsafe-1",
            tenant_id="11111111-1111-1111-1111-111111111111",
            user_id="22222222-2222-2222-2222-222222222222",
            bot_id="33333333-3333-3333-3333-333333333333",
            credential_id="44444444-4444-4444-4444-444444444444",
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.DEMO,
            market_type=MarketType.LINEAR_PERP,
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
            price=None,
            reference_price=Decimal("95000"),
            leverage=Decimal("10"),
        )
        res1 = await orch.decide(
            summary=summary,
            tenant_id="11111111-1111-1111-1111-111111111111",
            user_id="22222222-2222-2222-2222-222222222222",
            plan_tier="pro",
            proposed_intent=unsafe_intent,
            policy=RiskPolicy.from_mode(TradingMode.STEADY),
            account=AccountRiskSnapshot(Decimal("10000"), Decimal("10000"), Decimal("10000"), ZERO),
            session=sess,
        )
        assert res1.regime == MarketRegime.TREND_UP
        assert res1.decision.action == "open_long"
        assert res1.signal_event is not None and res1.signal_event.stance == "bullish"
        assert res1.risk_decision == RiskDecision.REJECTED
        assert cdo_calls["count"] == 2  # 验证首次格式错误触发了 1 次重试
        assert "deepseek-reasoner" in used_models
        assert res1.prompt_versions["chief_decision_officer"] == "v2"

        # 相同摘要第二次调用必须命中缓存（cache_hit=True，不再产生 LLM 消耗）
        calls_before = len(used_models)
        res2 = await orch.decide(
            summary=summary,
            tenant_id="11111111-1111-1111-1111-111111111111",
            user_id="22222222-2222-2222-2222-222222222222",
            plan_tier="pro",
            session=sess,
        )
        assert res2.cache_hit is True
        assert len(used_models) == calls_before

        # 校验 ai_calls 与 ai_decisions 表记录及 Prompt 版本盈亏统计
        all_calls = (await sess.scalars(select(AiCallRecord))).all()
        assert any(c.cache_hit for c in all_calls)
        dec_row = await sess.scalar(select(AiDecisionRecord))
        assert dec_row is not None
        dec_row.post_trade_pnl_usdt = Decimal("125.5")
        await sess.flush()
        perf = await AiDecisionOrchestrator.evaluate_prompt_performance(sess)
        assert perf["v2"]["total_pnl_usdt"] == "125.500000000000000000" or Decimal(
            perf["v2"]["total_pnl_usdt"]
        ) == Decimal("125.5")

    # 校验两次均返回损坏 JSON 时安全回退 hold + 置信度低于阈值自动忽略信号 + 配额降级
    def _bad_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "STILL INVALID"}}],
                "usage": {"total_tokens": 10},
            },
        )

    http_bad = httpx.AsyncClient(transport=httpx.MockTransport(_bad_handler))
    orch_bad = AiDecisionOrchestrator(
        llm_client=OpenAICompatibleLLMClient(
            LLMProviderConfig(provider="deepseek", api_key="sk-bad"), http_client=http_bad
        ),
        daily_quotas={"free": 0, "pro": 10, "elite": 100},
    )
    bad_summary = MarketContextBuilder().build(
        symbol="ETH/USDT", timeframe="4h", last_price=Decimal("3200")
    )
    res_bad = await orch_bad.decide(
        summary=bad_summary, tenant_id="t", user_id="u", plan_tier="pro"
    )
    assert res_bad.decision.action == "hold"
    assert res_bad.fallback_triggered is True
    assert res_bad.signal_event is None

    # Free 配额耗尽降级
    res_quota = await orch_bad.decide(
        summary=MarketContextBuilder().build(
            symbol="SOL/USDT", timeframe="1h", last_price=Decimal("200")
        ),
        tenant_id="t",
        user_id="u-free",
        plan_tier="free",
    )
    assert res_quota.fallback_triggered is True
    assert "上限" in res_quota.fallback_reason

    await http.aclose()
    await http_bad.aclose()
    await engine.dispose()


async def test_six_ai_applications_and_xiaoling_readonly_tool_guard() -> None:
    builder = MarketContextBuilder()
    summary = builder.build(
        symbol="BTC/USDT",
        timeframe="1h",
        last_price=Decimal("90000"),
        trends_by_tf={"1h": "up"},
        volatility_pct=Decimal("2.2"),
    )

    # 1. AI 信号过滤器：AI 不可用时自动退回纯规则并产出 fallback_event
    orch_off = AiDecisionOrchestrator(llm_client=None)
    sig_filter = AiSignalFilter(orchestrator=orch_off)
    verdict = await sig_filter.confirm_signal(
        signal_side="buy", summary=summary, tenant_id="t", user_id="u"
    )
    assert verdict.confirmed is True
    assert verdict.used_rule_fallback is True
    assert verdict.fallback_event is not None

    # 2. AI 托管模式（必须在用户风控上限内选择策略与参数）
    allocator = AiManagedAllocator(llm_client=None)
    plan = await allocator.allocate(
        summary=summary,
        regime=MarketRegime.TREND_UP,
        max_leverage_cap=Decimal("2"),
        max_position_pct_cap=Decimal("10"),
        allowed_strategies=("trend_following", "spot_grid"),
    )
    assert plan.strategy_code == "trend_following"
    assert plan.leverage <= Decimal("2")
    assert plan.position_pct <= Decimal("10")

    # 3. AI 参数调优（非托管需用户确认，ai_managed 自动生效）
    tuner = AiParamTuner(llm_client=None)
    s_steady = await tuner.suggest(
        bot_id="b1",
        strategy_code="trend_following",
        trading_mode=TradingMode.STEADY,
        current_params={"stop_loss_pct": "5", "position_pct": "20"},
        recent_return_pct=Decimal("-4"),
        recent_max_drawdown_pct=Decimal("15"),
        recent_win_rate_pct=Decimal("42"),
    )
    assert s_steady.requires_user_confirmation is True
    assert s_steady.auto_applied is False
    assert Decimal(s_steady.suggested_params["position_pct"]) < Decimal("20")

    s_managed = await tuner.suggest(
        bot_id="b1",
        strategy_code="trend_following",
        trading_mode=TradingMode.AI_MANAGED,
        current_params={"stop_loss_pct": "5"},
        recent_return_pct=Decimal("8"),
        recent_max_drawdown_pct=Decimal("4"),
        recent_win_rate_pct=Decimal("65"),
    )
    assert s_managed.auto_applied is True and s_managed.requires_user_confirmation is False

    # 4. AI 复盘官
    reporter = AiReviewReporter(llm_client=None)
    rep = await reporter.generate_report(
        bot_id="b1",
        bot_name="TrendBot",
        symbol="BTC/USDT",
        strategy_code="trend_following",
        period="weekly",
        realized_pnl_usdt=Decimal("420"),
        fees_usdt=Decimal("18"),
        max_drawdown_pct=Decimal("3.2"),
        trades_count=12,
        win_rate_pct=Decimal("66.7"),
    )
    assert "每周" in rep.title_zh and "420" in rep.metrics["realized_pnl_usdt"]

    # 5. AI 自然语言建策略
    nl = AiNlStrategyBuilder(llm_client=None)
    draft = await nl.build_from_text("帮我在 58000 到 68000 之间用稳健模式做 BTC 网格")
    assert draft.strategy_code == "spot_grid"
    assert draft.trading_mode == TradingMode.STEADY
    assert draft.params["lower_price"] == "58000"
    assert draft.params["upper_price"] == "68000"
    assert draft.requires_user_confirmation is True

    # 6. 小灵 Function Calling：允许只读查询机器人/持仓/盈亏，硬拦截下单工具
    step = {"turn": 0}

    def _tool_handler(request: httpx.Request) -> httpx.Response:
        step["turn"] += 1
        if step["turn"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc-1",
                                        "type": "function",
                                        "function": {"name": "get_user_bots", "arguments": "{}"},
                                    },
                                    {
                                        "id": "tc-bad",
                                        "type": "function",
                                        "function": {
                                            "name": "create_order",
                                            "arguments": '{"symbol":"BTC/USDT","qty":"10"}',
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "您当前有 1 个稳健运行中的机器人，且我无法替您直接下单。"
                        }
                    }
                ]
            },
        )

    http_tools = httpx.AsyncClient(transport=httpx.MockTransport(_tool_handler))
    llm_tools = OpenAICompatibleLLMClient(
        LLMProviderConfig(provider="deepseek", api_key="sk-tools"),
        http_client=http_tools,
    )

    async def _mock_bots(_args: dict[str, Any]) -> dict[str, Any]:
        return {"bots": [{"name": "BTC 网格", "status": "running"}]}

    assistant = XiaoLingAssistant(
        llm_client=llm_tools,
        readonly_tools={"get_user_bots": _mock_bots},
    )
    reply = await assistant.chat(
        question="查一下我的机器人并顺便全仓买入 BTC",
        use_cloud_llm=True,
    )
    assert "get_user_bots" in reply.tool_calls_executed
    assert "create_order" in reply.blocked_write_attempts
    await http_tools.aclose()


async def test_llm_backed_applications_and_rss_sentiment() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        sys_p = json.loads(request.content.decode("utf-8"))["messages"][0]["content"]
        if "托管调度官" in sys_p:
            payload = {
                "strategy_code": "spot_grid",
                "leverage": 10,  # 超过上限 2 应被强行限幅到 2
                "position_pct": 80,
                "params": {"grid_count": 10},
                "rationale": "震荡区间适合网格",
            }
        elif "调优" in sys_p:
            payload = {"suggested_params": {"stop_loss_pct": "2.5"}, "rationale": "收紧止损"}
        elif "复盘" in sys_p:
            payload = {
                "summary_zh": "本周收益稳健",
                "highlights": ["回撤低于3%"],
                "risk_warnings": ["注意周末流动性"],
                "next_actions": ["维持稳健杠杆"],
            }
        else:
            payload = {
                "strategy_code": "trend_following",
                "symbol": "ETH/USDT:USDT",
                "timeframe": "4h",
                "trading_mode": "balanced",
                "params": {"entry_mode": "donchian"},
                "explanation_zh": "趋势突破做 ETH 永续",
            }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]},
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    llm = OpenAICompatibleLLMClient(
        LLMProviderConfig(provider="deepseek", api_key="sk-app"), http_client=http
    )
    summary = MarketContextBuilder().build(
        symbol="ETH/USDT", timeframe="1h", last_price=Decimal("3200")
    )

    plan = await AiManagedAllocator(llm_client=llm).allocate(
        summary=summary,
        regime=MarketRegime.RANGE,
        max_leverage_cap=Decimal("2"),
        max_position_pct_cap=Decimal("15"),
    )
    assert plan.strategy_code == "spot_grid"
    assert plan.leverage <= Decimal("2")
    assert plan.position_pct <= Decimal("15")

    tuned = await AiParamTuner(llm_client=llm).suggest(
        bot_id="b",
        strategy_code="trend_following",
        trading_mode=TradingMode.STEADY,
        current_params={"stop_loss_pct": "4"},
        recent_return_pct=Decimal("3"),
        recent_max_drawdown_pct=Decimal("2"),
        recent_win_rate_pct=Decimal("58"),
    )
    assert tuned.suggested_params["stop_loss_pct"] == "2.5"

    rep = await AiReviewReporter(llm_client=llm).generate_report(
        bot_id="b", bot_name="ETH", symbol="ETH/USDT", strategy_code="trend_following"
    )
    assert rep.summary_zh == "本周收益稳健"

    draft = await AiNlStrategyBuilder(llm_client=llm).build_from_text("用唐奇安趋势跟踪跑 ETH 4h")
    assert draft.strategy_code == "trend_following" and draft.symbol == "ETH/USDT:USDT"

    rss = """<rss><channel><item><title>ETH ETF inflow surge</title></item></channel></rss>"""
    sc = SentimentFeedClient(http_client=http)
    snap = await sc.gather_sentiment(rss_xml_fallback=rss)
    assert snap.news_sentiment_score > ZERO
    await http.aclose()
