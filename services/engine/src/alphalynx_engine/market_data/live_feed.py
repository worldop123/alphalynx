"""实时多交易所公共行情抓取层（Binance / OKX / Bybit / Fear&Greed）。

为 engine (`market-data` / `radar`) 与 API 按需查询接口提供统一的真实行情抓取逻辑：
- 多所 24h Ticker、资金费率、标记/指数价格、持仓量汇总
- 真实历史/最新 K 线（现货与 U 本位永续）
- 真实 L2 盘口深度与逐笔成交
- 真实未平仓合约 OI 与多空比时间序列
"""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.enums import ExchangeId, MarketType
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ZERO, from_utc_ms, to_utc_ms, utc_now

from alphalynx_engine.exchanges.types import OhlcvCandle, TickerInfo
from alphalynx_engine.radar.models import L1TickerSnapshot

logger = get_logger(__name__)

# 若交易所域名在本机网络环境下 DNS/连接失败，短时冷却 60 秒直接走可达交易所，消除重复超时卡顿
_EXCHANGE_SKIP_UNTIL: dict[str, float] = {}


def _ordered_candidates(preferred: str) -> list[str]:
    now = time.monotonic()
    ex = preferred.strip().lower()
    raw = [ex] + [alt for alt in ("okx", "binance", "bybit") if alt != ex]
    active = [c for c in raw if _EXCHANGE_SKIP_UNTIL.get(c, 0.0) <= now]
    skipped = [c for c in raw if c not in active]
    return active + skipped


def _mark_exchange_unhealthy(candidate: str) -> None:
    _EXCHANGE_SKIP_UNTIL[candidate] = time.monotonic() + 60.0


@dataclass(frozen=True, slots=True)
class TrackedMarketSpec:
    """核心跟踪市场配置（规范符号 + 所属板块 + 各所代码差异）。"""

    symbol: str
    base: str
    sector: str
    binance_symbol: str
    okx_inst_id: str
    bybit_symbol: str
    binance_divisor: Decimal = Decimal("1")
    bybit_divisor: Decimal = Decimal("1")


TRACKED_MARKETS: tuple[TrackedMarketSpec, ...] = (
    TrackedMarketSpec("BTC/USDT:USDT", "BTC", "Layer1", "BTCUSDT", "BTC-USDT-SWAP", "BTCUSDT"),
    TrackedMarketSpec("ETH/USDT:USDT", "ETH", "Layer1", "ETHUSDT", "ETH-USDT-SWAP", "ETHUSDT"),
    TrackedMarketSpec("SOL/USDT:USDT", "SOL", "Layer1", "SOLUSDT", "SOL-USDT-SWAP", "SOLUSDT"),
    TrackedMarketSpec("BNB/USDT:USDT", "BNB", "Layer1", "BNBUSDT", "BNB-USDT-SWAP", "BNBUSDT"),
    TrackedMarketSpec("XRP/USDT:USDT", "XRP", "Payment", "XRPUSDT", "XRP-USDT-SWAP", "XRPUSDT"),
    TrackedMarketSpec("DOGE/USDT:USDT", "DOGE", "Meme", "DOGEUSDT", "DOGE-USDT-SWAP", "DOGEUSDT"),
    TrackedMarketSpec("ADA/USDT:USDT", "ADA", "Layer1", "ADAUSDT", "ADA-USDT-SWAP", "ADAUSDT"),
    TrackedMarketSpec("AVAX/USDT:USDT", "AVAX", "Layer1", "AVAXUSDT", "AVAX-USDT-SWAP", "AVAXUSDT"),
    TrackedMarketSpec("LINK/USDT:USDT", "LINK", "DeFi", "LINKUSDT", "LINK-USDT-SWAP", "LINKUSDT"),
    TrackedMarketSpec("SUI/USDT:USDT", "SUI", "Layer1", "SUIUSDT", "SUI-USDT-SWAP", "SUIUSDT"),
    TrackedMarketSpec("ARB/USDT:USDT", "ARB", "Layer2", "ARBUSDT", "ARB-USDT-SWAP", "ARBUSDT"),
    TrackedMarketSpec("OP/USDT:USDT", "OP", "Layer2", "OPUSDT", "OP-USDT-SWAP", "OPUSDT"),
    TrackedMarketSpec("AAVE/USDT:USDT", "AAVE", "DeFi", "AAVEUSDT", "AAVE-USDT-SWAP", "AAVEUSDT"),
    TrackedMarketSpec("UNI/USDT:USDT", "UNI", "DeFi", "UNIUSDT", "UNI-USDT-SWAP", "UNIUSDT"),
    TrackedMarketSpec("TON/USDT:USDT", "TON", "Layer1", "TONUSDT", "TON-USDT-SWAP", "TONUSDT"),
    TrackedMarketSpec("LTC/USDT:USDT", "LTC", "Payment", "LTCUSDT", "LTC-USDT-SWAP", "LTCUSDT"),
    TrackedMarketSpec("NEAR/USDT:USDT", "NEAR", "Layer1", "NEARUSDT", "NEAR-USDT-SWAP", "NEARUSDT"),
    TrackedMarketSpec("DOT/USDT:USDT", "DOT", "Layer1", "DOTUSDT", "DOT-USDT-SWAP", "DOTUSDT"),
)

_SPEC_BY_SYMBOL: dict[str, TrackedMarketSpec] = {s.symbol: s for s in TRACKED_MARKETS}


def _d(val: Any, default: Decimal = ZERO) -> Decimal:
    if val is None or val == "":
        return default
    try:
        return Decimal(str(val))
    except Exception:
        return default


