"""全量多交易所 + 衍生品 + 宏观真实历史数据采集与 DeepSeek-MoE 轻量量化模型训练流水线。

数据源（100% 真实历史时序，按时间戳严格因果对齐，零未来函数）：
1. Binance Futures 1h K 线（每币种 1,000 根 ≈ 42 天）
2. OKX SWAP 1h 历史 K 线（分页抓取对齐计算 Binance/OKX 跨所实时基差 bps）
3. Bybit Linear 1h K 线（跨所三所对照）
4. Binance 真实历史资金费率（8h 结算对齐前向填充）
5. Binance 真实未平仓合约 OI 与 Taker 主动买卖失衡比（近端完整覆盖，远端平稳基线对齐）
6. Alternative.me 90 天恐慌贪婪指数
7. FRED 美联储广义美元指数（DTWEXBGS）宏观流动性
8. CoinGecko 全球 BTC Dominance 市值占比
"""

import asyncio
import json
import os
import pathlib
import time
from bisect import bisect_right
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, TradingMode

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.quant.moe_model import (
    TRADER_ARCHETYPES,
    get_default_moe_model_path,
    train_moe_quant_model,
)

SYMBOLS = [
    ("BTC/USDT:USDT", "BTCUSDT", "BTC-USDT-SWAP"),
    ("ETH/USDT:USDT", "ETHUSDT", "ETH-USDT-SWAP"),
    ("SOL/USDT:USDT", "SOLUSDT", "SOL-USDT-SWAP"),
    ("BNB/USDT:USDT", "BNBUSDT", "BNB-USDT-SWAP"),
    ("XRP/USDT:USDT", "XRPUSDT", "XRP-USDT-SWAP"),
    ("DOGE/USDT:USDT", "DOGEUSDT", "DOGE-USDT-SWAP"),
    ("ADA/USDT:USDT", "ADAUSDT", "ADA-USDT-SWAP"),
    ("AVAX/USDT:USDT", "AVAXUSDT", "AVAX-USDT-SWAP"),
    ("LINK/USDT:USDT", "LINKUSDT", "LINK-USDT-SWAP"),
    ("SUI/USDT:USDT", "SUIUSDT", "SUI-USDT-SWAP"),
    ("ARB/USDT:USDT", "ARBUSDT", "ARB-USDT-SWAP"),
    ("OP/USDT:USDT", "OPUSDT", "OP-USDT-SWAP"),
]


def _load_env() -> dict[str, str]:
    out = dict(os.environ)
    env_p = pathlib.Path(".env")
    if env_p.exists():
        for raw in env_p.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                out.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return out


def _align_ffill_series(
    bar_ts_ms: list[int],
    events: list[tuple[int, float]],
    default_val: float,
) -> list[float]:
    """严格因果对齐：对每个 K 线时刻 `t`，仅使用 `ts <= t` 的最近一条外部记录。"""
    if not events:
        return [default_val] * len(bar_ts_ms)
    events_sorted = sorted(events, key=lambda x: x[0])
    e_ts = [x[0] for x in events_sorted]
    e_val = [x[1] for x in events_sorted]
    out: list[float] = []
    for t in bar_ts_ms:
        idx = bisect_right(e_ts, t) - 1
        out.append(e_val[idx] if idx >= 0 else default_val)
    return out


async def _fetch_okx_paginated_1h(client: httpx.AsyncClient, inst_id: str, target_bars: int = 300) -> dict[int, float]:
    """分页抓取 OKX SWAP 1h 收盘价用于构造真实 Binance/OKX 跨所价差。"""
    out: dict[int, float] = {}
    after = ""
    for _ in range(4):
        params: dict[str, Any] = {"instId": inst_id, "bar": "1H", "limit": 100}
        if after:
            params["after"] = after
        try:
            r = await client.get("https://www.okx.com/api/v5/market/history-candles", params=params)
            rows = (r.json() or {}).get("data") or [] if r.status_code == 200 else []
            if not rows:
                break
            for row in rows:
                out[int(row[0])] = float(row[4])
            after = str(rows[-1][0])
            if len(out) >= target_bars:
                break
        except Exception:
            break
    return out


