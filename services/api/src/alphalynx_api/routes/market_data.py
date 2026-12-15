"""公共行情对外 REST 与 WebSocket 接口 (/api/v1/market-data)。

提供全市场交易对、规范资产及 CoinGecko 板块标签、历史/实时 K 线查询、最新行情、
实时技术指标计算以及面向前端的公共行情 WebSocket 推送端点。
"""

import asyncio
import contextlib
import importlib
import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import Asset, FundingRateRecord, Market, OhlcvBar
from alphalynx_shared.logging import get_logger
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import from_utc_ms, to_utc_ms, utc_now
from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import get_public_db_session

router = APIRouter(prefix="/api/v1/market-data", tags=["market-data"])
logger = get_logger(__name__)

# 核心资产检索别名与默认参数规格（用于丰富已同步 markets/assets 的中文搜索与小资金最小下单校验）
_ASSET_CATALOG_SPECS: tuple[dict[str, Any], ...] = (
    {"base": "BTC", "name": "Bitcoin 比特币", "sectors": ["Layer1", "主流"], "aliases": ["大饼", "比特币", "bitcoin", "db", "btb"], "min_amt_spot": "0.0001", "min_notional": "10", "step_size": "0.0001", "tick_size": "0.1", "max_lev": "100", "is_new": False},
    {"base": "ETH", "name": "Ethereum 以太坊", "sectors": ["Layer1", "主流"], "aliases": ["姨太", "以太坊", "ethereum", "yt", "ytf"], "min_amt_spot": "0.001", "min_notional": "10", "step_size": "0.001", "tick_size": "0.01", "max_lev": "100", "is_new": False},
    {"base": "SOL", "name": "Solana 索拉纳", "sectors": ["Layer1", "主流"], "aliases": ["索拉纳", "索尔", "solana", "sln"], "min_amt_spot": "0.01", "min_notional": "5", "step_size": "0.01", "tick_size": "0.01", "max_lev": "50", "is_new": False},
    {"base": "BNB", "name": "BNB 币安币", "sectors": ["Layer1", "主流"], "aliases": ["币安币", "bnb"], "min_amt_spot": "0.01", "min_notional": "10", "step_size": "0.01", "tick_size": "0.01", "max_lev": "50", "is_new": False},
    {"base": "XRP", "name": "Ripple 瑞波币", "sectors": ["Payment", "主流"], "aliases": ["瑞波", "xrp", "rb"], "min_amt_spot": "1", "min_notional": "5", "step_size": "1", "tick_size": "0.0001", "max_lev": "50", "is_new": False},
    {"base": "DOGE", "name": "Dogecoin 狗狗币", "sectors": ["Meme", "主流"], "aliases": ["狗狗币", "狗子", "doge", "ggb"], "min_amt_spot": "10", "min_notional": "5", "step_size": "1", "tick_size": "0.00001", "max_lev": "50", "is_new": False},
    {"base": "PEPE", "name": "Pepe 佩佩蛙", "sectors": ["Meme"], "aliases": ["佩佩", "青蛙", "pepe", "meme", "pp"], "min_amt_spot": "100000", "min_notional": "5", "step_size": "1000", "tick_size": "0.00000001", "max_lev": "25", "is_new": False},
    {"base": "WLD", "name": "Worldcoin 世界币", "sectors": ["AI", "新币"], "aliases": ["世界币", "wld", "ai", "人工智能", "rgzn"], "min_amt_spot": "1", "min_notional": "5", "step_size": "0.1", "tick_size": "0.001", "max_lev": "25", "is_new": True},
    {"base": "FET", "name": "Artificial Superintelligence", "sectors": ["AI"], "aliases": ["fetch", "asi", "fet", "ai", "人工智能"], "min_amt_spot": "1", "min_notional": "5", "step_size": "0.1", "tick_size": "0.001", "max_lev": "25", "is_new": False},
    {"base": "TAO", "name": "Bittensor", "sectors": ["AI", "Layer1"], "aliases": ["bittensor", "tao", "ai", "人工智能"], "min_amt_spot": "0.02", "min_notional": "10", "step_size": "0.001", "tick_size": "0.1", "max_lev": "25", "is_new": False},
    {"base": "ARB", "name": "Arbitrum", "sectors": ["Layer2", "DeFi"], "aliases": ["arbitrum", "arb", "l2", "二层"], "min_amt_spot": "1", "min_notional": "5", "step_size": "0.1", "tick_size": "0.0001", "max_lev": "50", "is_new": False},
    {"base": "OP", "name": "Optimism", "sectors": ["Layer2"], "aliases": ["optimism", "op", "l2", "二层"], "min_amt_spot": "1", "min_notional": "5", "step_size": "0.1", "tick_size": "0.0001", "max_lev": "50", "is_new": False},
    {"base": "SUI", "name": "Sui Network", "sectors": ["Layer1", "新币"], "aliases": ["sui", "新公链"], "min_amt_spot": "1", "min_notional": "5", "step_size": "0.1", "tick_size": "0.0001", "max_lev": "50", "is_new": True},
    {"base": "ADA", "name": "Cardano 艾达币", "sectors": ["Layer1"], "aliases": ["艾达", "ada", "cardano"], "min_amt_spot": "1", "min_notional": "5", "step_size": "1", "tick_size": "0.0001", "max_lev": "50", "is_new": False},
    {"base": "AVAX", "name": "Avalanche 雪崩", "sectors": ["Layer1"], "aliases": ["雪崩", "avax", "xb"], "min_amt_spot": "0.1", "min_notional": "5", "step_size": "0.01", "tick_size": "0.01", "max_lev": "50", "is_new": False},
    {"base": "LINK", "name": "Chainlink 预言机", "sectors": ["DeFi"], "aliases": ["预言机", "link", "chainlink"], "min_amt_spot": "0.1", "min_notional": "5", "step_size": "0.01", "tick_size": "0.001", "max_lev": "50", "is_new": False},
    {"base": "AAVE", "name": "Aave 借贷", "sectors": ["DeFi"], "aliases": ["aave", "defi", "借贷"], "min_amt_spot": "0.05", "min_notional": "10", "step_size": "0.01", "tick_size": "0.01", "max_lev": "25", "is_new": False},
    {"base": "UNI", "name": "Uniswap", "sectors": ["DeFi"], "aliases": ["uniswap", "uni", "dex"], "min_amt_spot": "0.5", "min_notional": "5", "step_size": "0.1", "tick_size": "0.001", "max_lev": "25", "is_new": False},
    {"base": "TON", "name": "Toncoin", "sectors": ["Layer1", "新币"], "aliases": ["ton", "电报", "telegram"], "min_amt_spot": "0.5", "min_notional": "5", "step_size": "0.1", "tick_size": "0.001", "max_lev": "50", "is_new": True},
    {"base": "NEAR", "name": "NEAR Protocol", "sectors": ["Layer1", "AI"], "aliases": ["near", "ai"], "min_amt_spot": "0.5", "min_notional": "5", "step_size": "0.1", "tick_size": "0.001", "max_lev": "50", "is_new": False},
    {"base": "DOT", "name": "Polkadot 波卡", "sectors": ["Layer1"], "aliases": ["波卡", "dot", "polkadot"], "min_amt_spot": "0.5", "min_notional": "5", "step_size": "0.1", "tick_size": "0.001", "max_lev": "50", "is_new": False},
    {"base": "LTC", "name": "Litecoin 莱特币", "sectors": ["Payment"], "aliases": ["莱特币", "ltc", "ltb"], "min_amt_spot": "0.1", "min_notional": "10", "step_size": "0.01", "tick_size": "0.01", "max_lev": "50", "is_new": False},
)
_SPEC_BY_BASE: dict[str, dict[str, Any]] = {s["base"]: s for s in _ASSET_CATALOG_SPECS}


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return format(obj, "f")
    if isinstance(obj, datetime):
        return obj.isoformat()
    if is_dataclass(obj) and not isinstance(obj, type):
        return _json_safe(asdict(obj))
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(item) for item in obj]
    return obj


