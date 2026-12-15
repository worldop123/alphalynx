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
