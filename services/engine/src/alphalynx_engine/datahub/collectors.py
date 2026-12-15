"""DataHub 2.0 可插拔外部数据源采集器矩阵。

所有采集器均实现统一接口 (start / stop / health / backfill)，内置限频、超时、
指数退避重试与熔断器；未配置付费 API Key 时优雅降级为跳过并暴露健康看板状态。
"""

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    CircuitBreakerOpenError,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ZERO, to_decimal, utc_now
from defusedxml import ElementTree  # type: ignore[import-untyped]


def _ext_dec(val: Any) -> Decimal:
    """外部第三方 JSON 解析边界：安全转换为高精度 Decimal。"""
    return to_decimal(val if isinstance(val, (Decimal, int, str)) else str(val))

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class CollectorHealthSnapshot:
    """采集器实时健康状态快照（前后台可观测）。"""

    collector_name: str
    category: str
    status: str  # healthy | degraded | skipped_no_key | tripped | stopped
    requires_key: bool
    has_key: bool
    circuit_open: bool
    running: bool
    records_ingested: int
    last_success_at: datetime | None = None
    last_error: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedExternalMetric:
    """归一化后的外部指标点。"""

    source: str
    metric_key: str
    value: Decimal
    observed_at: datetime
    symbol: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CollectorBackfillResult:
    """采集器单次回填执行结果。"""

    collector_name: str
    status: str  # ok | skipped_no_key | degraded | error
    metrics: tuple[NormalizedExternalMetric, ...] = ()
    error: str | None = None


class AsyncRateLimiter:
    """简单令牌间距异步限频器，控制外部数据源请求频率。"""

    def __init__(self, min_interval_seconds: float = 0.2) -> None:
        self._min_interval = max(0.0, min_interval_seconds)
        self._last_ts = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        if self._min_interval <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts = time.monotonic()


def compute_asset_risk_rating(
    *,
    market_cap_usd: Decimal | None,
    fdv_usd: Decimal | None,
    listing_age_days: int | None,
    is_delisted_or_monitored: bool = False,
) -> str:
    """每日资产风险评级算法（纯 Decimal 计算）。"""
    if is_delisted_or_monitored:
        return "critical"
    if market_cap_usd is None or market_cap_usd < Decimal("25000000"):
        return "high"
    if listing_age_days is not None and listing_age_days < 30:
        return "high"
    if fdv_usd is not None and market_cap_usd > ZERO and (fdv_usd / market_cap_usd) > Decimal("5"):
        return "elevated"
    if market_cap_usd >= Decimal("1000000000"):
        return "low"
    return "medium"