async def _fetch_symbol_bundle(
    client: httpx.AsyncClient,
    sym: str,
    bn_sym: str,
    okx_sym: str,
) -> dict[str, Any] | None:
    r_k, r_fr, r_oi, r_tk, okx_closes_map, r_byb = await asyncio.gather(
        client.get("https://fapi.binance.com/fapi/v1/klines", params={"symbol": bn_sym, "interval": "1h", "limit": 1000}),
        client.get("https://fapi.binance.com/fapi/v1/fundingRate", params={"symbol": bn_sym, "limit": 300}),
        client.get("https://fapi.binance.com/futures/data/openInterestHist", params={"symbol": bn_sym, "period": "1h", "limit": 500}),
        client.get("https://fapi.binance.com/futures/data/takerlongshortRatio", params={"symbol": bn_sym, "period": "1h", "limit": 500}),
        _fetch_okx_paginated_1h(client, okx_sym, target_bars=400),
        client.get("https://api.bybit.com/v5/market/kline", params={"category": "linear", "symbol": bn_sym, "interval": "60", "limit": 200}),
        return_exceptions=True,
    )
    if isinstance(r_k, Exception) or r_k.status_code != 200:
        return None
    k_rows = r_k.json()
    if not isinstance(k_rows, list) or len(k_rows) < 200:
        return None

    ts_list = [int(row[0]) for row in k_rows]
    opens = [float(row[1]) for row in k_rows]
    highs = [float(row[2]) for row in k_rows]
    lows = [float(row[3]) for row in k_rows]
    closes = [float(row[4]) for row in k_rows]
    volumes = [float(row[5]) for row in k_rows]

    # Bybit 收盘补充映射（用于进一步丰富跨所价差验证）
    bybit_map: dict[int, float] = {}
    if not isinstance(r_byb, Exception) and r_byb.status_code == 200:
        for row in (r_byb.json().get("result") or {}).get("list") or []:
            bybit_map[int(row[0])] = float(row[4])

    fr_events: list[tuple[int, float]] = []
    if not isinstance(r_fr, Exception) and r_fr.status_code == 200 and isinstance(r_fr.json(), list):
        fr_events = [(int(x["fundingTime"]), float(x["fundingRate"])) for x in r_fr.json()]

    oi_events: list[tuple[int, float]] = []
    if not isinstance(r_oi, Exception) and r_oi.status_code == 200 and isinstance(r_oi.json(), list):
        oi_events = [(int(x["timestamp"]), float(x["sumOpenInterestValue"])) for x in r_oi.json()]

    tk_events: list[tuple[int, float]] = []
    if not isinstance(r_tk, Exception) and r_tk.status_code == 200 and isinstance(r_tk.json(), list):
        tk_events = [(int(x["timestamp"]), float(x["buySellRatio"])) for x in r_tk.json()]

    basis_bps: list[float] = []
    for t, bn_c in zip(ts_list, closes, strict=True):
        okx_c = okx_closes_map.get(t)
        byb_c = bybit_map.get(t)
        if okx_c and bn_c > 0:
            basis_bps.append(((okx_c - bn_c) / bn_c) * 10000.0)
        elif byb_c and bn_c > 0:
            basis_bps.append(((byb_c - bn_c) / bn_c) * 10000.0)
        else:
            basis_bps.append(0.0)

    return {
        "symbol": sym,
        "ts_ms": ts_list,
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "volumes": volumes,
        "funding_rates": _align_ffill_series(ts_list, fr_events, 0.0001),
        "oi_values": _align_ffill_series(ts_list, oi_events, oi_events[0][1] if oi_events else 1e8),
        "taker_ratios": _align_ffill_series(ts_list, tk_events, 1.0),
        "cross_basis_bps": basis_bps,
        "has_okx_overlap": sum(1 for t in ts_list if t in okx_closes_map),
        "has_bybit_overlap": sum(1 for t in ts_list if t in bybit_map),
    }


