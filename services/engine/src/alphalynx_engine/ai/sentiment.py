"""市场情绪与加密新闻拉取客户端（CryptoPanic / 加密新闻 RSS / Alternative.me 恐惧贪婪指数）。"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ZERO
from defusedxml import ElementTree  # type: ignore[import-untyped]

logger = get_logger(__name__)

_BULL_WORDS = ("etf", "approval", "inflow", "surge", "rally", "partnership", "adoption", "bullish")
_BEAR_WORDS = ("hack", "exploit", "lawsuit", "sec", "crash", "ban", "delist", "bankrupt", "bearish")


@dataclass(frozen=True, slots=True)
class MarketSentimentSnapshot:
    """压缩后的宏观情绪与新闻摘要。"""

    fear_greed_value: int = 50
    fear_greed_label: str = "Neutral"
    news_headlines: tuple[str, ...] = ()
    news_sentiment_score: Decimal = ZERO  # [-1, +1]
    compact_summary: str = "情绪中性 (FNG=50)"


class SentimentFeedClient:
    """接入 Alternative.me 恐惧贪婪指数、CryptoPanic API 及 RSS 备用源。"""

    FNG_URL = "https://api.alternative.me/fng/"
    CRYPTOPANIC_URL = "https://cryptopanic.com/api/v1/posts/"

    def __init__(
        self,
        *,
        cryptopanic_token: str = "",
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._cp_token = cryptopanic_token.strip()
        self._http_client = http_client
        self._timeout = timeout_seconds
        self._breaker = AsyncCircuitBreaker(
            "ai-sentiment-feed",
            failure_threshold=5,
            recovery_timeout_seconds=60.0,
        )
        self._retry = RetryPolicy(max_retries=1, base_delay_seconds=0.3)

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        async def _call() -> httpx.Response:
            if self._http_client is not None:
                resp = await self._http_client.get(url, params=params)
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.get(url, params=params)
            resp.raise_for_status()
            return resp

        return await execute_with_resilience(
            _call,
            timeout_seconds=self._timeout,
            retry_policy=self._retry,
            circuit_breaker=self._breaker,
            retry_exceptions=(httpx.TimeoutException, httpx.TransportError, OSError),
        )

    async def fetch_fear_greed(self) -> tuple[int, str]:
        """获取 Alternative.me 最新恐惧贪婪指数（0-100）。"""
        try:
            resp = await self._get(self.FNG_URL, {"limit": 1, "format": "json"})
            data = (resp.json().get("data") or [{}])[0]
            val = int(data.get("value", 50))
            label = str(data.get("value_classification") or "Neutral")
            return val, label
        except Exception as exc:
            logger.warning("fng_fetch_fallback", error=str(exc))
            return 50, "Neutral"

    async def fetch_cryptopanic_headlines(
        self,
        *,
        currencies: tuple[str, ...] = ("BTC", "ETH"),
        limit: int = 5,
    ) -> tuple[str, ...]:
        """获取 CryptoPanic 热门/快讯新闻标题；无 token 时安全返回空。"""
        if not self._cp_token:
            return ()
        try:
            resp = await self._get(
                self.CRYPTOPANIC_URL,
                {
                    "auth_token": self._cp_token,
                    "public": "true",
                    "filter": "hot",
                    "currencies": ",".join(currencies),
                },
            )
            posts = resp.json().get("results") or []
            return tuple(str(p.get("title") or "").strip() for p in posts[:limit] if p.get("title"))
        except Exception as exc:
            logger.warning("cryptopanic_fetch_fallback", error=str(exc))
            return ()

    @staticmethod
    def parse_rss_headlines(xml_content: str, *, limit: int = 5) -> tuple[str, ...]:
        """解析加密新闻 RSS XML 获取前 N 条标题。"""
        root = ElementTree.fromstring(xml_content)
        titles: list[str] = []
        for item in root.findall(".//item"):
            t = (item.findtext("title") or "").strip()
            if t:
                titles.append(t)
            if len(titles) >= limit:
                break
        return tuple(titles)

    @staticmethod
    def score_headlines(headlines: tuple[str, ...]) -> Decimal:
        """基于多空关键词对新闻标题集合打 [-1, +1] 情绪分。"""
        if not headlines:
            return ZERO
        score = 0
        for h in headlines:
            low = h.lower()
            if any(w in low for w in _BULL_WORDS):
                score += 1
            if any(w in low for w in _BEAR_WORDS):
                score -= 1
        norm = Decimal(score) / Decimal(len(headlines))
        return max(Decimal("-1"), min(Decimal("1"), norm.quantize(Decimal("0.01"))))

    async def gather_sentiment(
        self,
        *,
        currencies: tuple[str, ...] = ("BTC", "ETH"),
        rss_xml_fallback: str | None = None,
    ) -> MarketSentimentSnapshot:
        """汇总恐惧贪婪指数 + 新闻快讯生成紧凑情绪摘要。"""
        fng_val, fng_label = await self.fetch_fear_greed()
        headlines = await self.fetch_cryptopanic_headlines(currencies=currencies)
        if not headlines and rss_xml_fallback:
            headlines = self.parse_rss_headlines(rss_xml_fallback)
        sent_score = self.score_headlines(headlines)
        summary = (
            f"FNG={fng_val}({fng_label}), 新闻情绪={sent_score:+.2f}, "
            f"要点={'; '.join(headlines[:3]) or '无重大突发新闻'}"
        )
        return MarketSentimentSnapshot(
            fear_greed_value=fng_val,
            fear_greed_label=fng_label,
            news_headlines=headlines,
            news_sentiment_score=sent_score,
            compact_summary=summary[:280],
        )