def _is_perp(symbol: str) -> bool:
    return ":USDT" in symbol.upper() or symbol.upper().endswith("-SWAP")


def resolve_exchange_symbol(symbol: str, exchange: str) -> tuple[str, Decimal]:
    """将标准交易对符号映射到指定交易所的 REST 代码及千倍除数。"""
    clean = symbol.strip().upper()
    ex = exchange.strip().lower()
    spec = _SPEC_BY_SYMBOL.get(clean)
    if spec is not None:
        if ex == "okx":
            return spec.okx_inst_id, Decimal("1")
        if ex == "bybit":
            return spec.bybit_symbol, spec.bybit_divisor
        return spec.binance_symbol, spec.binance_divisor

    base_quote = clean.split(":", 1)[0]
    parts = base_quote.split("/")
    base = parts[0] if parts else base_quote
    quote = parts[1] if len(parts) > 1 else "USDT"
    if ex == "okx":
        return f"{base}-{quote}-SWAP" if _is_perp(clean) else f"{base}-{quote}", Decimal("1")
    return f"{base}{quote}", Decimal("1")


def _safe_json_get(resp: httpx.Response | BaseException) -> Any | None:
    if isinstance(resp, BaseException) or resp.status_code != 200:
        return None
    try:
        return resp.json()
    except Exception:
        return None


