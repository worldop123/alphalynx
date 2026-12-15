"""从交易所实时抓取真实历史 K 线训练并评估 AlphaLynx 轻量实时量化模型（LightQuant v1）。"""

import asyncio
import json
import time
from decimal import Decimal

import httpx
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, TradingMode

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.market_data.live_feed import fetch_live_klines
from alphalynx_engine.quant.lightweight_model import (
    get_default_model_path,
    train_lightweight_quant_model,
)

TRAIN_SYMBOLS = [
    "BTC/USDT:USDT",
    "ETH/USDT:USDT",
    "SOL/USDT:USDT",
    "DOGE/USDT:USDT",
    "XRP/USDT:USDT",
    "AVAX/USDT:USDT",
]


async def main() -> None:
    ohlcv_by_symbol: dict[str, dict[str, list[float]]] = {}
    raw_candles_by_symbol = {}

    async with httpx.AsyncClient(timeout=15.0) as client:
        for sym in TRAIN_SYMBOLS:
            candles = await fetch_live_klines(
                exchange="okx",
                symbol=sym,
                timeframe="1h",
                limit=300,
                http_client=client,
            )
            if len(candles) < 80:
                print(f"[SKIP] {sym}: only {len(candles)} candles fetched")
                continue
            raw_candles_by_symbol[sym] = candles
            ohlcv_by_symbol[sym] = {
                "opens": [float(c.open) for c in candles],
                "highs": [float(c.high) for c in candles],
                "lows": [float(c.low) for c in candles],
                "closes": [float(c.close) for c in candles],
                "volumes": [float(c.volume) for c in candles],
            }
            print(f"[DATA] {sym}: fetched {len(candles)} real 1h bars (latest close={candles[-1].close})")

    t0 = time.perf_counter()
    model, report = train_lightweight_quant_model(
        ohlcv_by_symbol,
        horizon_bars=4,
        timeframe="1h",
        fee_bps_roundtrip=8.0,
    )
    train_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    out_path = model.save(get_default_model_path())

    print("\n=== Walk-Forward Training Summary ===")
    print(f"Saved model weights to: {out_path} ({out_path.stat().st_size} bytes), train_time={train_ms}ms")
    print(json.dumps({
        "symbols": report.symbols,
        "timeframe": report.timeframe,
        "total_samples": report.total_samples,
        "train_samples": report.train_samples,
        "val_samples": report.val_samples,
        "ridge_alpha": report.ridge_alpha,
        "oos_ic": report.oos_ic,
        "oos_direction_accuracy": report.oos_direction_accuracy,
        "oos_confident_accuracy": report.oos_confident_accuracy,
        "oos_long_short_sharpe": report.oos_long_short_sharpe,
        "oos_cumulative_return_pct": report.oos_cumulative_return_pct,
        "feature_importance": report.feature_importance,
    }, ensure_ascii=False, indent=2))

    # 使用真实历史 BTC/USDT:USDT K 线通过回测引擎验证轻量量化策略端到端执行
    btc_candles = raw_candles_by_symbol.get("BTC/USDT:USDT")
    if btc_candles:
        engine = BacktestEngine(registry=get_strategy_registry())
        cfg = BacktestConfig(
            strategy_code="lightweight_quant_alpha",
            symbol="BTC/USDT:USDT",
            timeframe="1h",
            exchange=ExchangeId.OKX,
            market_type=MarketType.LINEAR_PERP,
            trading_mode=TradingMode.AGGRESSIVE,
            initial_capital_usdt=Decimal("10000"),
            leverage=Decimal("3"),
        )
        bt_bars = [
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                timeframe="1h",
                open_time_ms=int(c.timestamp.timestamp() * 1000),
                open=c.open,
                high=c.high,
                low=c.low,
                close=c.close,
                volume=c.volume,
                is_closed=True,
            )
            for c in btc_candles
        ]
        bt_res = await engine.run(cfg, bt_bars)
        print("\n=== Real-Bar Backtest Verification (BTC/USDT:USDT 1h, last 300 bars) ===")
        print(json.dumps({
            "total_return_pct": str(bt_res.metrics.total_return_pct),
            "max_drawdown_pct": str(bt_res.metrics.max_drawdown_pct),
            "sharpe_ratio": str(bt_res.metrics.sharpe_ratio),
            "total_trades": bt_res.metrics.total_trades,
            "win_rate_pct": str(bt_res.metrics.win_rate_pct),
            "rejected_by_risk_count": bt_res.rejected_by_risk_count,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