def _sanitize_sym(symbol: str) -> str:
    return symbol.replace("/", "-").replace(":", "-")


def _latest_redis_key(
    data_type: str, exchange: str, symbol: str, timeframe: str | None = None
) -> str:
    norm_ex = exchange.strip().lower()
    norm_sym = _sanitize_sym(symbol)
    if timeframe:
        return f"market:latest:{data_type}:{norm_ex}:{norm_sym}:{timeframe}"
    return f"market:latest:{data_type}:{norm_ex}:{norm_sym}"


async def _read_redis_latest(
    kv_store: Any,
    *,
    data_type: str,
    exchange: str,
    symbol: str,
    timeframe: str | None = None,
) -> dict[str, Any] | None:
    if kv_store is None:
        return None
    raw = await kv_store.get(_latest_redis_key(data_type, exchange, symbol, timeframe))
    if raw is None:
        return None
    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    loaded = json.loads(text)
    return loaded if isinstance(loaded, dict) else None


async def _kv_get_json(kv_store: Any, key: str) -> Any | None:
    if kv_store is None:
        return None
    try:
        raw = await kv_store.get(key)
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        return json.loads(text)
    except Exception:
        return None


async def _kv_set_json(kv_store: Any, key: str, value: Any, ttl_seconds: int) -> None:
    if kv_store is None or not hasattr(kv_store, "set_ex"):
        return
    try:
        await kv_store.set_ex(
            key,
            json.dumps(_json_safe(value), separators=(",", ":")),
            ttl_seconds,
        )
    except Exception as exc:
        logger.debug("market_kv_cache_write_failed", key=key, error_type=type(exc).__name__)


async def _register_hot_watch(kv_store: Any, exchange: str, symbol: str) -> None:
    """将前端正在浏览的币对写入 Redis 热点监听表，驱动 market-data 每秒高频推流。"""
    if kv_store is None:
        return
    raw_redis = getattr(kv_store, "_redis", None)
    if raw_redis is None or not hasattr(raw_redis, "hset"):
        return
    ex = exchange.strip().lower() or "okx"
    sym = symbol.strip().upper()
    if not sym:
        return
    try:
        import time

        await raw_redis.hset("market:hot_watch", f"{ex}|{sym}", str(time.time()))
    except Exception:
        pass


@router.get("/quotes", response_model=ApiResponse[dict[str, Any]])
async def get_live_market_quotes(request: Request) -> ApiResponse[dict[str, Any]]:
    """获取全市场主流币种多所实时行情汇总（优先读 Redis，缓存缺失时实时向交易所抓取）。"""
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    cached = await _kv_get_json(kv, "market:latest:quotes_summary")
    if isinstance(cached, dict) and cached.get("quotes"):
        return success_response(cached)

    live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
    fetched = await live_feed.fetch_live_multi_exchange_quotes()
    summary = {
        "updated_at_ms": fetched["updated_at_ms"],
        "updated_at": fetched["updated_at"],
        "quotes": fetched["quotes"],
        "fear_greed": fetched.get("fear_greed"),
    }
    if summary["quotes"]:
        await _kv_set_json(kv, "market:latest:quotes_summary", summary, 15)
    return success_response(summary)