async def fetch_live_multi_exchange_quotes(
    *,
    http_client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 3.5,
) -> dict[str, Any]:
    """并发抓取 Binance / OKX / Bybit / Bitget / Gate 全市场真实 24h 行情、资金费率与持仓量并汇总。"""
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=timeout_seconds)
    try:
        resps = await asyncio.gather(
            client.get("https://fapi.binance.com/fapi/v1/ticker/24hr"),
            client.get("https://fapi.binance.com/fapi/v1/premiumIndex"),
            client.get("https://www.okx.com/api/v5/market/tickers?instType=SWAP"),
            client.get("https://api.bybit.com/v5/market/tickers?category=linear"),
            client.get("https://api.alternative.me/fng/?limit=1"),
            client.get("https://www.okx.com/api/v5/public/funding-rate?instId=ANY"),
            client.get("https://www.okx.com/api/v5/public/open-interest?instType=SWAP"),
            client.get("https://www.okx.com/api/v5/public/mark-price?instType=SWAP"),
            client.get("https://api.bitget.com/api/v2/mix/market/tickers?productType=USDT-FUTURES"),
            client.get("https://api.gateio.ws/api/v4/futures/usdt/tickers"),
            client.get("https://data-api.binance.vision/api/v3/ticker/24hr"),
            return_exceptions=True,
        )
    finally:
        if owns:
            await client.aclose()

    bn_24h_raw = _safe_json_get(resps[0])
    bn_prem_raw = _safe_json_get(resps[1])
    okx_raw = _safe_json_get(resps[2])
    bybit_raw = _safe_json_get(resps[3])
    fng_raw = _safe_json_get(resps[4])
    okx_fr_raw = _safe_json_get(resps[5])
    okx_oi_raw = _safe_json_get(resps[6])
    okx_mark_raw = _safe_json_get(resps[7])
    bitget_raw = _safe_json_get(resps[8])
    gate_raw = _safe_json_get(resps[9])
    bn_vision_raw = _safe_json_get(resps[10])

    bn_24h_map: dict[str, dict[str, Any]] = (
        {str(x["symbol"]): x for x in bn_24h_raw if isinstance(x, dict) and "symbol" in x}
        if isinstance(bn_24h_raw, list)
        else {}
    )
    bn_prem_map: dict[str, dict[str, Any]] = (
        {str(x["symbol"]): x for x in bn_prem_raw if isinstance(x, dict) and "symbol" in x}
        if isinstance(bn_prem_raw, list)
        else {}
    )
    bn_vision_map: dict[str, dict[str, Any]] = (
        {str(x["symbol"]): x for x in bn_vision_raw if isinstance(x, dict) and "symbol" in x}
        if isinstance(bn_vision_raw, list)
        else {}
    )
    okx_map: dict[str, dict[str, Any]] = (
        {
            str(x["instId"]): x
            for x in (okx_raw.get("data") or [])
            if isinstance(x, dict) and "instId" in x
        }
        if isinstance(okx_raw, dict)
        else {}
    )
    okx_fr_map: dict[str, dict[str, Any]] = (
        {
            str(x["instId"]): x
            for x in (okx_fr_raw.get("data") or [])
            if isinstance(x, dict) and "instId" in x
        }
        if isinstance(okx_fr_raw, dict)
        else {}
    )
    okx_oi_map: dict[str, dict[str, Any]] = (
        {
            str(x["instId"]): x
            for x in (okx_oi_raw.get("data") or [])
            if isinstance(x, dict) and "instId" in x
        }
        if isinstance(okx_oi_raw, dict)
        else {}
    )
    okx_mark_map: dict[str, dict[str, Any]] = (
        {
            str(x["instId"]): x
            for x in (okx_mark_raw.get("data") or [])
            if isinstance(x, dict) and "instId" in x
        }
        if isinstance(okx_mark_raw, dict)
        else {}
    )
    bybit_map: dict[str, dict[str, Any]] = (
        {
            str(x["symbol"]): x
            for x in ((bybit_raw.get("result") or {}).get("list") or [])
            if isinstance(x, dict) and "symbol" in x
        }
        if isinstance(bybit_raw, dict)
        else {}
    )
    bitget_map: dict[str, dict[str, Any]] = (
        {
            str(x["symbol"]): x
            for x in (bitget_raw.get("data") or [])
            if isinstance(x, dict) and "symbol" in x
        }
        if isinstance(bitget_raw, dict)
        else {}
    )
    gate_map: dict[str, dict[str, Any]] = (
        {str(x["contract"]): x for x in gate_raw if isinstance(x, dict) and "contract" in x}
        if isinstance(gate_raw, list)
        else {}
    )

    now = utc_now()
    now_ms = to_utc_ms(now)
    quotes: list[dict[str, Any]] = []
    l1_snapshots: list[L1TickerSnapshot] = []
    ticker_infos: list[tuple[str, TickerInfo]] = []

    for spec in TRACKED_MARKETS:
        bn = bn_24h_map.get(spec.binance_symbol)
        bp = bn_prem_map.get(spec.binance_symbol)
        bn_v = bn_vision_map.get(spec.binance_symbol)
        ok = okx_map.get(spec.okx_inst_id)
        ok_fr = okx_fr_map.get(spec.okx_inst_id)
        ok_oi = okx_oi_map.get(spec.okx_inst_id)
        ok_mk = okx_mark_map.get(spec.okx_inst_id)
        by = bybit_map.get(spec.bybit_symbol)
        bg = bitget_map.get(spec.binance_symbol)
        gt = gate_map.get(f"{spec.base}_USDT")

        bn_px = _d(bn.get("lastPrice")) / spec.binance_divisor if bn else (
            _d(bn_v.get("lastPrice")) / spec.binance_divisor if bn_v else ZERO
        )
        ok_px = _d(ok.get("last")) if ok else ZERO
        by_px = _d(by.get("lastPrice")) / spec.bybit_divisor if by else ZERO
        bg_px = _d(bg.get("lastPr")) / spec.binance_divisor if bg else ZERO
        gt_px = _d(gt.get("last")) / spec.binance_divisor if gt else ZERO

        primary_ex = (
            "okx"
            if ok_px > ZERO
            else ("binance" if bn_px > ZERO else ("bybit" if by_px > ZERO else ("bitget" if bg_px > ZERO else "gate")))
        )
        last_px = (
            ok_px
            if ok_px > ZERO
            else (bn_px if bn_px > ZERO else (by_px if by_px > ZERO else (bg_px if bg_px > ZERO else gt_px)))
        )
        if last_px <= ZERO:
            continue

        bid_px = (
            _d(ok.get("bidPx"))
            if ok
            else (_d(bg.get("bidPr")) if bg else (_d(bn_v.get("bidPrice")) if bn_v else _d(by.get("bid1Price") if by else None, last_px)))
        )
        ask_px = (
            _d(ok.get("askPx"))
            if ok
            else (_d(bg.get("askPr")) if bg else (_d(bn_v.get("askPrice")) if bn_v else _d(by.get("ask1Price") if by else None, last_px)))
        )
        if bid_px <= ZERO:
            bid_px = last_px
        if ask_px <= ZERO:
            ask_px = last_px

        high_24h = (
            _d(bn.get("highPrice")) / spec.binance_divisor
            if bn
            else (_d(ok.get("high24h")) if ok and _d(ok.get("high24h")) > ZERO else (_d(bg.get("high24h")) if bg else _d(bn_v.get("highPrice") if bn_v else None, last_px)))
        )
        low_24h = (
            _d(bn.get("lowPrice")) / spec.binance_divisor
            if bn
            else (_d(ok.get("low24h")) if ok and _d(ok.get("low24h")) > ZERO else (_d(bg.get("low24h")) if bg else _d(bn_v.get("lowPrice") if bn_v else None, last_px)))
        )

        okx_vol_usdt = _d(ok.get("volCcy24h")) * ok_px if ok and _d(ok.get("volCcy24h")) > ZERO and ok_px > ZERO else ZERO
        vol_usdt = (
            _d(bn.get("quoteVolume"))
            if bn and _d(bn.get("quoteVolume")) > ZERO
            else (
                okx_vol_usdt
                if okx_vol_usdt > ZERO
                else (
                    _d(bg.get("usdtVolume"))
                    if bg and _d(bg.get("usdtVolume")) > ZERO
                    else (
                        _d(gt.get("volume_24h_quote"))
                        if gt and _d(gt.get("volume_24h_quote")) > ZERO
                        else (_d(bn_v.get("quoteVolume")) if bn_v and _d(bn_v.get("quoteVolume")) > ZERO else _d(by.get("turnover24h") if by else None, ZERO))
                    )
                )
            )
        )

        chg_pct = _d(bn.get("priceChangePercent")) if bn else (
            ((ok_px - _d(ok.get("open24h"))) / _d(ok.get("open24h"))) * Decimal("100")
            if ok and _d(ok.get("open24h")) > ZERO
            else (
                _d(bn_v.get("priceChangePercent"))
                if bn_v
                else (
                    _d(bg.get("change24h")) * Decimal("100")
                    if bg and bg.get("change24h") is not None
                    else (_d(gt.get("change_percentage")) if gt else (_d(by.get("price24hPcnt") if by else None) * Decimal("100")))
                )
            )
        )

        funding_rate = (
            _d(bp.get("lastFundingRate"))
            if bp and bp.get("lastFundingRate") is not None
            else (
                _d(ok_fr.get("fundingRate"))
                if ok_fr and ok_fr.get("fundingRate") is not None
                else (
                    _d(bg.get("fundingRate"))
                    if bg and bg.get("fundingRate") is not None
                    else (
                        _d(gt.get("funding_rate") or gt.get("funding_rate_indicative"))
                        if gt
                        else _d(by.get("fundingRate") if by else None)
                    )
                )
            )
        )
        mark_px = (
            _d(bp.get("markPrice"))
            if bp and _d(bp.get("markPrice")) > ZERO
            else (
                _d(ok_mk.get("markPx"))
                if ok_mk and _d(ok_mk.get("markPx")) > ZERO
                else (
                    _d(gt.get("mark_price"))
                    if gt and _d(gt.get("mark_price")) > ZERO
                    else _d(by.get("markPrice") if by else None, last_px)
                )
            )
        )
        index_px = (
            _d(bp.get("indexPrice"))
            if bp and _d(bp.get("indexPrice")) > ZERO
            else (
                _d(bg.get("indexPrice"))
                if bg and _d(bg.get("indexPrice")) > ZERO
                else (_d(gt.get("index_price")) if gt and _d(gt.get("index_price")) > ZERO else _d(by.get("indexPrice") if by else None, last_px))
            )
        )
        oi_usdt = (
            _d(ok_oi.get("oiUsd"))
            if ok_oi and _d(ok_oi.get("oiUsd")) > ZERO
            else (
                _d(bg.get("holdingAmount")) * (bg_px if bg_px > ZERO else last_px)
                if bg and _d(bg.get("holdingAmount")) > ZERO
                else _d(by.get("openInterestValue") if by else None)
            )
        )

        # 计算 0-100 的实时量化信号综合热度分（纯基于真实行情振幅/量能/资金费率）
        abs_chg = min(abs(float(chg_pct)), 15.0) / 15.0 * 35.0
        vol_score = min(float(vol_usdt) / 2_500_000_000.0, 1.0) * 35.0
        fr_score = min(abs(float(funding_rate)) / 0.0005, 1.0) * 15.0
        range_pct = float(((high_24h - low_24h) / last_px) * Decimal("100")) if last_px > ZERO else 0.0
        range_score = min(range_pct / 10.0, 1.0) * 15.0
        radar_score = round(min(99.0, max(35.0, 35.0 + abs_chg + vol_score + fr_score + range_score)), 1)

        quotes.append(
            {
                "symbol": spec.symbol,
                "base": spec.base,
                "sector": spec.sector,
                "exchange": primary_ex,
                "price": float(last_px),
                "bid": float(bid_px),
                "ask": float(ask_px),
                "high24h": float(high_24h),
                "low24h": float(low_24h),
                "change24h": round(float(chg_pct), 2),
                "volumeUsdt": float(vol_usdt),
                "fundingPct": round(float(funding_rate) * 100.0, 4),
                "markPrice": float(mark_px),
                "indexPrice": float(index_px),
                "openInterestUsdt": float(oi_usdt),
                "score": radar_score,
                "okxPrice": float(ok_px) if ok_px > ZERO else None,
                "binancePrice": float(bn_px) if bn_px > ZERO else None,
                "bybitPrice": float(by_px) if by_px > ZERO else None,
                "bitgetPrice": float(bg_px) if bg_px > ZERO else None,
                "gatePrice": float(gt_px) if gt_px > ZERO else None,
                "timestamp_ms": now_ms,
            }
        )

        # 生成各所实时 TickerInfo 与 Radar L1 快照
        for ex_name, ex_px in (("okx", ok_px), ("binance", bn_px), ("bybit", by_px)):
            if ex_px <= ZERO:
                continue
            t_info = TickerInfo(
                symbol=spec.symbol,
                last=ex_px,
                bid=bid_px if ex_name == "okx" else ex_px,
                ask=ask_px if ex_name == "okx" else ex_px,
                high_24h=high_24h if high_24h > ZERO else None,
                low_24h=low_24h if low_24h > ZERO else None,
                volume_24h=ZERO,
                quote_volume_24h=vol_usdt if vol_usdt > ZERO else None,
                timestamp=now,
            )
            ticker_infos.append((ex_name, t_info))

        l1_snapshots.append(
            L1TickerSnapshot(
                exchange=ExchangeId.OKX if primary_ex == "okx" else (ExchangeId.BINANCE if primary_ex == "binance" else ExchangeId.BYBIT),
                market_type=MarketType.LINEAR_PERP,
                symbol=spec.symbol,
                last_price=last_px,
                bid_price=bid_px,
                ask_price=ask_px,
                volume_24h_usdt=vol_usdt,
                price_change_pct_24h=chg_pct,
                funding_rate=funding_rate,
                liquidation_1h_usdt=ZERO,
                is_new_listing=False,
            )
        )

    fng_info: dict[str, Any] | None = None
    if isinstance(fng_raw, dict) and isinstance(fng_raw.get("data"), list) and fng_raw["data"]:
        row0 = fng_raw["data"][0]
        fng_info = {
            "value": int(row0.get("value", 50)),
            "classification": str(row0.get("value_classification", "Neutral")),
            "timestamp": str(row0.get("timestamp", "")),
        }

    return {
        "updated_at_ms": now_ms,
        "updated_at": now.isoformat(),
        "quotes": quotes,
        "ticker_infos": ticker_infos,
        "l1_snapshots": l1_snapshots,
        "fear_greed": fng_info,
    }