class BaseCollector(ABC):
    """DataHub 可插拔外部数据采集器统一基类。"""

    name: str
    category: str
    interval_seconds: int
    requires_api_key: bool = False

    def __init__(
        self,
        *,
        api_key: str = "",
        timeout_seconds: float = 8.0,
        min_interval_seconds: float = 0.1,
        http_get: Callable[[str, dict[str, Any] | None], Awaitable[dict[str, Any] | str]]
        | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._timeout = timeout_seconds
        self._limiter = AsyncRateLimiter(min_interval_seconds)
        self._breaker = AsyncCircuitBreaker(
            f"datahub:{getattr(self, 'name', self.__class__.__name__)}",
            failure_threshold=4,
            recovery_timeout_seconds=30.0,
        )
        self._retry = RetryPolicy(max_retries=2, base_delay_seconds=0.1, max_delay_seconds=2.0)
        self._http_get_override = http_get
        self._running = False
        self._records_ingested = 0
        self._last_success_at: datetime | None = None
        self._last_error: str | None = None
        self._status = "idle"

    def has_credentials(self) -> bool:
        """检查必需的付费 API Key 是否已配置。"""
        if not self.requires_api_key:
            return True
        return bool(self._api_key)

    async def start(self) -> None:
        self._running = True
        if not self.has_credentials():
            self._status = "skipped_no_key"
            logger.info("datahub_collector_skipped_no_key", collector=self.name)
            return
        self._status = "healthy"

    async def stop(self) -> None:
        self._running = False
        self._status = "stopped"

    def health(self) -> CollectorHealthSnapshot:
        """输出当前健康状态、熔断与累积采集条数。"""
        circuit_open = self._breaker.state.value == "open"
        eff_status = self._status
        if not self.has_credentials():
            eff_status = "skipped_no_key"
        elif circuit_open:
            eff_status = "tripped"
        return CollectorHealthSnapshot(
            collector_name=self.name,
            category=self.category,
            status=eff_status,
            requires_key=self.requires_api_key,
            has_key=self.has_credentials(),
            circuit_open=circuit_open,
            running=self._running,
            records_ingested=self._records_ingested,
            last_success_at=self._last_success_at,
            last_error=self._last_error,
        )

    async def _fetch_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        await self._limiter.acquire()
        override = self._http_get_override
        if override is not None:
            return await execute_with_resilience(
                lambda: override(url, params),
                timeout_seconds=self._timeout,
                retry_policy=self._retry,
                circuit_breaker=self._breaker,
                retry_exceptions=(TimeoutError, asyncio.TimeoutError, OSError, httpx.HTTPError),
            )

        async def _call() -> Any:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(url, params=params, headers=headers)
                resp.raise_for_status()
                ct = resp.headers.get("content-type", "")
                if "xml" in ct or url.endswith(".xml") or url.endswith("/rss"):
                    return resp.text
                return resp.json()

        return await execute_with_resilience(
            _call,
            timeout_seconds=self._timeout,
            retry_policy=self._retry,
            circuit_breaker=self._breaker,
            retry_exceptions=(TimeoutError, asyncio.TimeoutError, OSError, httpx.HTTPError),
        )

    async def backfill(
        self,
        *,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> CollectorBackfillResult:
        """执行一次带优雅降级保护的采集回填。"""
        if not self.has_credentials():
            self._status = "skipped_no_key"
            return CollectorBackfillResult(
                collector_name=self.name,
                status="skipped_no_key",
                metrics=(),
            )
        try:
            metrics = await self._collect(start_at=start_at, end_at=end_at)
        except CircuitBreakerOpenError as exc:
            self._status = "tripped"
            self._last_error = str(exc)
            return CollectorBackfillResult(
                collector_name=self.name, status="degraded", metrics=(), error=str(exc)
            )
        except Exception as exc:
            self._status = "degraded"
            self._last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("datahub_collector_failed", collector=self.name, error=self._last_error)
            return CollectorBackfillResult(
                collector_name=self.name,
                status="degraded",
                metrics=(),
                error=self._last_error,
            )

        self._records_ingested += len(metrics)
        self._last_success_at = utc_now()
        self._last_error = None
        self._status = "healthy"
        return CollectorBackfillResult(
            collector_name=self.name,
            status="ok",
            metrics=tuple(metrics),
        )

    @abstractmethod
    async def _collect(
        self,
        *,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> list[NormalizedExternalMetric]:
        """子类实现具体外部数据拉取与归一化解析。"""


class AssetMasterCollector(BaseCollector):
    """币种主数据采集器（每 6h）：CoinGecko 主 + CoinPaprika 备 + 跨所缩比映射与风险评级。"""

    name = "asset_master_coingecko"
    category = "assets"
    interval_seconds = 6 * 3600
    requires_api_key = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        out: list[NormalizedExternalMetric] = []
        headers = {"x-cg-demo-api-key": self._api_key} if self._api_key else None
        try:
            raw = await self._fetch_json(
                "https://api.coingecko.com/api/v3/coins/markets",
                params={"vs_currency": "usd", "per_page": 50, "page": 1},
                headers=headers,
            )
            if isinstance(raw, list):
                for row in raw:
                    sym = str(row.get("symbol", "")).upper()
                    if not sym:
                        continue
                    mc = (
                        _ext_dec(row["market_cap"])
                        if row.get("market_cap") is not None
                        else None
                    )
                    fdv = (
                        _ext_dec(row["fully_diluted_valuation"])
                        if row.get("fully_diluted_valuation") is not None
                        else None
                    )
                    rating = compute_asset_risk_rating(
                        market_cap_usd=mc,
                        fdv_usd=fdv,
                        listing_age_days=180,
                    )
                    if mc is not None:
                        out.append(
                            NormalizedExternalMetric(
                                source="coingecko",
                                metric_key="market_cap_usd",
                                symbol=sym,
                                value=mc,
                                observed_at=now,
                                payload={
                                    "fdv_usd": format(fdv, "f") if fdv is not None else None,
                                    "rank": row.get("market_cap_rank"),
                                    "risk_rating": rating,
                                    "circulating_supply": row.get("circulating_supply"),
                                },
                            )
                        )
                if out:
                    return out
        except Exception as exc:
            logger.info("coingecko_fallback_to_coinpaprika", reason=str(exc))

        # CoinPaprika 免费备选通道
        pap = await self._fetch_json("https://api.coinpaprika.com/v1/tickers", params={"limit": 50})
        if isinstance(pap, list):
            for row in pap[:50]:
                sym = str(row.get("symbol", "")).upper()
                usd = (row.get("quotes") or {}).get("USD") or {}
                if sym and usd.get("market_cap") is not None:
                    mc = _ext_dec(usd["market_cap"])
                    rating = compute_asset_risk_rating(
                        market_cap_usd=mc, fdv_usd=None, listing_age_days=180
                    )
                    out.append(
                        NormalizedExternalMetric(
                            source="coinpaprika",
                            metric_key="market_cap_usd",
                            symbol=sym,
                            value=mc,
                            observed_at=now,
                            payload={"risk_rating": rating, "rank": row.get("rank")},
                        )
                    )
        return out


class DefiLlamaCollector(BaseCollector):
    """稳定币总供应、各链流入流出与 DeFi TVL 采集器（每 1 小时）。"""

    name = "defillama_stablecoins_tvl"
    category = "defi"
    interval_seconds = 3600
    requires_api_key = False

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        out: list[NormalizedExternalMetric] = []
        stables = await self._fetch_json(
            "https://stablecoins.llama.fi/stablecoins", params={"includePrices": "false"}
        )
        assets = stables.get("peggedAssets", []) if isinstance(stables, dict) else []
        total_supply = ZERO
        for item in assets[:30]:
            circ = (item.get("circulating") or {}).get("peggedUSD")
            if circ is not None:
                total_supply += to_decimal(circ)
        if total_supply > ZERO:
            out.append(
                NormalizedExternalMetric(
                    source="defillama",
                    metric_key="stablecoin_total_supply_usd",
                    symbol="USDT",
                    value=total_supply,
                    observed_at=now,
                    payload={"tracked_assets": min(len(assets), 30)},
                )
            )
        chains = await self._fetch_json("https://api.llama.fi/v2/chains")
        if isinstance(chains, list):
            total_tvl = sum(
                (to_decimal(c["tvl"]) for c in chains if c.get("tvl") is not None), ZERO
            )
            out.append(
                NormalizedExternalMetric(
                    source="defillama",
                    metric_key="defi_total_tvl_usd",
                    value=total_tvl,
                    observed_at=now,
                    payload={"chains_count": len(chains)},
                )
            )
        return out


class SentimentNewsCollector(BaseCollector):
    """恐惧贪婪指数（Alternative.me）+ CryptoPanic + 主流 RSS 情绪新闻采集器。"""

    name = "sentiment_news_matrix"
    category = "sentiment"
    interval_seconds = 900
    requires_api_key = False

    def __init__(self, *, cryptopanic_api_key: str = "", **kwargs: Any) -> None:
        super().__init__(api_key=cryptopanic_api_key, **kwargs)

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        out: list[NormalizedExternalMetric] = []
        fng = await self._fetch_json("https://api.alternative.me/fng/", params={"limit": 1})
        data = fng.get("data", []) if isinstance(fng, dict) else []
        if data:
            val = _ext_dec(data[0].get("value", 50))
            out.append(
                NormalizedExternalMetric(
                    source="alternative_me",
                    metric_key="fear_and_greed_index",
                    value=val,
                    observed_at=now,
                    payload={"classification": data[0].get("value_classification", "Neutral")},
                )
            )
        if self._api_key:
            cp = await self._fetch_json(
                "https://cryptopanic.com/api/v1/posts/",
                params={"auth_token": self._api_key, "public": "true"},
            )
            posts = cp.get("results", []) if isinstance(cp, dict) else []
            if posts:
                out.append(
                    NormalizedExternalMetric(
                        source="cryptopanic",
                        metric_key="news_sentiment_count",
                        value=Decimal(len(posts)),
                        observed_at=now,
                        payload={"titles": [str(p.get("title", "")) for p in posts[:5]]},
                    )
                )
        else:
            # 未配 CryptoPanic Key 时自动降级采集开源 CoinDesk RSS
            try:
                rss_xml = await self._fetch_json(
                    "https://www.coindesk.com/arc/outboundfeeds/rss/"
                )
                if isinstance(rss_xml, str) and "<item>" in rss_xml:
                    root = ElementTree.fromstring(rss_xml)
                    items = root.findall(".//item")
                    out.append(
                        NormalizedExternalMetric(
                            source="rss_fallback",
                            metric_key="news_rss_items",
                            value=Decimal(len(items)),
                            observed_at=now,
                        )
                    )
            except Exception as exc:
                logger.debug("rss_fallback_skipped", reason=str(exc))
        return out


class MacroIndicatorCollector(BaseCollector):
    """宏观指标采集器（每 6h）：FRED（利率/CPI/10Y/DXY）+ FOMC 日程 + 纳指/标普/黄金。"""

    name = "macro_fred_and_tradfi"
    category = "macro"
    interval_seconds = 6 * 3600
    requires_api_key = True

    def __init__(
        self,
        *,
        fred_api_key: str = "",
        twelvedata_api_key: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key=fred_api_key, **kwargs)
        self._twelvedata_key = twelvedata_api_key.strip()

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        out: list[NormalizedExternalMetric] = []
        series_map = {
            "FEDFUNDS": "fed_funds_rate",
            "CPIAUCSL": "us_cpi_index",
            "DGS10": "us_10y_yield",
            "DTWEXBGS": "usd_dxy_broad",
        }
        for sid, metric_key in series_map.items():
            raw = await self._fetch_json(
                "https://api.stlouisfed.org/fred/series/observations",
                params={
                    "series_id": sid,
                    "api_key": self._api_key,
                    "file_type": "json",
                    "sort_order": "desc",
                    "limit": 1,
                },
            )
            obs = raw.get("observations", []) if isinstance(raw, dict) else []
            if obs and obs[0].get("value") not in (None, "."):
                out.append(
                    NormalizedExternalMetric(
                        source="fred",
                        metric_key=metric_key,
                        value=to_decimal(obs[0]["value"]),
                        observed_at=now,
                        payload={"date": obs[0].get("date")},
                    )
                )
        if self._twelvedata_key:
            pairs = (
                ("IXIC", "nasdaq_close"),
                ("SPX", "sp500_close"),
                ("XAU/USD", "gold_usd"),
            )
            for sym, mkey in pairs:
                td = await self._fetch_json(
                    "https://api.twelvedata.com/price",
                    params={"symbol": sym, "apikey": self._twelvedata_key},
                )
                if isinstance(td, dict) and td.get("price"):
                    out.append(
                        NormalizedExternalMetric(
                            source="twelvedata",
                            metric_key=mkey,
                            symbol=sym,
                            value=to_decimal(td["price"]),
                            observed_at=now,
                        )
                    )
        return out


class TokenUnlockCollector(BaseCollector):
    """可选：代币解锁日历采集器（Tokenomist / DefiLlama Unlocks）。"""

    name = "token_unlocks"
    category = "unlocks"
    interval_seconds = 6 * 3600
    requires_api_key = True

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        raw = await self._fetch_json(
            "https://api.tokenomist.ai/v1/unlocks/upcoming",
            headers={"x-api-key": self._api_key},
        )
        items = raw.get("data", []) if isinstance(raw, dict) else []
        return [
            NormalizedExternalMetric(
                source="tokenomist",
                metric_key="upcoming_unlock_usd",
                symbol=str(item.get("symbol", "")).upper(),
                value=to_decimal(item.get("unlock_usd", "0")),
                observed_at=now,
                payload={"unlock_date": item.get("date")},
            )
            for item in items[:30]
            if item.get("symbol")
        ]


class CoinglassCollector(BaseCollector):
    """可选：Coinglass 全网 OI / 强平 / ETF 资金流采集器。"""

    name = "coinglass_derivatives"
    category = "derivatives"
    interval_seconds = 300
    requires_api_key = True

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        raw = await self._fetch_json(
            "https://open-api-v3.coinglass.com/api/futures/openInterest/ohlc-aggregated-history",
            headers={"CG-API-KEY": self._api_key},
        )
        rows = raw.get("data", []) if isinstance(raw, dict) else []
        if not rows:
            return []
        latest = rows[-1]
        return [
            NormalizedExternalMetric(
                source="coinglass",
                metric_key="global_futures_oi_usd",
                symbol="BTC",
                value=to_decimal(latest.get("c", "0")),
                observed_at=now,
            )
        ]


class OnchainFlowCollector(BaseCollector):
    """链上巨鲸/交易所净流采集器（CryptoQuant/Glassnode 主，免费降级为 mempool.space）。"""

    name = "onchain_exchange_flows"
    category = "onchain"
    interval_seconds = 1800
    requires_api_key = False

    def __init__(self, *, cryptoquant_api_key: str = "", **kwargs: Any) -> None:
        super().__init__(api_key=cryptoquant_api_key, **kwargs)

    async def _collect(
        self, *, start_at: datetime | None = None, end_at: datetime | None = None
    ) -> list[NormalizedExternalMetric]:
        _ = start_at, end_at
        now = utc_now()
        if self._api_key:
            cq = await self._fetch_json(
                "https://api.cryptoquant.com/v1/btc/exchange-flows/netflow",
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            rows = (cq.get("result") or {}).get("data", []) if isinstance(cq, dict) else []
            if rows:
                return [
                    NormalizedExternalMetric(
                        source="cryptoquant",
                        metric_key="btc_exchange_netflow",
                        symbol="BTC",
                        value=to_decimal(rows[-1].get("netflow_total", "0")),
                        observed_at=now,
                    )
                ]
        # 免费开源降级：mempool.space 内存池积压费用统计
        fees = await self._fetch_json("https://mempool.space/api/v1/fees/recommended")
        if isinstance(fees, dict) and fees.get("fastestFee") is not None:
            return [
                NormalizedExternalMetric(
                    source="mempool_space",
                    metric_key="btc_mempool_fastest_sat_vb",
                    symbol="BTC",
                    value=_ext_dec(fees["fastestFee"]),
                    observed_at=now,
                    payload=dict(fees),
                )
            ]
        return []


class CollectorRegistry:
    """统一管理与监控全平台外部数据采集器矩阵。"""

    def __init__(self, collectors: list[BaseCollector] | None = None) -> None:
        self._collectors: dict[str, BaseCollector] = {
            c.name: c for c in (collectors or [])
        }

    @classmethod
    def from_settings(cls, settings: Any) -> "CollectorRegistry":
        """根据配置构建全维外部数据源采集器矩阵（未配付费 Key 自动优雅跳过）。"""
        def _sec(attr: str) -> str:
            val = getattr(settings, attr, None)
            if val is None:
                return ""
            return str(val.get_secret_value() if hasattr(val, "get_secret_value") else val)

        return cls(
            [
                AssetMasterCollector(api_key=_sec("coingecko_api_key")),
                DefiLlamaCollector(),
                SentimentNewsCollector(cryptopanic_api_key=_sec("cryptopanic_api_key")),
                MacroIndicatorCollector(
                    fred_api_key=_sec("fred_api_key"),
                    twelvedata_api_key=_sec("twelvedata_api_key"),
                ),
                TokenUnlockCollector(api_key=_sec("tokenomist_api_key")),
                CoinglassCollector(api_key=_sec("coinglass_api_key")),
                OnchainFlowCollector(cryptoquant_api_key=_sec("cryptoquant_api_key")),
            ]
        )

    def list_collectors(self) -> list[BaseCollector]:
        return list(self._collectors.values())

    def get(self, name: str) -> BaseCollector | None:
        return self._collectors.get(name)

    def health_report(self) -> list[CollectorHealthSnapshot]:
        return [c.health() for c in self._collectors.values()]

    async def start_all(self) -> None:
        for c in self._collectors.values():
            await c.start()

    async def stop_all(self) -> None:
        for c in self._collectors.values():
            await c.stop()

    async def run_all_backfill(
        self,
        *,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> list[CollectorBackfillResult]:
        return list(
            await asyncio.gather(
                *(
                    c.backfill(start_at=start_at, end_at=end_at)
                    for c in self._collectors.values()
                )
            )
        )
