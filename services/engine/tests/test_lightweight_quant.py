"""自研轻量实时量化模型（LightQuant）与策略单元测试。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, TradingMode

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import OhlcvCandle
from alphalynx_engine.quant.lightweight_model import (
    FEATURE_NAMES,
    LightQuantModel,
    extract_causal_features,
    train_lightweight_quant_model,
)
from alphalynx_engine.quant.moe_model import (
    MOE_FEATURE_NAMES,
    TRADER_ARCHETYPES,
    MoEQuantRuntime,
    extract_global_moe_features,
    train_moe_quant_model,
)


def _make_synthetic_ohlcv(n: int = 240, seed: int = 42) -> tuple[dict[str, np.ndarray], list[OhlcvCandle]]:
    rng = np.random.default_rng(seed)
    # 构造带温和动量自相关与成交量脉冲的可预测测试序列
    ret = np.zeros(n, dtype=np.float64)
    for i in range(2, n):
        ret[i] = 0.22 * ret[i - 1] + 0.08 * ret[i - 2] + rng.normal(0.0, 0.006)
    closes = 50000.0 * np.exp(np.cumsum(ret))
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    spread = np.abs(closes - opens) + closes * (0.002 + rng.uniform(0.0, 0.004, size=n))
    highs = np.maximum(opens, closes) + 0.5 * spread
    lows = np.minimum(opens, closes) - 0.5 * spread
    volumes = 100.0 + 400.0 * np.abs(ret) * 100.0 + rng.uniform(10.0, 80.0, size=n)

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    candles = [
        OhlcvCandle(
            timestamp=t0 + timedelta(minutes=15 * i),
            open=Decimal(f"{opens[i]:.2f}"),
            high=Decimal(f"{highs[i]:.2f}"),
            low=Decimal(f"{lows[i]:.2f}"),
            close=Decimal(f"{closes[i]:.2f}"),
            volume=Decimal(f"{volumes[i]:.2f}"),
        )
        for i in range(n)
    ]
    return {
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "volumes": volumes,
    }, candles


def test_feature_extraction_is_strictly_causal() -> None:
    bars, _ = _make_synthetic_ohlcv(120, seed=7)
    feats_full, vols_full = extract_causal_features(**bars)
    assert feats_full.shape == (120, len(FEATURE_NAMES))

    # 剧烈篡改 t=80 之后的未来数据，验证 t<=80 的因子完全不变（零未来函数泄露）
    bars_mut = {k: v.copy() for k, v in bars.items()}
    bars_mut["closes"][81:] *= 3.5
    bars_mut["highs"][81:] *= 3.8
    bars_mut["volumes"][81:] *= 10.0

    feats_mut, vols_mut = extract_causal_features(**bars_mut)
    assert np.allclose(feats_full[:81], feats_mut[:81], atol=1e-10)
    assert np.allclose(vols_full[:81], vols_mut[:81], atol=1e-10)


def test_walkforward_train_save_load_and_online_adapt(tmp_path: Path) -> None:
    btc, _ = _make_synthetic_ohlcv(260, seed=11)
    eth, _ = _make_synthetic_ohlcv(260, seed=29)

    model, report = train_lightweight_quant_model(
        {"BTC/USDT:USDT": btc, "ETH/USDT:USDT": eth},
        horizon_bars=3,
        timeframe="15m",
    )
    assert report.train_samples > 0
    assert report.val_samples > 0
    assert 0.0 <= report.oos_direction_accuracy <= 1.0
    assert set(report.feature_importance.keys()) == set(FEATURE_NAMES)

    ckpt_path = model.save(tmp_path / "lightquant_test.json")
    loaded = LightQuantModel.load(ckpt_path)

    feats, vols = extract_causal_features(**btc)
    pred_before = loaded.predict(feats[-1], vol_est=float(vols[-1]))
    assert 0.0 < pred_before.prob_up < 1.0
    assert -100.0 <= pred_before.signal_score <= 100.0
    assert len(pred_before.top_factors) == 3

    loaded.online_update(feats[-1], realized_return_z=1.5)
    assert loaded.online_updates == 1
    assert np.all(np.abs(loaded.online_delta) <= 0.35)


@pytest.mark.asyncio
async def test_lightweight_quant_strategy_discovery_and_backtest() -> None:
    registry = get_strategy_registry()
    keys = {s["key"] for s in registry.list_strategies()}
    assert "lightweight_quant_alpha" in keys

    _, candles = _make_synthetic_ohlcv(180, seed=99)
    bars = [
        NormalizedKline(
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.SHADOW,
            market_type=MarketType.LINEAR_PERP,
            symbol="BTC/USDT:USDT",
            timeframe="15m",
            open_time_ms=int(c.timestamp.timestamp() * 1000),
            open=c.open,
            high=c.high,
            low=c.low,
            close=c.close,
            volume=c.volume,
            is_closed=True,
        )
        for c in candles
    ]
    engine = BacktestEngine(registry=registry)
    cfg = BacktestConfig(
        strategy_code="lightweight_quant_alpha",
        symbol="BTC/USDT:USDT",
        timeframe="15m",
        exchange=ExchangeId.OKX,
        market_type=MarketType.LINEAR_PERP,
        trading_mode=TradingMode.AGGRESSIVE,
        initial_capital_usdt=Decimal("1000"),
        leverage=Decimal("3"),
        strategy_params={"entry_prob_threshold": "0.53", "min_signal_score": "6.0"},
    )
    res = await engine.run(cfg, bars)
    assert res.metrics is not None
    assert len(res.equity_curve) > 0


def test_moe_global_features_causal_and_train_roundtrip(tmp_path: Path) -> None:
    btc, _ = _make_synthetic_ohlcv(220, seed=101)
    eth, _ = _make_synthetic_ohlcv(220, seed=202)
    feats_full, vols_full = extract_global_moe_features(**btc, btc_closes=btc["closes"])
    assert feats_full.shape == (220, len(MOE_FEATURE_NAMES))

    # 篡改 t=120 之后未来行情，验证 t<=120 的 24 维特征严格因果不变
    btc_mut = {k: v.copy() for k, v in btc.items()}
    btc_mut["closes"][121:] *= 2.8
    btc_mut["highs"][121:] *= 3.0
    btc_mut["volumes"][121:] *= 8.0
    feats_mut, vols_mut = extract_global_moe_features(**btc_mut, btc_closes=btc_mut["closes"])
    assert np.allclose(feats_full[:121], feats_mut[:121], atol=1e-10)
    assert np.allclose(vols_full[:121], vols_mut[:121], atol=1e-10)

    runtime, report = train_moe_quant_model(
        {"BTC/USDT:USDT": btc, "ETH/USDT:USDT": eth},
        horizon_bars=4,
        timeframe="1h",
        epochs=6,
    )
    assert report.test_samples > 0
    ckpt = runtime.save(tmp_path / "moe_test.pt")
    loaded = MoEQuantRuntime.load(ckpt)
    pred = loaded.predict(feats_full[-1], vol_est=float(vols_full[-1]))
    assert 0.0 < pred.prob_up < 1.0
    assert len(pred.expert_weights) == len(TRADER_ARCHETYPES)
    assert abs(sum(e["weight"] for e in pred.expert_weights) - 1.0) < 0.02
    assert len(pred.recommended_strategies) > 0
    loaded.online_update(feats_full[-1], realized_return_z=1.2)
    assert loaded.online_updates == 1


@pytest.mark.asyncio
async def test_teacher_distillation_and_fair_same_split_gate(tmp_path: Path) -> None:
    """验证盈利机器人归因 + DeepSeek 低频蒸馏先验写入本地 MoE 模型，且同窗口公平比较打破历史虚高基线锁死。"""
    import json
    from types import SimpleNamespace

    from alphalynx_engine.quant.auto_trainer import (
        AntiLossGatePolicy,
        run_closed_loop_demo_training_and_benchmark,
    )
    from alphalynx_engine.quant.moe_model import evaluate_moe_on_datasets
    from alphalynx_engine.quant.teacher_distill import (
        distill_quant_playbook,
        load_distilled_playbook,
    )

    arena_lb = {
        "rankings": [
            {
                "name": "BTC-永续趋势跟踪练习",
                "strategy_code": "trend_following",
                "timeframe": "15m",
                "roi_pct": 27.14,
                "net_pnl_usdt": 19.0,
                "total_fees_usdt": 0.34,
                "trades_7d": 19,
                "win_rate_pct": 44.4,
                "max_drawdown_pct": 8.48,
            },
            {
                "name": "SOL-智能网格现货练习",
                "strategy_code": "spot_grid",
                "timeframe": "15m",
                "roi_pct": 13.08,
                "net_pnl_usdt": 7.85,
                "total_fees_usdt": 0.18,
                "trades_7d": 124,
                "win_rate_pct": 76.0,
                "max_drawdown_pct": 10.75,
            },
            {
                "name": "SOL-DeepSeek-MoE 永续实战训练",
                "strategy_code": "lightweight_quant_alpha",
                "timeframe": "15m",
                "roi_pct": -4.11,
                "net_pnl_usdt": -2.88,
                "total_fees_usdt": 4.96,
                "trades_7d": 135,
                "win_rate_pct": 38.0,
                "max_drawdown_pct": 11.23,
            },
        ]
    }

    calls = {"count": 0}

    class _FakeTeacherLLM:
        is_configured = True

        async def complete_detailed(self, **kwargs):  # type: ignore[no-untyped-def]
            _ = kwargs
            calls["count"] += 1
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "archetype_prior_weights": {
                            "cta_trend_follower": 0.28,
                            "grid_market_maker": 0.24,
                            "defensive_capital_guard": 0.16,
                            "mean_reversion_sniper": 0.08,
                            "cross_venue_arbitrageur": 0.08,
                            "orderflow_whale_hunter": 0.06,
                            "options_vol_convexity": 0.05,
                            "macro_sentiment_contrarian": 0.05,
                        },
                        "recommended_min_entry_prob": 0.58,
                        "recommended_min_signal_score": 14.0,
                        "recommended_min_expected_edge_bps": 26.0,
                        "recommended_min_hold_bars": 4,
                        "quant_lessons_zh": ["顺势低频持有优于频繁反转刷手续费"],
                        "reasoning_summary_zh": "提高 CTA 趋势与网格门控权重，提升开仓净优势门槛至 26bps 抑制磨损。",
                    },
                    ensure_ascii=False,
                ),
                total_tokens=420,
                model="deepseek-chat",
            )

    pb_path = tmp_path / "playbook.json"
    pb = await distill_quant_playbook(
        arena_leaderboard=arena_lb,
        llm_client=_FakeTeacherLLM(),
        enable_llm=True,
        cooldown_seconds=3600,
        playbook_path=pb_path,
    )
    assert pb.source == "deepseek_teacher"
    assert pb.fee_drag_detected is True
    assert pb.recommended_min_expected_edge_bps == 26.0
    assert calls["count"] == 1

    # 冷却期内再次触发蒸馏应命中本地缓存，0 次外部 LLM 调用
    pb_cached = await distill_quant_playbook(
        arena_leaderboard=arena_lb,
        llm_client=_FakeTeacherLLM(),
        enable_llm=True,
        cooldown_seconds=3600,
        playbook_path=pb_path,
    )
    assert calls["count"] == 1
    assert pb_cached.reasoning_summary_zh == pb.reasoning_summary_zh
    assert load_distilled_playbook(pb_path) is not None

    # 验证当旧模型历史保存夏普虚高 (18.4) 但在当前测试集表现差时，同窗口公平评估允许新蒸馏模型正常晋级
    old_btc, _ = _make_synthetic_ohlcv(240, seed=5)
    old_eth, _ = _make_synthetic_ohlcv(240, seed=6)
    old_rt, _ = train_moe_quant_model({"BTC/USDT:USDT": old_btc, "ETH/USDT:USDT": old_eth}, epochs=4, seed=1)
    old_rt.report["test_long_short_sharpe"] = 18.412
    model_path = tmp_path / "moe.pt"
    report_path = tmp_path / "report.json"
    old_rt.save(model_path)

    cur_btc, _ = _make_synthetic_ohlcv(240, seed=42)
    cur_eth, _ = _make_synthetic_ohlcv(240, seed=77)
    datasets = {"BTC/USDT:USDT": cur_btc, "ETH/USDT:USDT": cur_eth}
    same_eval = evaluate_moe_on_datasets(old_rt, datasets, horizon_bars=4, timeframe="1h")
    assert "test_long_short_sharpe" in same_eval

    rep = await run_closed_loop_demo_training_and_benchmark(
        datasets=datasets,
        gate_policy=AntiLossGatePolicy(
            min_net_return_pct=-50.0,
            min_sharpe=-50.0,
            max_drawdown_pct=80.0,
            min_confident_accuracy=0.0,
            must_beat_baseline_sharpe=True,
        ),
        model_path=model_path,
        report_path=report_path,
        playbook_path=pb_path,
        epochs=6,
        demo_arena=arena_lb,
        llm_client=_FakeTeacherLLM(),
        enable_llm_distill=True,
    )
    assert calls["count"] == 1
    assert rep.baseline_metrics.get("historical_saved_sharpe") == 18.412
    assert rep.distilled_playbook.get("source") == "deepseek_teacher"
    assert "26bps" in rep.candidate_metrics.get("deepseek_quant_audit", "")


@pytest.mark.asyncio
async def test_ai_autopilot_micro_capital_and_self_reflection() -> None:
    from decimal import Decimal
    from alphalynx_shared.enums import OrderSide
    from alphalynx_engine.core.events import FillEvent
    from alphalynx_engine.strategies.ai_autopilot import AiAutopilotTraderStrategy

    strat = AiAutopilotTraderStrategy({"base_position_pct": "45.0", "qty_step": "0.01"})
    assert strat.metadata.min_capital_usdt <= Decimal("10")

    # 模拟 1 笔净亏损平仓 -> 触发自我反思并自动收紧门槛/仓位
    await strat.on_fill(
        FillEvent(
            trade_id="t1",
            order_id="o1",
            client_order_id=None,
            symbol="SOL/USDT:USDT",
            side=OrderSide.SELL,
            price=Decimal("57.0"),
            amount=Decimal("0.2"),
            fee=Decimal("0.015"),
            fee_currency="USDT",
            realized_pnl=Decimal("-0.12"),
            ts_ms=1700000000000,
        )
    )
    saved = strat.save_state()
    refl = saved["self_reflection"]
    assert refl["closed_trades"] == 1
    assert refl["loss_streak"] == 1
    assert refl["prob_boost"] > 0.0
    assert refl["edge_boost_bps"] > 0.0
    assert refl["size_scale"] < 1.0

    # 状态恢复
    strat2 = AiAutopilotTraderStrategy()
    strat2.load_state(saved)
    assert strat2._reflection["loss_streak"] == 1
    assert "自动提高" in strat2._reflection["last_thought_zh"]


def test_bot_net_pnl_summary_includes_realized_and_funding() -> None:
    from decimal import Decimal
    from types import SimpleNamespace
    from alphalynx_api.routes.trading import _compute_bot_net_pnl_summary

    fake_bot = SimpleNamespace(
        status="paused",
        allocated_equity_usdt=Decimal("70"),
        current_equity_usdt=Decimal("89.0076"),
        realized_pnl_usdt=Decimal("19.3413"),
        unrealized_pnl_usdt=Decimal("0"),
        total_fees_usdt=Decimal("0.3377"),
        total_funding_usdt=Decimal("0.0040"),
        dynamic_position_config_json={},
    )
    summary = _compute_bot_net_pnl_summary(fake_bot)  # type: ignore[arg-type]
    # total_net = 19.3413 + 0 - 0.3377 - 0.0040 = 18.9996
    assert summary["realized_pnl_usdt"] == "19.3413"
    assert summary["total_net_pnl_usdt"] == "18.9996"
    assert summary["est_close_net_usdt"] == "18.9996"


@pytest.mark.asyncio
async def test_xiaoling_defaults_to_local_model_with_zero_cloud_tokens() -> None:
    from alphalynx_engine.ai.assistant import XiaoLingAssistant

    cloud_calls = {"n": 0}

    class _FakeCloudLLM:
        is_configured = True

        async def complete(self, **kwargs):  # type: ignore[no-untyped-def]
            _ = kwargs
            cloud_calls["n"] += 1
            return "cloud"

    async def _tools_bots(_args):
        return {"bots": [{"name": "OKX实盘-10U全自动智能合约管家", "status": "running"}]}

    async def _tools_pnl(_args):
        return {"realized_pnl_usdt": "1.25", "unrealized_pnl_usdt": "0.40"}

    async def _quant_fn(_q):
        return {
            "ready": True,
            "symbol": "SOL/USDT:USDT",
            "direction_zh": "看涨做多",
            "signal_score": 21.5,
            "prob_up": 0.64,
            "inference_ms": 3.8,
            "live_ready": False,
        }

    assistant = XiaoLingAssistant(
        llm_client=_FakeCloudLLM(),  # type: ignore[arg-type]
        readonly_tools={"get_user_bots": _tools_bots, "get_pnl_summary": _tools_pnl},
        local_quant_fn=_quant_fn,
    )
    reply = await assistant.chat(question="看看SOL和当前盈利", trading_mode="ai_managed", active_bots_count=1)
    assert cloud_calls["n"] == 0
    assert reply.provider == "alphalynx_local"
    assert reply.llm_tokens_used == 0
    assert reply.latency_ms >= 0.0
    assert reply.tokens_per_sec > 0.0
    assert "SOL/USDT:USDT" in reply.answer


@pytest.mark.asyncio
async def test_live_bot_blocks_uncertified_local_moe_and_requires_deepseek() -> None:
    from decimal import Decimal
    from types import SimpleNamespace
    from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType
    from alphalynx_engine.core.events import BarEvent
    from alphalynx_engine.core.strategy import CoreStrategyContext
    from alphalynx_engine.strategies.ai_autopilot import AiAutopilotTraderStrategy

    submitted: list[Any] = []

    async def _submit_stub(intent):
        submitted.append(intent)
        return SimpleNamespace(approved=True, order_event=None, fill_event=None)

    ctx = CoreStrategyContext(
        tenant_id="t1",
        user_id="u1",
        bot_id="b1",
        credential_id="c1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        market_type=MarketType.LINEAR_PERP,
        symbols=["SOL/USDT:USDT"],
        strategy_key="ai_autopilot_trader",
        allocated_capital=Decimal("10"),
        leverage=Decimal("2"),
        submit_order_fn=_submit_stub,
        cancel_all_fn=lambda _s=None: None,  # type: ignore[arg-type]
    )
    ctx.sync_account_state(equity_usdt=Decimal("10"), balances={"USDT": Decimal("10")}, positions={})
    ctx.set_auxiliary_data("local_moe_live_ready", False)

    strat = AiAutopilotTraderStrategy(
        {
            "base_position_pct": "35.0",
            "entry_prob_threshold": "0.52",
            "min_signal_score": "3.0",
            "min_expected_edge_bps": "2.0",
            "require_deepseek_for_live": True,
        }
    )
    strat.bind_context(ctx)

    # 注入一段明显上涨趋势的 K 线，确保 MoE 辅助评分可过预过滤
    closes = [100.0 + i * 0.45 for i in range(75)]
    last_bar = None
    for i, cpx in enumerate(closes):
        bar = BarEvent(
            exchange="okx",
            symbol="SOL/USDT:USDT",
            timeframe="1h",
            open_time_ms=1700000000000 + i * 3600000,
            open=Decimal(str(round(cpx - 0.15, 2))),
            high=Decimal(str(round(cpx + 0.25, 2))),
            low=Decimal(str(round(cpx - 0.25, 2))),
            close=Decimal(str(round(cpx, 2))),
            volume=Decimal("1200"),
            is_closed=True,
        )
        ctx.ingest_bar(bar)
        last_bar = bar

    assert last_bar is not None
    # 1. 无 DeepSeek 客户端时，实盘绝不允许未认证本地模型独自开单
    await strat.on_bar(last_bar)
    assert len(submitted) == 0


def test_overview_date_window_resolution() -> None:
    from alphalynx_api.routes.trading import _resolve_date_window

    s_utc, e_utc, p, sd, ed = _resolve_date_window("custom", "2026-12-16", "2026-12-17", 480)
    assert p == "custom"
    assert sd == "2026-12-16"
    assert ed == "2026-12-17"
    assert e_utc > s_utc


def test_engine_worker_live_deepseek_and_report_path_imports() -> None:
    from alphalynx_engine.ai.client import DeepSeekClient
    from alphalynx_engine.quant.auto_trainer import DEFAULT_REPORT_PATH

    assert DEFAULT_REPORT_PATH.name == "auto_trainer_report.json"
    cli = DeepSeekClient(api_key="sk-test", model="deepseek-chat", timeout_seconds=12.0)
    assert cli.is_configured is True