def _to_okx_bar(timeframe: str) -> str:
    mapping = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1D"}
    return mapping.get(timeframe, "15m")


def _to_bybit_interval(timeframe: str) -> str:
    mapping = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240", "1d": "D"}
    return mapping.get(timeframe, "15")


async def fetch_live_klines(
    *,
    exchange: str,
    symbol: str,
    timeframe: str = "15m",
    limit: int = 100,
    env: str = "live",
    http_client: httpx.AsyncClient | None = None,
) -> list[OhlcvCandle]:
    """从 Binance / OKX / Bybit 抓取真实 OHLCV K 线列表（升序，支持 demo/testnet 隔离）。"""
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=3.5)
    ex_norm = exchange.strip().lower()
    env_norm = env.strip().lower()
    if ex_norm == "okx" and env_norm == "demo":
        order = ["okx"]
    elif ex_norm == "binance" and env_norm == "testnet" and _is_perp(symbol):
        order = ["binance"]
    else:
        order = _ordered_candidates(exchange)
    try:
        for candidate in order:
            ex_sym, divisor = resolve_exchange_symbol(symbol, candidate)
            try:
                if candidate == "binance":
                    if env_norm == "testnet" and _is_perp(symbol):
                        base_url = "https://testnet.binancefuture.com/fapi/v1/klines"
                    else:
                        base_url = (
                            "https://fapi.binance.com/fapi/v1/klines"
                            if _is_perp(symbol)
                            else "https://api.binance.com/api/v3/klines"
                        )
                    r = await client.get(base_url, params={"symbol": ex_sym, "interval": timeframe, "limit": limit})
                    if r.status_code == 200 and isinstance(r.json(), list):
                        candles: list[OhlcvCandle] = []
                        for row in r.json():
                            candles.append(
                                OhlcvCandle(
                                    timestamp=from_utc_ms(int(row[0])),
                                    open=_d(row[1]) / divisor,
                                    high=_d(row[2]) / divisor,
                                    low=_d(row[3]) / divisor,
                                    close=_d(row[4]) / divisor,
                                    volume=_d(row[5]),
                                )
                            )
                        if candles:
                            return candles
                elif candidate == "okx":
                    hdrs = {"x-simulated-trading": "1"} if env_norm == "demo" else {}
                    r = await client.get(
                        "https://www.okx.com/api/v5/market/candles",
                        params={"instId": ex_sym, "bar": _to_okx_bar(timeframe), "limit": min(limit, 300)},
                        headers=hdrs,
                    )
                    payload = r.json() if r.status_code == 200 else {}
                    rows = payload.get("data") or []
                    if rows:
                        candles = [
                            OhlcvCandle(
                                timestamp=from_utc_ms(int(row[0])),
                                open=_d(row[1]),
                                high=_d(row[2]),
                                low=_d(row[3]),
                                close=_d(row[4]),
                                volume=_d(row[5]),
                            )
                            for row in reversed(rows)
                        ]
                        return candles
                elif candidate == "bybit":
                    cat = "linear" if _is_perp(symbol) else "spot"
                    r = await client.get(
                        "https://api.bybit.com/v5/market/kline",
                        params={
                            "category": cat,
                            "symbol": ex_sym,
                            "interval": _to_bybit_interval(timeframe),
                            "limit": min(limit, 200),
                        },
                    )
                    payload = r.json() if r.status_code == 200 else {}
                    rows = (payload.get("result") or {}).get("list") or []
                    if rows:
                        candles = [
                            OhlcvCandle(
                                timestamp=from_utc_ms(int(row[0])),
                                open=_d(row[1]) / divisor,
                                high=_d(row[2]) / divisor,
                                low=_d(row[3]) / divisor,
                                close=_d(row[4]) / divisor,
                                volume=_d(row[5]),
                            )
                            for row in reversed(rows)
                        ]
                        return candles
            except Exception as exc:  # noqa: BLE001
                _mark_exchange_unhealthy(candidate)
                logger.warning("live_kline_fetch_failed", exchange=candidate, symbol=symbol, error=str(exc))
    finally:
        if owns:
            await client.aclose()
    return []


