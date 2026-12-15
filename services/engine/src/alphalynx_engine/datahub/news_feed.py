"""全网加密货币 + 股票/宏观动荡新闻实时采集、严格去重、情绪打分与交易风控转换器。

数据源矩阵（并发拉取 + 断路器优雅降级 + 多维度去重）：
1. Finnhub（通用财经/美股新闻 + 加密新闻）
2. Alpha Vantage NEWS_SENTIMENT（区块链/宏观经济/金融市场情绪）
3. Polygon.io Reference News（美股及数字资产关联资讯）
4. CryptoPanic（若已配置 Key）
5. 免费韧性 RSS 降级源（CoinDesk / Cointelegraph / MarketWatch）+ Alternative.me 恐惧贪婪指数
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import utc_now
from defusedxml import ElementTree  # type: ignore[import-untyped]

logger = get_logger(__name__)

_BULL_KW = (
    "etf",
    "approval",
    "inflow",
    "surge",
    "rally",
    "rate cut",
    "dovish",
    "adoption",
    "partnership",
    "bullish",
    "record high",
    "breakout",
    "stimulus",
    "easing",
)
_BEAR_KW = (
    "hack",
    "exploit",
    "lawsuit",
    "sec ",
    "crash",
    "ban",
    "delist",
    "bankrupt",
    "bearish",
    "liquidation",
    "rate hike",
    "hawkish",
    "inflation hot",
    "recession",
    "tariff",
    "default",
    "outage",
    "sanction",
)
_TURBULENCE_KW = (
    "fomc",
    "fed",
    "cpi",
    "ppi",
    "nonfarm",
    "payroll",
    "powell",
    "tariff",
    "war",
    "conflict",
    "hack",
    "exploit",
    "sec",
    "emergency",
    "bank",
    "liquidity",
    "liquidation",
    "volatility",
    "vix",
    "crash",
    "plunge",
    "halt",
    "delist",
    "treasury",
    "yield",
    "nvidia",
    "nasdaq",
    "s&p",
)
_EQUITY_MACRO_KW = (
    "fed",
    "fomc",
    "cpi",
    "nasdaq",
    "s&p",
    "spy",
    "qqq",
    "dow",
    "treasury",
    "yield",
    "stock",
    "equity",
    "nvidia",
    "nvda",
    "apple",
    "tesla",
    "tariff",
    "gdp",
    "payroll",
    "inflation",
    "dollar",
    "dxy",
)
_REG_BLACKSWAN_KW = (
    "hack",
    "exploit",
    "bankrupt",
    "insolvent",
    "sec ",
    "cftc",
    "doj",
    "sanction",
    "delist",
    "emergency",
    "freeze",
    "depeg",
)
_ASSET_TICKERS = (
    "BTC",
    "ETH",
    "SOL",
    "BNB",
    "XRP",
    "DOGE",
    "ADA",
    "AVAX",
    "LINK",
    "SUI",
    "ARB",
    "OP",
    "USDT",
    "USDC",
    "SPY",
    "QQQ",
    "NVDA",
    "TSLA",
    "DXY",
    "FED",
)
_TOKEN_RE = re.compile(r"[a-z0-9\u4e00-\u9fff]+")


@dataclass(frozen=True, slots=True)
class MarketNewsItem:
    """去重与打分后的单条加密/美股/宏观动荡新闻。"""

    id: str
    title: str
    source: str
    category: str  # crypto | equity_macro | regulation_black_swan
    url: str
    published_at: str
    sentiment_score: float  # [-1.0, +1.0]
    turbulence_score: float  # [0.0, 1.0]
    impact_level: str  # high | medium | low
    symbols: tuple[str, ...] = ()
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "symbols": list(self.symbols),
        }


@dataclass(frozen=True, slots=True)
class MarketNewsSnapshot:
    """全市场多源去重新闻快照（直接供 AI 交易员与托管机器人消费）。"""

    updated_at: str
    fear_greed_value: int
    fear_greed_label: str
    total_raw_fetched: int
    total_deduped: int
    sources_active: tuple[str, ...]
    avg_sentiment_score: float
    max_turbulence_score: float
    turbulence_regime: str  # calm | elevated | turbulence_alert
    recommended_risk_multiplier: float  # [0.35, 1.15]
    halt_new_longs: bool
    ai_context_summary: str
    items: tuple[MarketNewsItem, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "updated_at": self.updated_at,
            "fear_greed_value": self.fear_greed_value,
            "fear_greed_label": self.fear_greed_label,
            "total_raw_fetched": self.total_raw_fetched,
            "total_deduped": self.total_deduped,
            "sources_active": list(self.sources_active),
            "avg_sentiment_score": self.avg_sentiment_score,
            "max_turbulence_score": self.max_turbulence_score,
            "turbulence_regime": self.turbulence_regime,
            "recommended_risk_multiplier": self.recommended_risk_multiplier,
            "halt_new_longs": self.halt_new_longs,
            "ai_context_summary": self.ai_context_summary,
            "items": [i.to_dict() for i in self.items],
        }


def _canonical_url(raw_url: str) -> str:
    raw = raw_url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = parsed.netloc.lower().lstrip("www.")
    path = parsed.path.rstrip("/")
    return f"{host}{path}"


def _title_tokens(title: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(title.lower()) if len(t) >= 2}


def _is_duplicate_item(
    candidate_title: str,
    candidate_url: str,
    seen_urls: set[str],
    seen_fingerprints: set[str],
    seen_token_sets: list[set[str]],
) -> bool:
    c_url = _canonical_url(candidate_url)
    if c_url and c_url in seen_urls:
        return True
    norm = " ".join(sorted(_title_tokens(candidate_title)))
    fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]
    if fp in seen_fingerprints:
        return True
    toks = _title_tokens(candidate_title)
    if len(toks) >= 4:
        for prev in seen_token_sets:
            union_sz = len(toks | prev)
            if union_sz > 0 and (len(toks & prev) / union_sz) >= 0.65:
                return True
    if c_url:
        seen_urls.add(c_url)
    seen_fingerprints.add(fp)
    if toks:
        seen_token_sets.append(toks)
    return False


def _score_and_classify_news(
    title: str,
    summary: str = "",
    hint_sentiment: float | None = None,
) -> tuple[str, float, float, str, tuple[str, ...]]:
    text = f"{title} {summary}".lower()
    bull_hits = sum(1 for kw in _BULL_KW if kw in text)
    bear_hits = sum(1 for kw in _BEAR_KW if kw in text)
    turb_hits = sum(1 for kw in _TURBULENCE_KW if kw in text)

    kw_sent = 0.0
    if bull_hits or bear_hits:
        kw_sent = max(-1.0, min(1.0, (bull_hits - bear_hits) * 0.32))
    if hint_sentiment is not None:
        sent = round(max(-1.0, min(1.0, (0.65 * hint_sentiment) + (0.35 * kw_sent))), 3)
    else:
        sent = round(kw_sent, 3)

    turb = min(1.0, round((turb_hits * 0.22) + (abs(sent) * 0.35 if sent < 0 else abs(sent) * 0.15), 3))
    if any(kw in text for kw in _REG_BLACKSWAN_KW):
        category = "regulation_black_swan"
        turb = max(turb, 0.72)
    elif any(kw in text for kw in _EQUITY_MACRO_KW):
        category = "equity_macro"
    else:
        category = "crypto"

    impact = "high" if turb >= 0.60 or abs(sent) >= 0.55 else ("medium" if turb >= 0.30 else "low")
    upper_text = f"{title} {summary}".upper()
    syms = tuple(t for t in _ASSET_TICKERS if re.search(rf"\b{re.escape(t)}\b", upper_text))[:5]
    return category, sent, turb, impact, syms


class MarketNewsAggregator:
    """多源加密 + 股市 + 宏观突发新闻采集、去重与风控转换器。"""

    def __init__(
        self,
        *,
        finnhub_api_key: str = "",
        alphavantage_api_key: str = "",
        polygon_api_key: str = "",
        cryptopanic_api_key: str = "",
        timeout_seconds: float = 8.0,
    ) -> None:
        self._finnhub_key = finnhub_api_key.strip()
        self._av_key = alphavantage_api_key.strip()
        self._polygon_key = polygon_api_key.strip()
        self._cp_key = cryptopanic_api_key.strip()
        self._timeout = timeout_seconds

    @classmethod
    def from_settings(cls, settings: Any) -> "MarketNewsAggregator":
        def _sec(attr: str) -> str:
            val = getattr(settings, attr, None)
            if val is None:
                return ""
            return str(val.get_secret_value() if hasattr(val, "get_secret_value") else val).strip()

        return cls(
            finnhub_api_key=_sec("finnhub_api_key"),
            alphavantage_api_key=_sec("alphavantage_api_key"),
            polygon_api_key=_sec("polygon_api_key"),
            cryptopanic_api_key=_sec("cryptopanic_api_key"),
        )

    async def collect_snapshot(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        max_items: int = 30,
    ) -> MarketNewsSnapshot:
        """并发拉取全网新闻与恐慌贪婪指数，执行去重、情绪打分并输出风控/AI 摘要。"""
        own_client = http_client is None
        cli = http_client or httpx.AsyncClient(timeout=self._timeout)
        raw_records: list[dict[str, Any]] = []
        sources_active: list[str] = []
        fng_val, fng_label = 50, "Neutral"

        async def _safe_get_json(url: str, params: dict[str, Any] | None = None) -> Any:
            try:
                r = await cli.get(url, params=params)
                if r.status_code == 200:
                    return r.json()
            except Exception as exc:
                logger.debug("news_source_fetch_skipped", url=url, error=str(exc))
            return None

        async def _safe_get_rss(url: str, source_label: str) -> list[dict[str, Any]]:
            items_out: list[dict[str, Any]] = []
            try:
                r = await cli.get(url, headers={"User-Agent": "AlphaLynxNewsBot/1.0"})
                if r.status_code != 200 or "<item" not in r.text:
                    return items_out
                root = ElementTree.fromstring(r.text)
                for node in root.findall(".//item")[:10]:
                    title = (node.findtext("title") or "").strip()
                    link = (node.findtext("link") or "").strip()
                    pub = (node.findtext("pubDate") or "").strip()
                    desc = re.sub(r"<[^>]+>", "", (node.findtext("description") or "")).strip()
                    if title:
                        items_out.append(
                            {
                                "title": title,
                                "url": link,
                                "source": source_label,
                                "published_at": pub or utc_now().isoformat(),
                                "summary": desc[:220],
                            }
                        )
            except Exception as exc:
                logger.debug("rss_news_skipped", source=source_label, error=str(exc))
            return items_out

        try:
            tasks: list[Any] = [
                _safe_get_json("https://api.alternative.me/fng/", {"limit": 1}),
                _safe_get_rss("https://www.coindesk.com/arc/outboundfeeds/rss/", "CoinDesk"),
                _safe_get_rss("https://cointelegraph.com/rss", "Cointelegraph"),
                _safe_get_rss("https://feeds.content.dowjones.io/public/rss/mw_topstories", "MarketWatch"),
            ]
            if self._finnhub_key:
                tasks.append(
                    _safe_get_json(
                        "https://finnhub.io/api/v1/news",
                        {"category": "general", "token": self._finnhub_key},
                    )
                )
                tasks.append(
                    _safe_get_json(
                        "https://finnhub.io/api/v1/news",
                        {"category": "crypto", "token": self._finnhub_key},
                    )
                )
            if self._av_key:
                tasks.append(
                    _safe_get_json(
                        "https://www.alphavantage.co/query",
                        {
                            "function": "NEWS_SENTIMENT",
                            "topics": "blockchain,economy_macro,financial_markets",
                            "limit": "25",
                            "apikey": self._av_key,
                        },
                    )
                )
            if self._polygon_key:
                tasks.append(
                    _safe_get_json(
                        "https://api.polygon.io/v2/reference/news",
                        {"limit": 15, "apiKey": self._polygon_key},
                    )
                )
            if self._cp_key:
                tasks.append(
                    _safe_get_json(
                        "https://cryptopanic.com/api/v1/posts/",
                        {"auth_token": self._cp_key, "public": "true"},
                    )
                )

            results = await asyncio.gather(*tasks, return_exceptions=True)

            # 0: Fear & Greed
            fng_res = results[0]
            if isinstance(fng_res, dict) and (fng_res.get("data") or []):
                row0 = fng_res["data"][0]
                fng_val = int(row0.get("value", 50))
                fng_label = str(row0.get("value_classification") or "Neutral")
                sources_active.append("Alternative.me")

            # 1..3: RSS
            for rss_res in results[1:4]:
                if isinstance(rss_res, list) and rss_res:
                    raw_records.extend(rss_res)
                    sources_active.append(str(rss_res[0]["source"]))

            idx = 4
            if self._finnhub_key:
                for label in ("Finnhub-Macro", "Finnhub-Crypto"):
                    fh_res = results[idx]
                    idx += 1
                    if isinstance(fh_res, list) and fh_res:
                        sources_active.append(label)
                        for row in fh_res[:15]:
                            if isinstance(row, dict) and row.get("headline"):
                                ts = row.get("datetime")
                                dt_str = (
                                    datetime.fromtimestamp(int(ts), tz=UTC).isoformat()
                                    if isinstance(ts, (int, float)) and ts > 0
                                    else utc_now().isoformat()
                                )
                                raw_records.append(
                                    {
                                        "title": str(row["headline"]).strip(),
                                        "url": str(row.get("url") or ""),
                                        "source": label,
                                        "published_at": dt_str,
                                        "summary": str(row.get("summary") or "")[:220],
                                    }
                                )

            if self._av_key:
                av_res = results[idx]
                idx += 1
                if isinstance(av_res, dict) and isinstance(av_res.get("feed"), list):
                    sources_active.append("AlphaVantage")
                    for row in av_res["feed"][:20]:
                        if isinstance(row, dict) and row.get("title"):
                            hint = row.get("overall_sentiment_score")
                            raw_records.append(
                                {
                                    "title": str(row["title"]).strip(),
                                    "url": str(row.get("url") or ""),
                                    "source": "AlphaVantage",
                                    "published_at": str(row.get("time_published") or utc_now().isoformat()),
                                    "summary": str(row.get("summary") or "")[:220],
                                    "hint_sentiment": float(hint) if hint is not None else None,
                                }
                            )

            if self._polygon_key:
                poly_res = results[idx]
                idx += 1
                if isinstance(poly_res, dict) and isinstance(poly_res.get("results"), list):
                    sources_active.append("Polygon.io")
                    for row in poly_res["results"][:15]:
                        if isinstance(row, dict) and row.get("title"):
                            raw_records.append(
                                {
                                    "title": str(row["title"]).strip(),
                                    "url": str(row.get("article_url") or ""),
                                    "source": "Polygon.io",
                                    "published_at": str(row.get("published_utc") or utc_now().isoformat()),
                                    "summary": str(row.get("description") or "")[:220],
                                }
                            )

            if self._cp_key:
                cp_res = results[idx]
                if isinstance(cp_res, dict) and isinstance(cp_res.get("results"), list):
                    sources_active.append("CryptoPanic")
                    for row in cp_res["results"][:15]:
                        if isinstance(row, dict) and row.get("title"):
                            raw_records.append(
                                {
                                    "title": str(row["title"]).strip(),
                                    "url": str(row.get("url") or ""),
                                    "source": "CryptoPanic",
                                    "published_at": str(row.get("published_at") or utc_now().isoformat()),
                                    "summary": "",
                                }
                            )
        finally:
            if own_client:
                await cli.aclose()

        seen_urls: set[str] = set()
        seen_fps: set[str] = set()
        seen_tokens: list[set[str]] = []
        deduped: list[MarketNewsItem] = []

        for rec in raw_records:
            title = str(rec.get("title") or "").strip()
            url = str(rec.get("url") or "").strip()
            if not title:
                continue
            if _is_duplicate_item(title, url, seen_urls, seen_fps, seen_tokens):
                continue
            summary = str(rec.get("summary") or "").strip()
            cat, sent, turb, impact, syms = _score_and_classify_news(
                title,
                summary,
                hint_sentiment=rec.get("hint_sentiment"),
            )
            item_id = hashlib.sha256(f"{title}:{url}".encode("utf-8")).hexdigest()[:16]
            deduped.append(
                MarketNewsItem(
                    id=item_id,
                    title=title,
                    source=str(rec.get("source") or "MarketFeed"),
                    category=cat,
                    url=url,
                    published_at=str(rec.get("published_at") or utc_now().isoformat()),
                    sentiment_score=sent,
                    turbulence_score=turb,
                    impact_level=impact,
                    symbols=syms,
                    summary=summary,
                )
            )

        deduped.sort(key=lambda x: (x.turbulence_score, abs(x.sentiment_score)), reverse=True)
        top_items = tuple(deduped[:max_items])

        avg_sent = (
            round(sum(x.sentiment_score for x in top_items) / len(top_items), 3)
            if top_items
            else 0.0
        )
        max_turb = max((x.turbulence_score for x in top_items), default=0.0)
        if max_turb >= 0.72 and avg_sent <= -0.15:
            regime = "turbulence_alert"
            risk_mult = 0.45
            halt_longs = True
        elif max_turb >= 0.48:
            regime = "elevated"
            risk_mult = 0.75
            halt_longs = False
        else:
            regime = "calm"
            risk_mult = 1.05 if avg_sent >= 0.25 else 1.0
            halt_longs = False

        top_headlines = "; ".join(f"[{x.category}] {x.title}" for x in top_items[:4])
        ai_summary = (
            f"FNG={fng_val}({fng_label}) | 动荡态势={regime} | 平均情绪={avg_sent:+.2f} | "
            f"最高动荡度={max_turb:.2f} | 机器人仓位系数={risk_mult:.2f} | "
            f"最新要闻: {top_headlines or '暂无重大突发波动'}"
        )

        return MarketNewsSnapshot(
            updated_at=utc_now().isoformat(),
            fear_greed_value=fng_val,
            fear_greed_label=fng_label,
            total_raw_fetched=len(raw_records),
            total_deduped=len(deduped),
            sources_active=tuple(dict.fromkeys(sources_active)),
            avg_sentiment_score=avg_sent,
            max_turbulence_score=max_turb,
            turbulence_regime=regime,
            recommended_risk_multiplier=risk_mult,
            halt_new_longs=halt_longs,
            ai_context_summary=ai_summary[:600],
            items=top_items,
        )
