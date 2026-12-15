"""Lynx Radar 单机 5 交易所 × 5000+ 交易对增量因子与评分压测脚本。"""

import time
from decimal import Decimal

from alphalynx_engine.radar.factors import IncrementalFactorEngine
from alphalynx_engine.radar.models import L1TickerSnapshot
from alphalynx_engine.radar.scoring import RadarScoringEngine
from alphalynx_engine.radar.universe import SavedFilterMatcher
from alphalynx_shared.enums import ExchangeId, MarketType


def run_benchmark(
    *,
    num_per_exchange: int = 1100,
    max_allowed_seconds: float = 2.0,
) -> dict[str, float | int]:
    """构造 5 交易所合计 5,500 交易对，测量完整因子计算 + 评分 + 筛选器匹配延迟。"""
    exchanges = (
        ExchangeId.OKX,
        ExchangeId.BINANCE,
        ExchangeId.BYBIT,
        ExchangeId.BITGET,
        ExchangeId.GATE,
    )
    factor_engine = IncrementalFactorEngine()
    scoring_engine = RadarScoringEngine()
    matcher = SavedFilterMatcher()
    matcher.register_filter(
        filter_id="bench-filter",
        user_id="bench-user",
        tree={
            "op": "AND",
            "rules": [
                {"factor": "score", "cmp": ">=", "value": "55"},
                {"factor": "volume_surge_mult", "cmp": ">=", "value": "1.0"},
            ],
        },
    )

    # 构造 5 交易所 * 1100 交易对 = 5500 个活跃交易对快照（包含 BTC 基准与多种市场类型）
    warmup_batch: list[L1TickerSnapshot] = []
    live_batch: list[L1TickerSnapshot] = []
    for ex in exchanges:
        for i in range(num_per_exchange):
            sym = "BTC/USDT:USDT" if i == 0 else f"COIN{i}/USDT:USDT"
            base_px = Decimal("90000") if i == 0 else Decimal(str(10 + (i % 500)))
            mt = MarketType.SPOT if i % 3 == 0 else MarketType.LINEAR_PERP
            warmup_batch.append(
                L1TickerSnapshot(
                    exchange=ex,
                    market_type=mt,
                    symbol=sym,
                    last_price=base_px,
                    bid_price=base_px * Decimal("0.999"),
                    ask_price=base_px * Decimal("1.001"),
                    volume_24h_usdt=Decimal("5000000"),
                    price_change_pct_24h=Decimal("2.5"),
                    funding_rate=Decimal("0.0001"),
                    bar_volume=Decimal("200000"),
                )
            )
            live_batch.append(
                L1TickerSnapshot(
                    exchange=ex,
                    market_type=mt,
                    symbol=sym,
                    last_price=base_px * Decimal("1.03"),
                    bid_price=base_px * Decimal("1.0295"),
                    ask_price=base_px * Decimal("1.0305"),
                    volume_24h_usdt=Decimal("9000000"),
                    price_change_pct_24h=Decimal("5.2") if i % 7 else Decimal("12.0"),
                    funding_rate=Decimal("0.0006") if i % 11 == 0 else Decimal("0.0001"),
                    bar_volume=Decimal("450000"),
                )
            )

    # 预热滚动窗口
    factor_engine.compute_batch(warmup_batch)

    # 精确计时实时更新帧
    t0 = time.perf_counter()
    factors_map = factor_engine.compute_batch(live_batch)
    reports = [
        scoring_engine.score_one(t, factors_map[(t.exchange, t.market_type, t.symbol)])
        for t in live_batch
    ]
    hits = matcher.match_batch(reports)
    elapsed = time.perf_counter() - t0

    if elapsed >= max_allowed_seconds:
        raise RuntimeError(
            f"5500 交易对雷达因子与评分耗时 {elapsed:.3f}s，超出 {max_allowed_seconds:.2f}s SLA"
        )

    return {
        "exchanges": len(exchanges),
        "total_symbols": len(live_batch),
        "elapsed_seconds": round(elapsed, 4),
        "filter_hits": len(hits),
    }


if __name__ == "__main__":
    summary = run_benchmark()
    print(f"Benchmark OK: {summary}")