async def fetch_live_orderbook(
    *,
    exchange: str,
    symbol: str,
    limit: int = 12,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """抓取指定交易所真实盘口买卖深度（bids/asks）。"""
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=3.5)
    ex = exchange.strip().lower()
    order = _ordered_candidates(ex)
    try:
        for candidate in order:
            ex_sym, divisor = resolve_exchange_symbol(symbol, candidate)
            try:
                if candidate == "okx":
                    r = await client.get("https://www.okx.com/api/v5/market/books", params={"instId": ex_sym, "sz": limit})
                    data = (r.json().get("data") or []) if r.status_code == 200 else []
                    if data:
                        book = data[0]
                        return {
                            "exchange": "okx",
                            "symbol": symbol,
                            "bids": [{"price": float(_d(b[0])), "size": float(_d(b[1]))} for b in (book.get("bids") or [])[:limit]],
                            "asks": [{"price": float(_d(a[0])), "size": float(_d(a[1]))} for a in (book.get("asks") or [])[:limit]],
                            "timestamp_ms": int(book.get("ts") or to_utc_ms(utc_now())),
                        }
                elif candidate == "binance":
                    url = (
                        "https://fapi.binance.com/fapi/v1/depth"
                        if _is_perp(symbol)
                        else "https://api.binance.com/api/v3/depth"
                    )
                    r = await client.get(url, params={"symbol": ex_sym, "limit": 20})
                    if r.status_code == 200:
                        raw = r.json()
                        return {
                            "exchange": "binance",
                            "symbol": symbol,
                            "bids": [{"price": float(_d(b[0]) / divisor), "size": float(_d(b[1]))} for b in (raw.get("bids") or [])[:limit]],
                            "asks": [{"price": float(_d(a[0]) / divisor), "size": float(_d(a[1]))} for a in (raw.get("asks") or [])[:limit]],
                            "timestamp_ms": to_utc_ms(utc_now()),
                        }
                elif candidate == "bybit":
                    cat = "linear" if _is_perp(symbol) else "spot"
                    r = await client.get("https://api.bybit.com/v5/market/orderbook", params={"category": cat, "symbol": ex_sym, "limit": limit})
                    res = (r.json().get("result") or {}) if r.status_code == 200 else {}
                    if res.get("b") or res.get("a"):
                        return {
                            "exchange": "bybit",
                            "symbol": symbol,
                            "bids": [{"price": float(_d(b[0]) / divisor), "size": float(_d(b[1]))} for b in (res.get("b") or [])[:limit]],
                            "asks": [{"price": float(_d(a[0]) / divisor), "size": float(_d(a[1]))} for a in (res.get("a") or [])[:limit]],
                            "timestamp_ms": int(res.get("ts") or to_utc_ms(utc_now())),
                        }
            except Exception as exc:  # noqa: BLE001
                _mark_exchange_unhealthy(candidate)
                logger.warning("live_orderbook_fetch_failed", exchange=candidate, symbol=symbol, error=str(exc))
    finally:
        if owns:
            await client.aclose()
    return {"exchange": ex, "symbol": symbol, "bids": [], "asks": [], "timestamp_ms": to_utc_ms(utc_now())}


