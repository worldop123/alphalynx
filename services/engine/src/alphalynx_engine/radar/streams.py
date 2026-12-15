"""Lynx Radar L1 广扫（100% 全市场聚合流/分片流）与 L2 深扫动态订阅管理。"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import ExchangeId, MarketType
from alphalynx_shared.types import ZERO

from alphalynx_engine.radar.models import L1TickerSnapshot, RadarOpportunityReport


@dataclass(frozen=True, slots=True)
class ExchangeStreamSpec:
    """各交易所 WebSocket 行情流能力与分片约束定义（严格依据官方最新文档）。"""

    exchange: ExchangeId
    market_type: MarketType
    ws_url: str
    supports_all_market_aggregate: bool
    aggregate_streams: tuple[str, ...]
    max_subscriptions_per_conn: int
    rest_tickers_url: str = ""


# 严格参照官方最新文档定义的一级全市场推送流与分片连接约束
EXCHANGE_STREAM_SPECS: dict[tuple[ExchangeId, MarketType], ExchangeStreamSpec] = {
    (ExchangeId.BINANCE, MarketType.SPOT): ExchangeStreamSpec(
        exchange=ExchangeId.BINANCE,
        market_type=MarketType.SPOT,
        ws_url="wss://stream.binance.com:9443/stream?streams=!miniTicker@arr",
        supports_all_market_aggregate=True,
        aggregate_streams=("!miniTicker@arr",),
        max_subscriptions_per_conn=1024,
        rest_tickers_url="https://api.binance.com/api/v3/ticker/24hr",
    ),
    (ExchangeId.BINANCE, MarketType.LINEAR_PERP): ExchangeStreamSpec(
        exchange=ExchangeId.BINANCE,
        market_type=MarketType.LINEAR_PERP,
        ws_url=(
            "wss://fstream.binance.com/market/stream"
            "?streams=!miniTicker@arr/!markPrice@arr@1s/!forceOrder@arr"
        ),
        supports_all_market_aggregate=True,
        aggregate_streams=("!miniTicker@arr", "!markPrice@arr@1s", "!forceOrder@arr"),
        max_subscriptions_per_conn=200,
        rest_tickers_url="https://fapi.binance.com/fapi/v1/ticker/24hr",
    ),
    (ExchangeId.BINANCE, MarketType.INVERSE_PERP): ExchangeStreamSpec(
        exchange=ExchangeId.BINANCE,
        market_type=MarketType.INVERSE_PERP,
        ws_url=(
            "wss://dstream.binance.com/stream"
            "?streams=!miniTicker@arr/!markPrice@arr@1s/!forceOrder@arr"
        ),
        supports_all_market_aggregate=True,
        aggregate_streams=("!miniTicker@arr", "!markPrice@arr@1s", "!forceOrder@arr"),
        max_subscriptions_per_conn=200,
        rest_tickers_url="https://dapi.binance.com/dapi/v1/ticker/24hr",
    ),
    (ExchangeId.OKX, MarketType.SPOT): ExchangeStreamSpec(
        exchange=ExchangeId.OKX,
        market_type=MarketType.SPOT,
        ws_url="wss://ws.okx.com:443/ws/v5/public",
        supports_all_market_aggregate=False,
        aggregate_streams=(),
        max_subscriptions_per_conn=240,
        rest_tickers_url="https://www.okx.com/api/v5/market/tickers?instType=SPOT",
    ),
    (ExchangeId.OKX, MarketType.LINEAR_PERP): ExchangeStreamSpec(
        exchange=ExchangeId.OKX,
        market_type=MarketType.LINEAR_PERP,
        ws_url="wss://ws.okx.com:443/ws/v5/public",
        supports_all_market_aggregate=False,
        aggregate_streams=("liquidation-orders:SWAP",),
        max_subscriptions_per_conn=240,
        rest_tickers_url="https://www.okx.com/api/v5/market/tickers?instType=SWAP",
    ),
    (ExchangeId.BYBIT, MarketType.LINEAR_PERP): ExchangeStreamSpec(
        exchange=ExchangeId.BYBIT,
        market_type=MarketType.LINEAR_PERP,
        ws_url="wss://stream.bybit.com/v5/public/linear",
        supports_all_market_aggregate=False,
        aggregate_streams=("allLiquidation",),
        max_subscriptions_per_conn=100,
        rest_tickers_url="https://api.bybit.com/v5/market/tickers?category=linear",
    ),
    (ExchangeId.BITGET, MarketType.LINEAR_PERP): ExchangeStreamSpec(
        exchange=ExchangeId.BITGET,
        market_type=MarketType.LINEAR_PERP,
        ws_url="wss://ws.bitget.com/v2/ws/public",
        supports_all_market_aggregate=False,
        aggregate_streams=(),
        max_subscriptions_per_conn=100,
    ),
    (ExchangeId.GATE, MarketType.LINEAR_PERP): ExchangeStreamSpec(
        exchange=ExchangeId.GATE,
        market_type=MarketType.LINEAR_PERP,
        ws_url="wss://fx-ws.gateio.ws/v4/ws/usdt",
        supports_all_market_aggregate=False,
        aggregate_streams=(),
        max_subscriptions_per_conn=100,
    ),
}


@dataclass(frozen=True, slots=True)
class StreamSubscriptionShard:
    """单个 WebSocket 连接分片订阅计划。"""

    shard_id: str
    exchange: ExchangeId
    market_type: MarketType
    ws_url: str
    mode: str  # "all_market_aggregate" | "sharded_tickers"
    streams_or_symbols: tuple[str, ...]


class L1StreamManager:
    """L1 广扫连接分片规划器与全市场原始消息解析器。"""

    def __init__(self, *, default_shard_limit: int = 120) -> None:
        self._default_shard_limit = max(1, default_shard_limit)
        self._universe: dict[tuple[ExchangeId, MarketType], set[str]] = {}
        self._new_listing_symbols: set[tuple[ExchangeId, str]] = set()
        self._liquidation_1h: dict[tuple[ExchangeId, str], Decimal] = {}
        self._funding_rates: dict[tuple[ExchangeId, str], tuple[Decimal, Decimal]] = {}

    @property
    def total_subscribed_symbols(self) -> int:
        return sum(len(syms) for syms in self._universe.values())

    def sync_markets(
        self,
        markets: list[tuple[ExchangeId, MarketType, str]],
    ) -> list[StreamSubscriptionShard]:
        """按交易所与市场类型装载全量交易对并生成 100% 覆盖订阅分片计划。"""
        self._universe.clear()
        for ex, mt, sym in markets:
            self._universe.setdefault((ex, mt), set()).add(sym)
        return self.build_subscription_plan()

    def on_symbol_diff(
        self,
        *,
        event_type: str,
        exchange: ExchangeId,
        market_type: MarketType,
        symbol: str,
    ) -> list[StreamSubscriptionShard]:
        """响应新币上线 / 下架 diff 事件，实时增减订阅集合并更新分片计划。"""
        bucket = self._universe.setdefault((exchange, market_type), set())
        if event_type == "new_listing":
            bucket.add(symbol)
            self._new_listing_symbols.add((exchange, symbol))
        elif event_type == "delisted":
            bucket.discard(symbol)
            self._new_listing_symbols.discard((exchange, symbol))
        return self.build_subscription_plan()

    def build_subscription_plan(self) -> list[StreamSubscriptionShard]:
        """优先输出官方聚合推送流；无全市场聚合流的交易所按连接上限分片。"""
        shards: list[StreamSubscriptionShard] = []
        for (ex, mt), syms in sorted(
            self._universe.items(), key=lambda kv: (kv[0][0].value, kv[0][1].value)
        ):
            sorted_syms = sorted(syms)
            if not sorted_syms:
                continue
            spec = EXCHANGE_STREAM_SPECS.get((ex, mt))
            if spec is not None and spec.supports_all_market_aggregate:
                shards.append(
                    StreamSubscriptionShard(
                        shard_id=f"{ex.value}:{mt.value}:agg-0",
                        exchange=ex,
                        market_type=mt,
                        ws_url=spec.ws_url,
                        mode="all_market_aggregate",
                        streams_or_symbols=spec.aggregate_streams,
                    )
                )
                continue

            limit = spec.max_subscriptions_per_conn if spec else self._default_shard_limit
            ws_url = spec.ws_url if spec else f"ccxt://{ex.value}/{mt.value}"
            for idx in range(0, len(sorted_syms), limit):
                chunk = tuple(sorted_syms[idx : idx + limit])
                extra = spec.aggregate_streams if (spec and idx == 0) else ()
                shards.append(
                    StreamSubscriptionShard(
                        shard_id=f"{ex.value}:{mt.value}:shard-{idx // limit}",
                        exchange=ex,
                        market_type=mt,
                        ws_url=ws_url,
                        mode="sharded_tickers",
                        streams_or_symbols=extra + chunk,
                    )
                )
        return shards

    def parse_binance_mini_ticker_arr(
        self,
        payload: list[dict[str, Any]],
        *,
        market_type: MarketType = MarketType.LINEAR_PERP,
    ) -> list[L1TickerSnapshot]:
        """解析币安全市场 `!miniTicker@arr` 推送数组为标准 L1TickerSnapshot。"""
        out: list[L1TickerSnapshot] = []
        for row in payload:
            raw_sym = str(row.get("s") or "")
            if not raw_sym:
                continue
            sym = self._normalize_binance_symbol(raw_sym, market_type)
            close_px = Decimal(str(row.get("c", "0")))
            open_px = Decimal(str(row.get("o", "0")))
            chg_pct = ((close_px - open_px) / open_px * Decimal("100")) if open_px > ZERO else ZERO
            vol_q = Decimal(str(row.get("q", "0")))
            fr, mark = self._funding_rates.get((ExchangeId.BINANCE, sym), (ZERO, close_px))
            liq = self._liquidation_1h.get((ExchangeId.BINANCE, sym), ZERO)
            out.append(
                L1TickerSnapshot(
                    exchange=ExchangeId.BINANCE,
                    market_type=market_type,
                    symbol=sym,
                    last_price=close_px,
                    bid_price=close_px,
                    ask_price=close_px,
                    volume_24h_usdt=vol_q,
                    price_change_pct_24h=chg_pct,
                    funding_rate=fr,
                    liquidation_1h_usdt=liq,
                    mark_price=mark,
                    is_new_listing=(ExchangeId.BINANCE, sym) in self._new_listing_symbols,
                    event_ts_ms=int(row.get("E", 0)),
                    bar_high=Decimal(str(row.get("h", close_px))),
                    bar_low=Decimal(str(row.get("l", close_px))),
                )
            )
        return out

    def ingest_binance_mark_price_arr(
        self,
        payload: list[dict[str, Any]],
        *,
        market_type: MarketType = MarketType.LINEAR_PERP,
    ) -> None:
        """缓存币安全市场 `!markPrice@arr@1s` 标记价格与资金费率。"""
        for row in payload:
            raw_sym = str(row.get("s") or "")
            if not raw_sym:
                continue
            sym = self._normalize_binance_symbol(raw_sym, market_type)
            fr = Decimal(str(row.get("r", "0")))
            mark = Decimal(str(row.get("p", "0")))
            self._funding_rates[(ExchangeId.BINANCE, sym)] = (fr, mark)

    def ingest_binance_force_order_arr(
        self,
        payload: list[dict[str, Any]] | dict[str, Any],
        *,
        market_type: MarketType = MarketType.LINEAR_PERP,
    ) -> None:
        """累计币安全市场 `!forceOrder@arr` 强平金额。"""
        items = payload if isinstance(payload, list) else [payload]
        for row in items:
            order = row.get("o", row)
            raw_sym = str(order.get("s") or "")
            if not raw_sym:
                continue
            sym = self._normalize_binance_symbol(raw_sym, market_type)
            notional = Decimal(str(order.get("p", "0"))) * Decimal(str(order.get("q", "0")))
            key = (ExchangeId.BINANCE, sym)
            self._liquidation_1h[key] = self._liquidation_1h.get(key, ZERO) + notional

    def parse_okx_tickers(
        self,
        payload: dict[str, Any],
        *,
        market_type: MarketType = MarketType.SPOT,
    ) -> list[L1TickerSnapshot]:
        """解析 OKX `tickers` WS 推送消息或 REST `/api/v5/market/tickers` 响应。"""
        out: list[L1TickerSnapshot] = []
        for row in payload.get("data", []):
            inst_id = str(row.get("instId") or "")
            if not inst_id:
                continue
            sym = self._normalize_okx_inst_id(inst_id)
            last = Decimal(str(row.get("last") or "0"))
            bid = Decimal(str(row.get("bidPx") or last))
            ask = Decimal(str(row.get("askPx") or last))
            open24 = Decimal(str(row.get("open24h") or "0"))
            chg = ((last - open24) / open24 * Decimal("100")) if open24 > ZERO else ZERO
            vol_ccy = Decimal(str(row.get("volCcy24h") or row.get("vol24h") or "0"))
            vol_usdt = (
                vol_ccy * last if "-SWAP" in inst_id and market_type != MarketType.SPOT else vol_ccy
            )
            fr, mark = self._funding_rates.get((ExchangeId.OKX, sym), (ZERO, last))
            liq = self._liquidation_1h.get((ExchangeId.OKX, sym), ZERO)
            out.append(
                L1TickerSnapshot(
                    exchange=ExchangeId.OKX,
                    market_type=market_type,
                    symbol=sym,
                    last_price=last,
                    bid_price=bid,
                    ask_price=ask,
                    volume_24h_usdt=vol_usdt,
                    price_change_pct_24h=chg,
                    funding_rate=fr,
                    liquidation_1h_usdt=liq,
                    mark_price=mark,
                    is_new_listing=(ExchangeId.OKX, sym) in self._new_listing_symbols,
                    event_ts_ms=int(row.get("ts") or 0),
                )
            )
        return out

    @staticmethod
    def _normalize_binance_symbol(raw_sym: str, market_type: MarketType) -> str:
        if "/" in raw_sym:
            return raw_sym
        for quote in ("USDT", "USDC", "FDUSD", "BTC", "ETH"):
            if raw_sym.endswith(quote) and len(raw_sym) > len(quote):
                base = raw_sym[: -len(quote)]
                if market_type == MarketType.LINEAR_PERP:
                    return f"{base}/{quote}:{quote}"
                return f"{base}/{quote}"
        return raw_sym

    @staticmethod
    def _normalize_okx_inst_id(inst_id: str) -> str:
        parts = inst_id.split("-")
        if len(parts) >= 2:
            base, quote = parts[0], parts[1]
            if inst_id.endswith("-SWAP"):
                return f"{base}/{quote}:{quote}"
            return f"{base}/{quote}"
        return inst_id


@dataclass(frozen=True, slots=True)
class L2Target:
    """L2 深扫目标（订单簿 + 逐笔成交 + 持仓量）。"""

    exchange: ExchangeId
    market_type: MarketType
    symbol: str
    channels: tuple[str, ...] = ("orderbook", "trades", "open_interest")


@dataclass(frozen=True, slots=True)
class L2SubscriptionDiff:
    """L2 动态增减订阅差异（带滞后保护防止频繁切换）。"""

    active: tuple[L2Target, ...]
    subscribe_add: tuple[L2Target, ...]
    unsubscribe_remove: tuple[L2Target, ...]


@dataclass(slots=True)
class _HeldSubscription:
    target: L2Target
    subscribed_at_ms: int


class L2SubscriptionManager:
    """L2 深扫动态订阅管理器（每所 Top-N 候选 + 全部机器人持仓币，带排名与时间双重滞后）。"""

    def __init__(
        self,
        *,
        top_n_per_exchange: int = 50,
        hysteresis_rank_buffer: int = 10,
        min_hold_ms: int = 180_000,
    ) -> None:
        self._top_n = max(1, top_n_per_exchange)
        self._buffer = max(0, hysteresis_rank_buffer)
        self._min_hold_ms = max(0, min_hold_ms)
        self._held: dict[tuple[ExchangeId, str], _HeldSubscription] = {}

    def reconcile(
        self,
        *,
        reports: list[RadarOpportunityReport],
        active_bot_symbols: set[str] | None = None,
        now_ms: int = 0,
    ) -> L2SubscriptionDiff:
        """计算当前应当保持、新增和取消的 L2 订阅清单（带排名缓冲与最短驻留滞后）。"""
        bot_syms = active_bot_symbols or set()

        # 按交易所分别排序计算候选名次
        by_ex: dict[ExchangeId, list[RadarOpportunityReport]] = {}
        for rep in reports:
            by_ex.setdefault(rep.exchange, []).append(rep)

        desired: dict[tuple[ExchangeId, str], L2Target] = {}
        rank_map: dict[tuple[ExchangeId, str], int] = {}

        for ex, ex_reports in by_ex.items():
            ranked = sorted(ex_reports, key=lambda r: r.score, reverse=True)
            for idx, rep in enumerate(ranked, start=1):
                key = (ex, rep.symbol)
                rank_map[key] = idx
                if idx <= self._top_n or rep.symbol in bot_syms:
                    desired[key] = L2Target(
                        exchange=ex,
                        market_type=rep.market_type,
                        symbol=rep.symbol,
                    )

        # 确保未出现在 L1 榜单的活跃机器人标的也能强制订阅 L2
        for bot_sym in sorted(bot_syms):
            if not any(sym == bot_sym for _, sym in desired):
                ex = ExchangeId.OKX
                desired[(ex, bot_sym)] = L2Target(
                    exchange=ex,
                    market_type=MarketType.LINEAR_PERP,
                    symbol=bot_sym,
                )

        to_add: list[L2Target] = []
        to_remove: list[L2Target] = []
        next_held: dict[tuple[ExchangeId, str], _HeldSubscription] = {}

        # 检查当前已持有的订阅是否触发退订（仅当跌出 Top-N+buffer 且已满最短驻留期且非机器人持仓）
        for key, prev in self._held.items():
            if key in desired:
                next_held[key] = prev
                continue
            rank = rank_map.get(key)
            within_buffer = rank is not None and rank <= (self._top_n + self._buffer)
            within_hold = now_ms > 0 and (now_ms - prev.subscribed_at_ms) < self._min_hold_ms
            if within_buffer or within_hold or key[1] in bot_syms:
                next_held[key] = prev
            else:
                to_remove.append(prev.target)

        for key, target in desired.items():
            if key not in next_held:
                next_held[key] = _HeldSubscription(target=target, subscribed_at_ms=now_ms)
                to_add.append(target)

        self._held = next_held
        active = tuple(
            entry.target
            for entry in sorted(
                next_held.values(), key=lambda e: (e.target.exchange.value, e.target.symbol)
            )
        )
        return L2SubscriptionDiff(
            active=active,
            subscribe_add=tuple(to_add),
            unsubscribe_remove=tuple(to_remove),
        )