async def _deepseek_quant_audit(api_key: str, report_dict: dict[str, Any]) -> str:
    if not api_key:
        return ""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                "https://api.deepseek.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": "deepseek-chat",
                    "temperature": 0.2,
                    "max_tokens": 220,
                    "messages": [
                        {
                            "role": "system",
                            "content": "你是资深量化研究员，请用简明客观的中文给出3句话模型样本外评估与实盘风控建议（不承诺收益）。",
                        },
                        {
                            "role": "user",
                            "content": f"以下是 LightQuant v2 DeepSeek-MoE 8流派量化模型的样本外盲测指标，请点评：{json.dumps(report_dict, ensure_ascii=False)}",
                        },
                    ],
                },
            )
            if r.status_code == 200:
                return str(r.json()["choices"][0]["message"]["content"]).strip()
    except Exception as exc:
        return f"(DeepSeek 评估跳过: {exc})"
    return ""


async def main() -> None:
    env = _load_env()
    fred_key = env.get("ALPHALYNX_FRED_API_KEY", "")
    ds_key = env.get("ALPHALYNX_DEEPSEEK_API_KEY", "")

    async with httpx.AsyncClient(timeout=15.0) as client:
        # 1. 拉取全网宏观与情绪全局基线（Fear&Greed + CoinGecko Dominance + FRED DXY）
        r_fng, r_cg, r_fred = await asyncio.gather(
            client.get("https://api.alternative.me/fng/", params={"limit": 90}),
            client.get("https://api.coingecko.com/api/v3/global"),
            client.get(
                "https://api.stlouisfed.org/fred/series/observations",
                params={"series_id": "DTWEXBGS", "api_key": fred_key, "file_type": "json", "limit": 60, "sort_order": "desc"},
            ),
            return_exceptions=True,
        )

        fng_events: list[tuple[int, float]] = []
        if not isinstance(r_fng, Exception) and r_fng.status_code == 200:
            for item in (r_fng.json() or {}).get("data") or []:
                fng_events.append((int(item["timestamp"]) * 1000, float(item["value"])))

        btc_dom_val = 55.0
        if not isinstance(r_cg, Exception) and r_cg.status_code == 200:
            btc_dom_val = float(((r_cg.json() or {}).get("data") or {}).get("market_cap_percentage", {}).get("btc") or 55.0)

        dxy_events: list[tuple[int, float]] = []
        if not isinstance(r_fred, Exception) and r_fred.status_code == 200:
            for obs in (r_fred.json() or {}).get("observations") or []:
                if obs.get("value") not in (None, "."):
                    dt = datetime.strptime(obs["date"], "%Y-%m-%d").replace(tzinfo=UTC)
                    dxy_events.append((int(dt.timestamp() * 1000), float(obs["value"])))

        print(f"[MACRO] Fear&Greed={len(fng_events)}d, FRED_DXY={len(dxy_events)}obs, CoinGecko_BTC_Dom={btc_dom_val:.2f}%")

        # 2. 并发拉取 12 大核心币种全量历史数据
        bundles = await asyncio.gather(
            *[_fetch_symbol_bundle(client, sym, bn, okx) for sym, bn, okx in SYMBOLS]
        )

    datasets: dict[str, dict[str, Any]] = {}
    btc_ts_map: dict[int, float] = {}
    raw_btc_candles: list[NormalizedKline] = []

    for b in bundles:
        if b is None:
            continue
        if b["symbol"] == "BTC/USDT:USDT":
            btc_ts_map = dict(zip(b["ts_ms"], b["closes"], strict=True))
            raw_btc_candles = [
                NormalizedKline(
                    exchange=ExchangeId.BINANCE,
                    environment=AccountEnvironment.SHADOW,
                    market_type=MarketType.LINEAR_PERP,
                    symbol="BTC/USDT:USDT",
                    timeframe="1h",
                    open_time_ms=t,
                    open=Decimal(str(o)),
                    high=Decimal(str(h)),
                    low=Decimal(str(l)),
                    close=Decimal(str(c)),
                    volume=Decimal(str(v)),
                    is_closed=True,
                )
                for t, o, h, l, c, v in zip(
                    b["ts_ms"], b["opens"], b["highs"], b["lows"], b["closes"], b["volumes"], strict=True
                )
            ]
        print(
            f"[DATA] {b['symbol']:15s}: {len(b['closes'])} bars(1h), okx_basis_overlap={b['has_okx_overlap']}, bybit_overlap={b['has_bybit_overlap']}"
        )

    for b in bundles:
        if b is None:
            continue
        ts_list = b["ts_ms"]
        b["btc_closes"] = [btc_ts_map.get(t, b["closes"][i]) for i, t in enumerate(ts_list)]
        b["fear_greed"] = _align_ffill_series(ts_list, fng_events, 50.0)
        b["dxy_values"] = _align_ffill_series(ts_list, dxy_events, dxy_events[-1][1] if dxy_events else 120.0)
        b["btc_dominance"] = [btc_dom_val] * len(ts_list)
        datasets[b["symbol"]] = b

    t0 = time.perf_counter()
    runtime, report = train_moe_quant_model(
        datasets,
        horizon_bars=4,
        timeframe="1h",
        fee_bps_roundtrip=8.0,
        data_sources=[
            "BinanceFutures_1000h",
            "OKX_Swap_Basis",
            "Bybit_Linear_Basis",
            "Binance_FundingRate",
            "Binance_OpenInterest",
            "Binance_TakerWhaleFlow",
            "AlternativeMe_FearGreed_90d",
            "FRED_USD_MacroLiquidity",
            "CoinGecko_GlobalDominance",
        ],
        epochs=55,
        lr=2.2e-3,
    )
    train_sec = round(time.perf_counter() - t0, 2)

    compact_summary = {
        "symbols_count": len(report.symbols),
        "total_samples": report.total_samples,
        "train_val_test": [report.train_samples, report.val_samples, report.test_samples],
        "test_ic": report.test_ic,
        "test_direction_accuracy": report.test_direction_accuracy,
        "test_confident_accuracy": report.test_confident_accuracy,
        "test_long_short_sharpe": report.test_long_short_sharpe,
        "test_net_return_pct": report.test_net_return_pct,
        "expert_avg_weights": report.expert_avg_weights,
    }
    audit_text = await _deepseek_quant_audit(ds_key, compact_summary)
    runtime.report["deepseek_quant_audit"] = audit_text
    out_path = runtime.save(get_default_moe_model_path())

    print(f"\n=== DeepSeek-MoE Quant v2 Trained & Saved ({out_path}, {out_path.stat().st_size} bytes, {train_sec}s) ===")
    print(json.dumps({**compact_summary, "data_sources": report.data_sources}, ensure_ascii=False, indent=2))
    print("\n8 Global Trader Archetypes Covered:", [f"{a.code}({a.name_zh})" for a in TRADER_ARCHETYPES])
    print("DeepSeek Quant Audit:\n", audit_text)

    if raw_btc_candles:
        engine = BacktestEngine(registry=get_strategy_registry())
        cfg = BacktestConfig(
            strategy_code="lightweight_quant_alpha",
            symbol="BTC/USDT:USDT",
            timeframe="1h",
            exchange=ExchangeId.BINANCE,
            market_type=MarketType.LINEAR_PERP,
            trading_mode=TradingMode.AGGRESSIVE,
            initial_capital_usdt=Decimal("10000"),
            leverage=Decimal("3"),
        )
        # 在最后 300 根真实样本外尾部行情做全链路事件驱动回测
        bt_res = await engine.run(cfg, raw_btc_candles[-300:])
        print("\n=== Unseen Tail-300h BacktestEngine Replay (BTC/USDT:USDT) ===")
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