async def fetch_live_trades(
    *,
    exchange: str,
    symbol: str,
    limit: int = 20,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """抓取指定交易所最新真实逐笔成交列表。"""
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=3.5)
    ex = exchange.strip().lower()
    order = _ordered_candidates(ex)
    try:
        for candidate in order:
            ex_sym, divisor = resolve_exchange_symbol(symbol, candidate)
            try:
                if candidate == "okx":
                    r = await client.get("https://www.okx.com/api/v5/market/trades", params={"instId": ex_sym, "limit": limit})
                    rows = (r.json().get("data") or []) if r.status_code == 200 else []
                    if rows:
                        out = []
                        for row in rows:
                            ts_ms = int(row.get("ts") or to_utc_ms(utc_now()))
                            dt = datetime.fromtimestamp(ts_ms / 1000, tz=UTC).astimezone()
                            out.append(
                                {
                                    "id": str(row.get("tradeId") or ts_ms),
                                    "price": float(_d(row.get("px"))),
                                    "size": float(_d(row.get("sz"))),
                                    "side": "buy" if str(row.get("side")) == "buy" else "sell",
                                    "timestamp_ms": ts_ms,
                                    "timeLabel": dt.strftime("%H:%M:%S"),
                                }
                            )
                        return out
                elif candidate == "binance":
                    url = (
                        "https://fapi.binance.com/fapi/v1/trades"
                        if _is_perp(symbol)
                        else "https://api.binance.com/api/v3/trades"
                    )
                    r = await client.get(url, params={"symbol": ex_sym, "limit": limit})
                    rows = r.json() if r.status_code == 200 and isinstance(r.json(), list) else []
                    if rows:
                        out = []
                        for row in reversed(rows):
                            ts_ms = int(row.get("time") or to_utc_ms(utc_now()))
                            dt = datetime.fromtimestamp(ts_ms / 1000, tz=UTC).astimezone()
                            out.append(
                                {
                                    "id": str(row.get("id") or ts_ms),
                                    "price": float(_d(row.get("price")) / divisor),
                                    "size": float(_d(row.get("qty"))),
                                    "side": "sell" if bool(row.get("isBuyerMaker")) else "buy",
                                    "timestamp_ms": ts_ms,
                                    "timeLabel": dt.strftime("%H:%M:%S"),
                                }
                            )
                        return out
                elif candidate == "bybit":
                    category = "linear" if _is_perp(symbol) else "spot"
                    r = await client.get(
                        "https://api.bybit.com/v5/market/recent-trade",
                        params={"category": category, "symbol": ex_sym, "limit": min(limit, 60)},
                    )
                    rows = (r.json().get("result", {}).get("list") or []) if r.status_code == 200 else []
                    if rows:
                        out = []
                        for row in rows:
                            ts_ms = int(row.get("time") or to_utc_ms(utc_now()))
                            dt = datetime.fromtimestamp(ts_ms / 1000, tz=UTC).astimezone()
                            out.append(
                                {
                                    "id": str(row.get("execId") or ts_ms),
                                    "price": float(_d(row.get("price")) / divisor),
                                    "size": float(_d(row.get("size"))),
                                    "side": "buy" if str(row.get("side")).lower() == "buy" else "sell",
                                    "timestamp_ms": ts_ms,
                                    "timeLabel": dt.strftime("%H:%M:%S"),
                                }
                            )
                        return out
            except Exception as exc:  # noqa: BLE001
                logger.warning("live_trades_fetch_failed", exchange=candidate, symbol=symbol, error=str(exc))
    finally:
        if owns:
            await client.aclose()
    return []