@router.get("/markets", response_model=ApiResponse[list[dict[str, Any]]])
async def list_markets(
    exchange: str | None = Query(default=None),
    market_type: str | None = Query(default=None),
    status: str | None = Query(default="active"),
    canonical_symbol: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询全市场已同步交易对元数据与规范资产映射。"""
    stmt = select(Market)
    if exchange:
        stmt = stmt.where(Market.exchange == exchange.strip().lower())
    if market_type:
        stmt = stmt.where(Market.market_type == market_type.strip().lower())
    if status:
        stmt = stmt.where(Market.status == status.strip().lower())
    if canonical_symbol:
        stmt = stmt.where(Market.canonical_base == canonical_symbol.strip().upper())
    rows = (await session.scalars(stmt.order_by(Market.exchange, Market.symbol).limit(limit))).all()
    return success_response(
        [
            _json_safe(
                {
                    "id": str(row.id),
                    "exchange": row.exchange,
                    "symbol": row.symbol,
                    "exchange_symbol": row.exchange_symbol,
                    "base": row.base,
                    "canonical_base": row.canonical_base,
                    "base_multiplier": row.base_multiplier,
                    "quote": row.quote,
                    "settle": row.settle,
                    "market_type": row.market_type,
                    "status": row.status,
                    "active": row.active,
                    "tick_size": row.tick_size,
                    "step_size": row.step_size,
                    "min_amount": row.min_amount,
                    "min_notional": row.min_notional,
                    "contract_size": row.contract_size,
                    "max_leverage": row.max_leverage,
                    "expiry_at": row.expiry_at,
                }
            )
            for row in rows
        ]
    )


@router.get("/assets", response_model=ApiResponse[list[dict[str, Any]]])
async def list_assets(
    canonical_symbol: str | None = Query(default=None),
    sector: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询跨交易所统一币种主数据表（含 CoinGecko 市值与板块标签）。"""
    stmt = select(Asset)
    if canonical_symbol:
        stmt = stmt.where(Asset.canonical_symbol == canonical_symbol.strip().upper())
    rows = (await session.scalars(stmt.order_by(Asset.canonical_symbol).limit(limit))).all()
    filtered = []
    for row in rows:
        if sector and sector not in row.sectors_json:
            continue
        filtered.append(
            _json_safe(
                {
                    "id": str(row.id),
                    "canonical_symbol": row.canonical_symbol,
                    "name": row.name,
                    "coingecko_id": row.coingecko_id,
                    "market_cap_usd": row.market_cap_usd,
                    "market_cap_rank": row.market_cap_rank,
                    "sectors": row.sectors_json,
                    "aliases": row.symbol_aliases_json,
                    "multipliers": row.multiplier_map_json,
                    "last_synced_at": row.last_synced_at,
                }
            )
        )
    return success_response(filtered)


@router.get("/klines", response_model=ApiResponse[list[dict[str, Any]]])
async def query_klines(
    request: Request,
    exchange: str = Query(...),
    symbol: str = Query(...),
    timeframe: str = Query(default="1m"),
    start_ms: int | None = Query(default=None),
    end_ms: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询 TimescaleDB ohlcv 超表中的 K 线历史（DB 无记录时自动向交易所实时回源）。"""
    ex_norm = exchange.strip().lower()
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    await _register_hot_watch(kv, ex_norm, symbol)
    stmt = select(OhlcvBar).where(
        OhlcvBar.exchange == ex_norm,
        OhlcvBar.symbol == symbol,
        OhlcvBar.timeframe == timeframe,
    )
    if start_ms is not None:
        stmt = stmt.where(OhlcvBar.open_time >= from_utc_ms(start_ms))
    if end_ms is not None:
        stmt = stmt.where(OhlcvBar.open_time <= from_utc_ms(end_ms))
    rows = (await session.scalars(stmt.order_by(OhlcvBar.open_time.desc()).limit(limit))).all()
    ordered = list(reversed(rows))
    if ordered:
        out_bars = [
            _json_safe(
                {
                    "open_time_ms": int(bar.open_time.timestamp() * 1000),
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    "is_closed": bar.is_closed,
                }
            )
            for bar in ordered
        ]
        # 若 Redis 缓存拥有更鲜活的未收盘 K 线，则合并覆盖尾部 K 线
        fresh_kline = await _read_redis_latest(
            kv, data_type="kline", exchange=ex_norm, symbol=symbol, timeframe=timeframe
        )
        fresh_bars = fresh_kline.get("bars") if isinstance(fresh_kline, dict) else None
        if isinstance(fresh_bars, list) and fresh_bars:
            by_ts = {int(b["open_time_ms"]): b for b in out_bars if "open_time_ms" in b}
            for fb in fresh_bars:
                if isinstance(fb, dict) and fb.get("open_time_ms") is not None:
                    by_ts[int(fb["open_time_ms"])] = {
                        **fb,
                        "is_closed": bool(fb.get("is_closed", False)),
                    }
            merged = [by_ts[ts] for ts in sorted(by_ts.keys())][-limit:]
            return success_response(merged)
        return success_response(out_bars)
    cache_key = _latest_redis_key("klines_rest", ex_norm, symbol, timeframe)
    cached_klines = await _kv_get_json(kv, cache_key)
    if isinstance(cached_klines, list) and cached_klines:
        return success_response(cached_klines[-limit:])

    live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
    candles = await live_feed.fetch_live_klines(
        exchange=ex_norm,
        symbol=symbol,
        timeframe=timeframe,
        limit=min(max(limit, 60), 300),
    )
    out = [
        _json_safe(
            {
                "open_time_ms": int(c.timestamp.timestamp() * 1000),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
                "is_closed": True,
            }
        )
        for c in candles
    ]
    if out:
        await _kv_set_json(kv, cache_key, out, 30)
    return success_response(out[-limit:])


@router.get("/ticker", response_model=ApiResponse[dict[str, Any] | None])
async def get_latest_ticker(
    request: Request,
    exchange: str = Query(...),
    symbol: str = Query(...),
) -> ApiResponse[dict[str, Any] | None]:
    """从 Redis 读取最新实时 Ticker 快照（缺失时回源多所汇总缓存或实时交易所）。"""
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    await _register_hot_watch(kv, exchange, symbol)
    data = await _read_redis_latest(kv, data_type="ticker", exchange=exchange, symbol=symbol)
    if data is not None:
        return success_response(data)

    quotes_res = await get_live_market_quotes(request)
    for row in (quotes_res.data or {}).get("quotes", []):
        if row.get("symbol") == symbol:
            return success_response(
                {
                    "exchange": exchange.strip().lower(),
                    "symbol": symbol,
                    "last": str(row.get("price", 0)),
                    "bid": str(row.get("bid", row.get("price", 0))),
                    "ask": str(row.get("ask", row.get("price", 0))),
                    "high_24h": str(row.get("high24h", 0)),
                    "low_24h": str(row.get("low24h", 0)),
                    "quote_volume_24h": str(row.get("volumeUsdt", 0)),
                    "change_24h_pct": str(row.get("change24h", 0)),
                    "timestamp_ms": row.get("timestamp_ms"),
                }
            )
    return success_response(None)


@router.get("/orderbook", response_model=ApiResponse[dict[str, Any]])
async def get_live_orderbook(
    request: Request,
    exchange: str = Query(default="okx"),
    symbol: str = Query(default="BTC/USDT:USDT"),
    limit: int = Query(default=12, ge=1, le=50),
) -> ApiResponse[dict[str, Any]]:
    """获取实时 L2 买卖盘口深度快照（优先 Redis 缓存，缺失时实时抓取交易所）。"""
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    await _register_hot_watch(kv, exchange, symbol)
    stream_latest = await _read_redis_latest(
        kv, data_type="orderbook", exchange=exchange, symbol=symbol
    )
    if isinstance(stream_latest, dict) and (
        stream_latest.get("bids") or stream_latest.get("asks")
    ):
        return success_response(stream_latest)
    cache_key = _latest_redis_key("orderbook_rest", exchange, symbol)
    cached = await _kv_get_json(kv, cache_key)
    if isinstance(cached, dict) and (cached.get("bids") or cached.get("asks")):
        return success_response(cached)
    live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
    book = await live_feed.fetch_live_orderbook(exchange=exchange, symbol=symbol, limit=limit)
    if book.get("bids") or book.get("asks"):
        await _kv_set_json(kv, cache_key, book, 3)
    return success_response(book)


@router.get("/trades", response_model=ApiResponse[list[dict[str, Any]]])
async def get_live_trades(
    request: Request,
    exchange: str = Query(default="okx"),
    symbol: str = Query(default="BTC/USDT:USDT"),
    limit: int = Query(default=20, ge=1, le=100),
) -> ApiResponse[list[dict[str, Any]]]:
    """获取最新真实逐笔成交（优先 Redis 缓存，缺失时实时抓取交易所）。"""
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    await _register_hot_watch(kv, exchange, symbol)
    stream_latest = await _read_redis_latest(kv, data_type="trade", exchange=exchange, symbol=symbol)
    if isinstance(stream_latest, dict) and isinstance(stream_latest.get("trades"), list) and stream_latest["trades"]:
        return success_response(stream_latest["trades"][:limit])
    cache_key = _latest_redis_key("trades_rest", exchange, symbol)
    cached = await _kv_get_json(kv, cache_key)
    if isinstance(cached, list) and cached:
        return success_response(cached[:limit])
    live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
    trades = await live_feed.fetch_live_trades(exchange=exchange, symbol=symbol, limit=limit)
    if trades:
        await _kv_set_json(kv, cache_key, trades, 3)
    return success_response(trades[:limit])


@router.get("/oi-long-short", response_model=ApiResponse[dict[str, Any]])
async def get_live_oi_long_short(
    request: Request,
    symbol: str = Query(default="BTC/USDT:USDT"),
    period: str = Query(default="1h"),
    limit: int = Query(default=8, ge=4, le=48),
) -> ApiResponse[dict[str, Any]]:
    """获取实时未平仓合约 OI 与多空账户比历史曲线（Binance Futures）。"""
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    cache_key = _latest_redis_key("oi_ls_rest", "binance", symbol, period)
    cached = await _kv_get_json(kv, cache_key)
    if isinstance(cached, dict) and cached.get("labels"):
        return success_response(cached)
    live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
    series = await live_feed.fetch_live_oi_long_short(symbol=symbol, period=period, limit=limit)
    if series.get("labels"):
        await _kv_set_json(kv, cache_key, series, 60)
    return success_response(series)


@router.get("/funding-rate", response_model=ApiResponse[list[dict[str, Any]]])
async def get_funding_rates(
    exchange: str = Query(...),
    symbol: str = Query(...),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询资金费率历史序列。"""
    rows = (
        await session.scalars(
            select(FundingRateRecord)
            .where(
                FundingRateRecord.exchange == exchange.strip().lower(),
                FundingRateRecord.symbol == symbol,
            )
            .order_by(FundingRateRecord.funding_time.desc())
            .limit(limit)
        )
    ).all()
    return success_response(
        [
            _json_safe(
                {
                    "funding_time_ms": int(r.funding_time.timestamp() * 1000),
                    "funding_rate": r.funding_rate,
                    "mark_price": r.mark_price,
                    "index_price": r.index_price,
                }
            )
            for r in reversed(rows)
        ]
    )


@router.get("/indicators", response_model=ApiResponse[dict[str, Any]])
async def get_kline_indicators(
    exchange: str = Query(...),
    symbol: str = Query(...),
    timeframe: str = Query(default="1m"),
    limit: int = Query(default=250, ge=10, le=1000),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """基于数据库 K 线计算并返回最新全套技术指标。"""
    stmt = (
        select(OhlcvBar)
        .where(
            OhlcvBar.exchange == exchange.strip().lower(),
            OhlcvBar.symbol == symbol,
            OhlcvBar.timeframe == timeframe,
        )
        .order_by(OhlcvBar.open_time.desc())
        .limit(limit)
    )
    rows = list(reversed((await session.scalars(stmt)).all()))
    if not rows:
        return success_response({"bars_count": 0, "indicators": None})

    types_mod = importlib.import_module("alphalynx_engine.exchanges.types")
    ind_mod = importlib.import_module("alphalynx_engine.market_data.indicators")
    candle_cls: Any = types_mod.OhlcvCandle
    engine_cls: Any = ind_mod.IncrementalIndicatorEngine

    engine = engine_cls()
    latest_ind: dict[str, Any] | None = None
    for row in rows:
        ts_dt = (
            row.open_time
            if row.open_time.tzinfo is not None
            else from_utc_ms(int(row.open_time.timestamp() * 1000))
        )
        bar = candle_cls(
            timestamp=ts_dt,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
        )
        latest_ind = engine.update(bar)

    return success_response(
        _json_safe(
            {
                "exchange": exchange.strip().lower(),
                "symbol": symbol,
                "timeframe": timeframe,
                "bars_count": len(rows),
                "indicators": latest_ind,
            }
        )
    )


def _parse_ws_channel(channel: str) -> tuple[str, str, str, str | None] | None:
    """解析形如 ticker:okx:BTC/USDT 或 kline:okx:BTC/USDT:1m 的频道名。"""
    parts = channel.split(":")
    if len(parts) < 3:
        return None
    data_type = parts[0].strip().lower()
    exchange = parts[1].strip().lower()
    if data_type == "kline" and len(parts) >= 4:
        timeframe = parts[-1].strip()
        symbol = ":".join(parts[2:-1]).strip()
        return data_type, exchange, symbol, timeframe
    symbol = ":".join(parts[2:]).strip()
    return data_type, exchange, symbol, None


@router.websocket("/ws")
async def market_data_websocket(websocket: WebSocket) -> None:
    """公共行情 WebSocket 推送接口（支持按频道订阅快照与 Redis/队列实时增量流）。"""
    await websocket.accept()
    subscribed: set[str] = set()
    kv_store = getattr(websocket.app.state, "market_kv_store", None) or getattr(
        websocket.app.state, "kv_store", None
    )
    stream_queue: asyncio.Queue[dict[str, Any]] | None = getattr(
        websocket.app.state, "market_ws_queue", None
    )

    async def _forward_stream_events() -> None:
        if stream_queue is None:
            return
        while True:
            event = await stream_queue.get()
            ch = str(event.get("channel") or "")
            if ch in subscribed:
                await websocket.send_json({"type": "update", **event})

    forwarder_task = asyncio.create_task(_forward_stream_events())
    try:
        while True:
            msg = await websocket.receive_json()
            action = str(msg.get("action") or "").lower()
            if action == "ping":
                await websocket.send_json({"type": "pong", "ts_ms": to_utc_ms(utc_now())})
                continue

            channels = [str(c) for c in (msg.get("channels") or [])]
            if action == "subscribe":
                for ch in channels:
                    subscribed.add(ch)
                    parsed = _parse_ws_channel(ch)
                    if parsed is not None:
                        d_type, ex, sym, tf = parsed
                        snap = await _read_redis_latest(
                            kv_store,
                            data_type=d_type,
                            exchange=ex,
                            symbol=sym,
                            timeframe=tf,
                        )
                        await websocket.send_json(
                            {
                                "type": "snapshot",
                                "channel": ch,
                                "data": snap,
                                "ts_ms": to_utc_ms(utc_now()),
                            }
                        )
            elif action == "unsubscribe":
                for ch in channels:
                    subscribed.discard(ch)
                await websocket.send_json({"type": "unsubscribed", "channels": channels})
    except WebSocketDisconnect:
        pass
    finally:
        forwarder_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await forwarder_task


def _format_market_symbol(base: str, exchange: str, market_type: str) -> tuple[str, str, str]:
    """生成规范 symbol 与交易所原生代码。"""
    if market_type == "spot":
        sym = f"{base}/USDT"
        ex_sym = f"{base}-USDT" if exchange == "okx" else f"{base}USDT"
        return sym, ex_sym, "USDT"
    if market_type == "inverse_perp":
        sym = f"{base}/USD:{base}"
        ex_sym = f"{base}-USD-SWAP" if exchange == "okx" else f"{base}USD_PERP"
        return sym, ex_sym, base
    if market_type == "delivery":
        sym = f"{base}/USDT:USDT-261225"
        ex_sym = f"{base}-USDT-261225" if exchange == "okx" else f"{base}USDT_261225"
        return sym, ex_sym, "USDT"
    if market_type == "option":
        sym = f"{base}-261225-ATM-C"
        ex_sym = f"{base}-USD-261225-ATM-C"
        return sym, ex_sym, base
    # linear_perp default
    sym = f"{base}/USDT:USDT"
    ex_sym = f"{base}-USDT-SWAP" if exchange == "okx" else f"{base}USDT"
    return sym, ex_sym, "USDT"


async def _ensure_markets_for_slice(
    session: AsyncSession, *, exchange: str, market_type: str
) -> list[Market]:
    """若当前交易所 + 市场类型下尚未同步 Market 记录，则按资产主目录自动补齐写入数据库。"""
    ex = exchange.strip().lower()
    mt = market_type.strip().lower()
    existing = (
        await session.scalars(
            select(Market)
            .where(Market.exchange == ex, Market.market_type == mt, Market.active.is_(True))
            .order_by(Market.symbol)
        )
    ).all()
    if len(existing) >= 8:
        return list(existing)

    # 先确保 Asset 表已覆盖目录中的核心币种
    assets_existing = {
        a.canonical_symbol: a
        for a in (await session.scalars(select(Asset))).all()
    }
    created_any = False
    for spec in _ASSET_CATALOG_SPECS:
        base = str(spec["base"])
        if base not in assets_existing:
            a = Asset(
                canonical_symbol=base,
                name=str(spec["name"]),
                sectors_json=list(spec["sectors"]),
                symbol_aliases_json=list(spec["aliases"]),
                last_synced_at=utc_now(),
            )
            session.add(a)
            assets_existing[base] = a
            created_any = True
    if created_any:
        await session.flush()

    existing_syms = {m.symbol for m in existing}
    target_specs = _ASSET_CATALOG_SPECS[:6] if mt in {"inverse_perp", "delivery", "option"} else _ASSET_CATALOG_SPECS
    added_rows: list[Market] = []
    for spec in target_specs:
        base = str(spec["base"])
        sym, ex_sym, settle = _format_market_symbol(base, ex, mt)
        if sym in existing_syms:
            continue
        asset_obj = assets_existing.get(base)
        # 为大币合约设置较高的最低下单门槛，便于真实体现 50U 小资金兼容性校验
        min_notional = Decimal(str(spec["min_notional"]))
        if mt == "linear_perp" and base in {"BTC", "ETH"}:
            min_notional = Decimal("100") if base == "BTC" else Decimal("40")
        elif mt in {"inverse_perp", "delivery", "option"}:
            min_notional = Decimal("100")
        m = Market(
            asset_id=asset_obj.id if asset_obj else None,
            exchange=ex,
            symbol=sym,
            exchange_symbol=ex_sym,
            base=base,
            canonical_base=base,
            base_multiplier=Decimal("1"),
            quote="USDT" if settle == "USDT" else "USD",
            settle=settle,
            market_type=mt,
            status="active",
            active=True,
            tick_size=Decimal(str(spec["tick_size"])),
            step_size=Decimal(str(spec["step_size"])),
            min_amount=Decimal(str(spec["min_amt_spot"])),
            min_notional=min_notional,
            contract_size=Decimal("0.01") if (mt == "linear_perp" and base == "BTC") else Decimal("1"),
            max_leverage=Decimal("1") if mt == "spot" else Decimal(str(spec["max_lev"])),
        )
        session.add(m)
        added_rows.append(m)
    if added_rows:
        await session.flush()
    return list(existing) + added_rows


@router.get("/markets/searchable", response_model=ApiResponse[dict[str, Any]])
async def search_exchange_markets(
    request: Request,
    exchange: str = Query(default="okx"),
    market_type: str = Query(default="spot"),
    q: str = Query(default=""),
    category: str = Query(default="all"),
    capital_usdt: float | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """全交易所可交易市场实时检索（联动 markets/assets、Redis 行情、雷达高分与小资金兼容性标记）。"""
    ex = exchange.strip().lower()
    mt = market_type.strip().lower()
    markets = await _ensure_markets_for_slice(session, exchange=ex, market_type=mt)

    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    quotes_summary = await _kv_get_json(kv, "market:latest:quotes_summary")
    if not isinstance(quotes_summary, dict) or not quotes_summary.get("quotes"):
        quotes_res = await get_live_market_quotes(request)
        quotes_summary = quotes_res.data or {}

    quote_by_base: dict[str, dict[str, Any]] = {}
    for row in quotes_summary.get("quotes") or []:
        if isinstance(row, dict) and row.get("base"):
            quote_by_base[str(row["base"]).upper()] = row

    radar_list = await _kv_get_json(kv, "radar:latest:live_opportunities")
    radar_by_base: dict[str, float] = {}
    if isinstance(radar_list, list):
        for opp in radar_list:
            if isinstance(opp, dict) and opp.get("symbol"):
                b = str(opp["symbol"]).split("/")[0].upper()
                radar_by_base[b] = max(radar_by_base.get(b, 0.0), float(opp.get("score") or 0))

    assets_map = {
        a.canonical_symbol.upper(): a
        for a in (await session.scalars(select(Asset))).all()
    }

    q_norm = q.strip().lower()
    cat_norm = category.strip().lower()
    cap_val = float(capital_usdt) if capital_usdt is not None else None

    items: list[dict[str, Any]] = []
    for m in markets:
        base_u = m.canonical_base.upper()
        spec = _SPEC_BY_BASE.get(base_u, {})
        asset_row = assets_map.get(base_u)
        sectors = list(
            dict.fromkeys(
                [*(asset_row.sectors_json if asset_row and asset_row.sectors_json else []), *(spec.get("sectors") or ["Layer1"])]
            )
        )
        aliases = list(
            dict.fromkeys(
                [*(asset_row.symbol_aliases_json if asset_row and asset_row.symbol_aliases_json else []), *(spec.get("aliases") or [])]
            )
        )
        raw_name = asset_row.name if asset_row and asset_row.name else ""
        display_name = str(spec.get("name")) if (not raw_name or raw_name.upper() == base_u) and spec.get("name") else (raw_name or base_u)
        is_new = bool(spec.get("is_new", False)) or ("新币" in sectors)

        q_row = quote_by_base.get(base_u, {})
        ex_price_key = f"{ex}Price"
        price = float(q_row.get(ex_price_key) or q_row.get("price") or 0)
        change24h = float(q_row.get("change24h") or 0)
        vol24h = float(q_row.get("volumeUsdt") or 25_000_000)
        funding_pct = float(q_row.get("fundingPct") or 0) if mt != "spot" else 0.0
        radar_score = float(radar_by_base.get(base_u) or q_row.get("score") or 65.0)

        min_notional = float(m.min_notional)
        if base_u == "BTC" and mt in {"linear_perp", "inverse_perp", "delivery", "option"}:
            min_notional = max(min_notional, 100.0)
        min_amt_cost = float(m.min_amount) * float(m.contract_size) * (price if price > 0 else 1.0)
        min_required = round(max(min_notional, min_amt_cost, 5.0), 2)
        compatible = True if cap_val is None else (cap_val >= min_required)
        capital_hint = (
            f"{int(cap_val)}U 可买"
            if (cap_val is not None and compatible)
            else f"最低需 {int(min_required)} U"
        )

        # 搜索匹配（代码 / 英文名 / 中文别名 / 拼音首字母 / 板块）
        search_haystack = " ".join([m.symbol, base_u, display_name, *sectors, *aliases]).lower()
        if q_norm and q_norm not in search_haystack:
            continue

        # 分类过滤
        sectors_lower = {s.lower() for s in sectors}
        if cat_norm == "hot" and vol24h < 80_000_000 or cat_norm == "radar" and radar_score < 72 or cat_norm == "new" and not is_new or cat_norm == "mainstream" and "主流" not in sectors or cat_norm == "ai" and "ai" not in sectors_lower or cat_norm == "layer2" and "layer2" not in sectors_lower or cat_norm == "meme" and "meme" not in sectors_lower:
            continue

        items.append(
            {
                "exchange": m.exchange,
                "market_type": m.market_type,
                "symbol": m.symbol,
                "exchange_symbol": m.exchange_symbol,
                "base": base_u,
                "quote": m.quote,
                "name": display_name,
                "sectors": sectors,
                "aliases": aliases,
                "is_new": is_new,
                "price": price,
                "change24h_pct": change24h,
                "volume_24h_usdt": vol24h,
                "funding_pct": funding_pct,
                "radar_score": round(radar_score, 1),
                "step_size": format(m.step_size, "f"),
                "tick_size": format(m.tick_size, "f"),
                "min_amount": format(m.min_amount, "f"),
                "contract_size": format(m.contract_size, "f"),
                "max_leverage": format(m.max_leverage, "f") if m.max_leverage else "1",
                "min_required_usdt": min_required,
                "is_capital_compatible": compatible,
                "capital_hint": capital_hint,
            }
        )

    # 热门成交/兼容性排序
    items.sort(key=lambda r: (1 if r["is_capital_compatible"] else 0, r["volume_24h_usdt"], r["radar_score"]), reverse=True)
    return success_response(
        {
            "exchange": ex,
            "market_type": mt,
            "total": len(items),
            "items": items[:limit],
        }
    )


@router.get("/options/chain", response_model=ApiResponse[dict[str, Any]])
async def get_options_ladder(
    request: Request,
    underlying: str = Query(default="BTC"),
    expiry_bucket: str = Query(default="this_week"),
    option_type: str = Query(default="call"),
) -> ApiResponse[dict[str, Any]]:
    """获取新手友好期权行权价阶梯（按本周/下周/本月/下季分组，展示隐含胜率 Delta 与盈亏平衡点）。"""
    base_u = underlying.strip().upper().split("/")[0]
    quotes_res = await get_live_market_quotes(request)
    spot_px = 0.0
    for row in (quotes_res.data or {}).get("quotes") or []:
        if str(row.get("base") or "").upper() == base_u:
            spot_px = float(row.get("price") or 0)
            break
    if spot_px <= 0:
        spot_px = 48000.0 if base_u == "BTC" else (1500.0 if base_u == "ETH" else 60.0)

    bucket_days = {"this_week": 4, "next_week": 11, "this_month": 25, "next_quarter": 85}.get(
        expiry_bucket, 4
    )
    bucket_labels = {
        "this_week": "近期到期（本周）",
        "next_week": "下周期到期",
        "this_month": "本月到期",
        "next_quarter": "季度到期",
    }
    target_opt = "put" if option_type.lower() == "put" else "call"
    # 优先从真实交易所实时抓取期权链合约（支持实时买卖盘报价、Delta、IV）
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    live_chain = await _kv_get_json(kv, f"market:latest:option_chain:{base_u}")
    if not isinstance(live_chain, list) or not live_chain:
        live_feed = importlib.import_module("alphalynx_engine.market_data.live_feed")
        live_chain = await live_feed.fetch_live_option_chain(
            exchange="okx", underlying=base_u
        )
        if live_chain:
            await _kv_set_json(kv, f"market:latest:option_chain:{base_u}", live_chain, 20)

    if isinstance(live_chain, list) and live_chain:
        filtered = [c for c in live_chain if str(c.get("option_type")).lower() == target_opt]
        # 按到期天数分组选出最贴近所选 bucket 的到期日
        expiries = sorted({int(c.get("dte_days") or 7) for c in filtered})
        if expiries:
            chosen_dte = min(expiries, key=lambda d: abs(d - bucket_days))
            bucket_contracts = [c for c in filtered if int(c.get("dte_days") or 0) == chosen_dte]
            live_spot = float(bucket_contracts[0].get("spot_price") or spot_px or 0)
            if live_spot > 0:
                spot_px = live_spot
            bucket_contracts.sort(key=lambda c: abs(float(c.get("strike") or 0) - spot_px))
            top_contracts = sorted(bucket_contracts[:7], key=lambda c: float(c.get("strike") or 0))
            contracts_out: list[dict[str, Any]] = []
            for c in top_contracts:
                strike = float(c["strike"])
                premium = float(c.get("mark_price") or c.get("ask") or 1.0)
                delta_abs = min(0.98, max(0.02, abs(float(c.get("delta") or 0.3))))
                if abs(strike - spot_px) / max(spot_px, 1e-6) < 0.015:
                    moneyness = "平值 ATM"
                elif (target_opt == "call" and strike < spot_px) or (
                    target_opt == "put" and strike > spot_px
                ):
                    moneyness = "价内 ITM"
                else:
                    moneyness = "虚值 OTM"
                breakeven = round(
                    strike + premium if target_opt == "call" else strike - premium, 2
                )
                contracts_out.append(
                    {
                        "symbol": str(c["symbol"]),
                        "inst_id": str(c.get("inst_id") or c["symbol"]),
                        "strike": strike,
                        "option_type": target_opt,
                        "moneyness": moneyness,
                        "est_delta": round(delta_abs, 2),
                        "iv": float(c.get("iv") or 0),
                        "implied_win_prob_pct": round((1.0 - delta_abs) * 100.0, 1),
                        "premium_usdt": round(premium, 2),
                        "bid_usdt": float(c.get("bid") or premium),
                        "ask_usdt": float(c.get("ask") or premium),
                        "breakeven_price": breakeven,
                        "dte_days": int(c.get("dte_days") or chosen_dte),
                        "expiry_label": f"{bucket_labels.get(expiry_bucket, '近期到期')} ({c.get('expiry_code')})",
                        "is_live": True,
                    }
                )
            if contracts_out:
                return success_response(
                    {
                        "underlying": base_u,
                        "spot_price": spot_px,
                        "expiry_bucket": expiry_bucket,
                        "expiry_label": contracts_out[0]["expiry_label"],
                        "contracts": contracts_out,
                    }
                )

    expiry_date_code = {
        "this_week": "261218",
        "next_week": "261225",
        "this_month": "270101",
        "next_quarter": "270326",
    }.get(expiry_bucket, "261218")

    step = 1000.0 if spot_px > 10000 else (50.0 if spot_px > 500 else 5.0)
    atm = round(spot_px / step) * step
    offsets = [-3, -2, -1, 0, 1, 2, 3]
    is_call = option_type.lower() != "put"
    contracts: list[dict[str, Any]] = []
    for k in offsets:
        strike = round(atm + k * step, 2)
        dist_pct = (strike - spot_px) / max(spot_px, 1e-6)
        raw_delta = max(0.08, min(0.92, 0.5 - dist_pct * 3.8)) if is_call else max(0.08, min(0.92, 0.5 + dist_pct * 3.8))
        # 权利金按内在价值 + 时间价值粗略估算，给新手清晰的成本参考
        intrinsic = max(0.0, (spot_px - strike) if is_call else (strike - spot_px))
        time_val = spot_px * 0.012 * ((bucket_days / 7.0) ** 0.5) * (1.0 - abs(dist_pct) * 2.5)
        premium = round(max(spot_px * 0.002, intrinsic + max(0.0, time_val)), 2)
        if k == 0:
            moneyness = "平值 ATM"
        elif (is_call and strike < spot_px) or (not is_call and strike > spot_px):
            moneyness = "价内 ITM"
        else:
            moneyness = "虚值 OTM"
        breakeven = round(strike + premium if is_call else strike - premium, 2)
        contracts.append(
            {
                "symbol": f"{base_u}-{expiry_date_code}-{int(strike)}-{'C' if is_call else 'P'}",
                "strike": strike,
                "option_type": "call" if is_call else "put",
                "moneyness": moneyness,
                "est_delta": round(raw_delta, 2),
                "implied_win_prob_pct": round((1.0 - raw_delta) * 100 if is_call else (1.0 - raw_delta) * 100, 1),
                "premium_usdt": premium,
                "breakeven_price": breakeven,
                "expiry_label": bucket_labels.get(expiry_bucket, "本周到期"),
            }
        )

    return success_response(
        {
            "underlying": base_u,
            "spot_price": spot_px,
            "expiry_bucket": expiry_bucket,
            "expiry_label": bucket_labels.get(expiry_bucket, "本周到期"),
            "contracts": contracts,
        }
    )