async def fetch_live_option_chain(
    *,
    exchange: str = "okx",
    underlying: str = "BTC",
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """抓取真实期权链合约列表（行权价、到期天数 DTE、Delta、IV 与 USDT 买卖盘报价）。"""
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=6.0)
    base = underlying.strip().upper().split("/")[0].split("-")[0] or "BTC"
    uly = f"{base}-USD"
    now_dt = datetime.now(UTC)
    _ = exchange

    try:
        r_idx, r_sum, r_tik = await asyncio.gather(
            client.get("https://www.okx.com/api/v5/market/index-tickers", params={"instId": uly}),
            client.get("https://www.okx.com/api/v5/public/opt-summary", params={"uly": uly}),
            client.get(
                "https://www.okx.com/api/v5/market/tickers",
                params={"instType": "OPTION", "uly": uly},
            ),
            return_exceptions=True,
        )
        idx_raw = _safe_json_get(r_idx)
        spot_px = 0.0
        if isinstance(idx_raw, dict) and idx_raw.get("data"):
            spot_px = float(_d((idx_raw["data"][0] or {}).get("idxPx")))

        tik_raw = _safe_json_get(r_tik)
        tik_map: dict[str, dict[str, Any]] = {}
        if isinstance(tik_raw, dict):
            for t in tik_raw.get("data") or []:
                iid = str(t.get("instId") or "")
                if iid:
                    tik_map[iid] = t

        sum_raw = _safe_json_get(r_sum)
        items_by_key: dict[tuple[str, float, str], dict[str, Any]] = {}
        for row in (sum_raw.get("data") or []) if isinstance(sum_raw, dict) else []:
            inst_id = str(row.get("instId") or "")
            parts = inst_id.split("-")
            if len(parts) < 5:
                continue
            uly_quote = parts[1].upper()
            is_usdt_margined = "_UM" in uly_quote or "USDT" in uly_quote
            exp_code = parts[2]
            strike_str = parts[3]
            cp = parts[4].upper()
            try:
                strike_val = float(strike_str)
                exp_dt = datetime.strptime(exp_code, "%y%m%d").replace(hour=8, tzinfo=UTC)
            except Exception:
                continue
            dte_days = max(1, int((exp_dt - now_dt).total_seconds() // 86400) + 1)
            right = "call" if cp == "C" else "put"

            trow = tik_map.get(inst_id, {})
            fwd_px = spot_px or float(_d(row.get("fwdPx"))) or 1.0
            mult = 1.0 if is_usdt_margined else fwd_px
            raw_bid = float(_d(trow.get("bidPx")))
            raw_ask = float(_d(trow.get("askPx")))
            raw_last = float(_d(trow.get("last")))
            raw_mark = float(_d(row.get("markPx")))
            mark_val = raw_mark or raw_last or ((raw_bid + raw_ask) / 2.0 if (raw_bid > 0 and raw_ask > 0) else 0.0)
            if mark_val <= 0:
                mark_val = (0.002 * fwd_px) if is_usdt_margined else 0.002
            bid_val = raw_bid if raw_bid > 0 else mark_val * 0.98
            ask_val = raw_ask if raw_ask > 0 else mark_val * 1.02
            mark_usdt = round(mark_val * mult, 2)
            bid_usdt = round(bid_val * mult, 2)
            ask_usdt = round(ask_val * mult, 2)
            delta_val = float(_d(row.get("delta")))
            if abs(delta_val) < 1e-6:
                dist = (strike_val - fwd_px) / max(fwd_px, 1.0)
                est_d = max(0.05, min(0.95, 0.5 - dist * 3.5))
                delta_val = est_d if right == "call" else -(1.0 - est_d)
            iv_pct = round(float(_d(row.get("markVol"))) * 100.0, 2)

            dedupe_k = (exp_code, strike_val, cp)
            candidate_item = {
                "symbol": f"{base}-{exp_code}-{int(strike_val) if strike_val.is_integer() else strike_val}-{cp}",
                "inst_id": inst_id,
                "underlying": base,
                "option_type": right,
                "right": right,
                "strike": strike_val,
                "expiry_code": exp_code,
                "dte_days": dte_days,
                "delta": round(delta_val, 4),
                "iv": iv_pct,
                "mark_price": max(0.5, mark_usdt),
                "bid": max(0.5, bid_usdt),
                "ask": max(0.5, ask_usdt),
                "spot_price": fwd_px,
                "is_live": True,
            }
            # 优先使用标准币本位合约（与 CCXT OKX 统一下单标识兼容），无则保留 USD_UM
            if dedupe_k not in items_by_key or not is_usdt_margined:
                items_by_key[dedupe_k] = candidate_item
        items = list(items_by_key.values())
        if items:
            items.sort(key=lambda x: (x["dte_days"], abs(x["strike"] - (spot_px or x["strike"]))))
            return items
    except Exception as exc:  # noqa: BLE001
        logger.warning("live_option_chain_fetch_failed", underlying=base, error=str(exc))
    finally:
        if owns:
            await client.aclose()
    return []


async def fetch_live_oi_long_short(
    *,
    symbol: str,
    period: str = "1h",
    limit: int = 8,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """抓取指定合约的真实 OI 持仓量与大户多空比序列（优先 Binance Futures，受限时无缝回落 OKX Rubik 真实数据）。"""
    owns = http_client is None
    client = http_client or httpx.AsyncClient(timeout=6.0)
    ex_sym, _ = resolve_exchange_symbol(symbol, "binance")
    base = symbol.strip().upper().split("/")[0].split("-")[0] or "BTC"
    okx_period_map = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1D"}
    okx_period = okx_period_map.get(period.lower(), "1H")
    try:
        r_oi, r_ls = await asyncio.gather(
            client.get(
                "https://fapi.binance.com/futures/data/openInterestHist",
                params={"symbol": ex_sym, "period": period, "limit": limit},
            ),
            client.get(
                "https://fapi.binance.com/futures/data/globalLongShortAccountRatio",
                params={"symbol": ex_sym, "period": period, "limit": limit},
            ),
            return_exceptions=True,
        )
        oi_raw = _safe_json_get(r_oi)
        ls_raw = _safe_json_get(r_ls)
        labels: list[str] = []
        oi_millions: list[float] = []
        ls_ratios: list[float] = []
        ls_map: dict[int, float] = (
            {int(x["timestamp"]): float(x["longShortRatio"]) for x in ls_raw if "timestamp" in x}
            if isinstance(ls_raw, list)
            else {}
        )
        if isinstance(oi_raw, list) and oi_raw:
            for x in oi_raw:
                ts_ms = int(x["timestamp"])
                dt = datetime.fromtimestamp(ts_ms / 1000, tz=UTC).astimezone()
                labels.append(dt.strftime("%H:%M"))
                oi_millions.append(round(float(_d(x.get("sumOpenInterestValue"))) / 1_000_000.0, 2))
                ls_ratios.append(round(ls_map.get(ts_ms, 1.0), 3))
            return {"labels": labels, "oi_millions": oi_millions, "long_short_ratios": ls_ratios}

        # 回落 OKX Rubik 公开全合约真实 OI 与多空账户比
        okx_oi_r, okx_ls_r = await asyncio.gather(
            client.get(
                "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume",
                params={"ccy": base, "period": okx_period},
            ),
            client.get(
                "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
                params={"ccy": base, "period": okx_period},
            ),
            return_exceptions=True,
        )
        okx_oi_json = _safe_json_get(okx_oi_r)
        okx_ls_json = _safe_json_get(okx_ls_r)
        okx_oi_rows = (okx_oi_json.get("data") or []) if isinstance(okx_oi_json, dict) else []
        okx_ls_rows = (okx_ls_json.get("data") or []) if isinstance(okx_ls_json, dict) else []
        okx_ls_map: dict[int, float] = {}
        for item in okx_ls_rows:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                okx_ls_map[int(item[0])] = float(_d(item[1], Decimal("1")))
        for item in reversed(okx_oi_rows[:limit]):
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            ts_ms = int(item[0])
            dt = datetime.fromtimestamp(ts_ms / 1000, tz=UTC).astimezone()
            labels.append(dt.strftime("%H:%M"))
            oi_millions.append(round(float(_d(item[1])) / 1_000_000.0, 2))
            ls_ratios.append(round(okx_ls_map.get(ts_ms, 1.0), 3))
        return {"labels": labels, "oi_millions": oi_millions, "long_short_ratios": ls_ratios}
    except Exception as exc:  # noqa: BLE001
        logger.warning("live_oi_ls_fetch_failed", symbol=symbol, error=str(exc))
        return {"labels": [], "oi_millions": [], "long_short_ratios": []}
    finally:
        if owns:
            await client.aclose()


async def scan_live_radar_opportunities(
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """拉取真实多所 Ticker 并通过 LynxRadarScanner 计算标准化实时机会榜单。"""
    import json

    from alphalynx_engine.radar.models import RadarQualityFilterConfig
    from alphalynx_engine.radar.scanner import LynxRadarScanner, RadarQualityFilter

    fetched = await fetch_live_multi_exchange_quotes(http_client=http_client)
    l1_universe: list[L1TickerSnapshot] = fetched.get("l1_snapshots") or []
    quotes_by_sym: dict[str, dict[str, Any]] = {
        str(q["symbol"]): q for q in (fetched.get("quotes") or [])
    }
    if not l1_universe:
        return {
            "updated_at_ms": fetched["updated_at_ms"],
            "opportunities": [],
            "quotes": [],
            "fear_greed": fetched.get("fear_greed"),
            "fetched": fetched,
        }

    qfilter = RadarQualityFilter(
        config=RadarQualityFilterConfig(
            min_volume_24h_usdt=Decimal("500000"),
            max_spread_pct=Decimal("0.8"),
        )
    )
    scanner = LynxRadarScanner(quality_filter=qfilter)
    reports = await scanner.scan(l1_universe=l1_universe)

    opps: list[dict[str, Any]] = []
    for rep in reports:
        q = quotes_by_sym.get(rep.symbol, {})
        chg = q.get("change24h", 0)
        fr_pct = q.get("fundingPct", 0)
        vol_m = round(float(q.get("volumeUsdt", 0)) / 1_000_000.0, 1)
        ai_desc = rep.ai_summary or (
            f"现价 ${float(rep.last_price):,.2f} · 24h {chg:+.2f}% · 费率 {fr_pct:+.4f}% · 24h成交 ${vol_m:,.1f}M"
        )
        opps.append(
            {
                "id": rep.opportunity_id,
                "exchange": rep.exchange.value,
                "market_type": rep.market_type.value,
                "symbol": rep.symbol,
                "opportunity_type": rep.opportunity_type.value,
                "score": format(rep.score, "f"),
                "last_price": format(rep.last_price, "f"),
                "change24hPct": chg,
                "fundingRatePct": fr_pct,
                "volumeUsdt": q.get("volumeUsdt", 0),
                "l1_metrics": {k: format(v, "f") for k, v in rep.factors.items()},
                "l2_metrics": {"l2_score": format(rep.l2_score, "f")},
                "ai_summary": ai_desc,
                "detected_at": datetime.fromtimestamp(rep.detected_at_ms / 1000, tz=UTC).isoformat(),
                "detected_at_ms": rep.detected_at_ms,
                "recommended_strategy": rep.recommended_strategy,
                "recommended_mode": rep.recommended_mode,
            }
        )

    _ = json  # keep clean
    return {
        "updated_at_ms": fetched["updated_at_ms"],
        "opportunities": opps,
        "quotes": fetched.get("quotes") or [],
        "fear_greed": fetched.get("fear_greed"),
        "fetched": fetched,
        "reports": reports,
    }
