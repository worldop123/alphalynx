"""OKX / Binance 官方公告接口与 RSS 轮询监控器（关键词 + DeepSeek 智能分类）。"""

import json
import re
from typing import Any, Literal

import httpx
from alphalynx_shared.enums import ExchangeId
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import to_utc_ms, utc_now
from defusedxml import ElementTree  # type: ignore[import-untyped]

from alphalynx_engine.ai.client import LLMClientProtocol
from alphalynx_engine.radar.models import RadarAnnouncementEvent

logger = get_logger(__name__)

_TOKEN_RE = re.compile(r"\b([A-Z0-9]{2,12})(?:/USDT|-USDT|USDT)?\b")
_PAREN_TICKER_RE = re.compile(r"\(([A-Z0-9]{2,12})\)")

_LISTING_KW = (
    "will list",
    "new cryptocurrency listing",
    "上线",
    "上新",
    "开放交易",
    "永续合约上线",
    "launches",
)
_DELISTING_KW = (
    "delist",
    "will remove",
    "下架",
    "停止交易",
    "退市",
    "移除",
)
_MAINTENANCE_KW = (
    "maintenance",
    "system upgrade",
    "wallet maintenance",
    "系统升级",
    "维护",
    "暂停充提",
    "临时停机",
)


class AnnouncementMonitor:
    """交易所公告轮询与分类识别器（OKX /api/v5/support/announcements + Binance CMS/RSS）。"""

    OKX_ANNOUNCEMENTS_URL = "https://www.okx.com/api/v5/support/announcements"
    BINANCE_CMS_URL = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
    # Binance 官方 CMS catalogId: 48=上新, 161=下架, 157=钱包与系统维护
    BINANCE_CATALOG_IDS: tuple[int, ...] = (48, 161, 157)

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        llm_client: LLMClientProtocol | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._http_client = http_client
        self._llm = llm_client
        self._timeout = timeout_seconds
        self._seen_ids: set[tuple[ExchangeId, str]] = set()
        self._breaker = AsyncCircuitBreaker(
            "radar-announcements",
            failure_threshold=5,
            recovery_timeout_seconds=60.0,
        )
        self._retry = RetryPolicy(max_retries=2, base_delay_seconds=0.3)

    @staticmethod
    def _extract_symbols(title: str, *, catalog_hint: str = "") -> tuple[str, ...]:
        paren = _PAREN_TICKER_RE.findall(title)
        if paren:
            return tuple(dict.fromkeys(paren))
        ignored = {"OKX", "BINANCE", "USDT", "USD", "NEW", "WILL", "API", "PERP", "SPOT", "THE"}
        candidates = [m for m in _TOKEN_RE.findall(title.upper()) if m not in ignored]
        if catalog_hint and not candidates:
            return ()
        return tuple(dict.fromkeys(candidates[:5]))

    @staticmethod
    def classify_by_keywords(
        title: str,
        *,
        default_hint: Literal["new_listing", "delisting", "maintenance", "other"] = "other",
    ) -> Literal["new_listing", "delisting", "maintenance", "other"]:
        lower = title.lower()
        if any(k in lower for k in _DELISTING_KW):
            return "delisting"
        if any(k in lower for k in _LISTING_KW):
            return "new_listing"
        if any(k in lower for k in _MAINTENANCE_KW):
            return "maintenance"
        return default_hint

    async def classify_announcement(
        self,
        *,
        title: str,
        body: str = "",
        default_hint: Literal["new_listing", "delisting", "maintenance", "other"] = "other",
    ) -> tuple[
        Literal["new_listing", "delisting", "maintenance", "other"],
        tuple[str, ...],
        Literal["keywords", "deepseek"],
        str,
    ]:
        """先经高精度关键词判定，若语义复杂且已配置 DeepSeek 则由 AI 复核并提取币种。"""
        kw_cat = self.classify_by_keywords(title, default_hint=default_hint)
        symbols = self._extract_symbols(title)
        if self._llm is None:
            return kw_cat, symbols, "keywords", title

        try:
            raw = await self._llm.complete(
                system_prompt=(
                    "你是交易所公告分类助手。只输出合法 JSON："
                    '{"category":"new_listing|delisting|maintenance|other",'
                    '"symbols":["BTC"],"summary":"一句话摘要"}。'
                ),
                user_prompt=f"标题: {title}\n正文: {body[:500]}",
                temperature=0.0,
            )
            cleaned = raw.strip().removeprefix("```json").removesuffix("```").strip()
            parsed = json.loads(cleaned)
            ai_cat = str(parsed.get("category") or kw_cat)
            if ai_cat not in ("new_listing", "delisting", "maintenance", "other"):
                ai_cat = kw_cat
            ai_syms = tuple(str(s).upper() for s in parsed.get("symbols", []) if str(s).strip())
            merged_syms = ai_syms or symbols
            summary = str(parsed.get("summary") or title)
            return ai_cat, merged_syms, "deepseek", summary  # type: ignore[return-value]
        except Exception as exc:
            logger.warning("announcement_deepseek_fallback", error=str(exc))
            return kw_cat, symbols, "keywords", title

    async def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        async def _call() -> dict[str, Any]:
            if self._http_client is not None:
                resp = await self._http_client.get(url, params=params)
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else {}

        return await execute_with_resilience(
            _call,
            timeout_seconds=self._timeout,
            retry_policy=self._retry,
            circuit_breaker=self._breaker,
            retry_exceptions=(httpx.TimeoutException, httpx.TransportError, OSError),
        )

    async def poll_okx(
        self,
        *,
        ann_type: str = "",
        page: int = 1,
    ) -> list[RadarAnnouncementEvent]:
        """轮询 OKX 官方 v5 公告接口 `/api/v5/support/announcements`。"""
        params: dict[str, Any] = {"page": str(page)}
        if ann_type:
            params["annType"] = ann_type
        payload = await self._get_json(self.OKX_ANNOUNCEMENTS_URL, params)
        events: list[RadarAnnouncementEvent] = []
        now_ms = to_utc_ms(utc_now())

        for page_block in payload.get("data", []):
            for item in page_block.get("details", []):
                ann_id = str(item.get("annId") or item.get("url") or "")
                title = str(item.get("title") or "").strip()
                if not ann_id or not title:
                    continue
                if (ExchangeId.OKX, ann_id) in self._seen_ids:
                    continue
                self._seen_ids.add((ExchangeId.OKX, ann_id))
                cat, syms, source, summary = await self.classify_announcement(title=title)
                if cat == "other":
                    continue
                pub_ms = int(item.get("pTime") or item.get("businessPTime") or now_ms)
                events.append(
                    RadarAnnouncementEvent(
                        announcement_id=ann_id,
                        exchange=ExchangeId.OKX,
                        category=cat,
                        title=title,
                        url=str(item.get("url") or ""),
                        symbols=syms,
                        published_at_ms=pub_ms,
                        classified_by=source,
                        summary=summary,
                    )
                )
        return events

    async def poll_binance(
        self,
        *,
        catalog_ids: tuple[int, ...] = BINANCE_CATALOG_IDS,
        page_size: int = 20,
    ) -> list[RadarAnnouncementEvent]:
        """轮询币安公告 CMS 接口并按 catalogId 与关键词/DeepSeek 分类。"""
        catalog_hint_map: dict[int, Literal["new_listing", "delisting", "maintenance", "other"]] = {
            48: "new_listing",
            161: "delisting",
            157: "maintenance",
        }
        events: list[RadarAnnouncementEvent] = []
        now_ms = to_utc_ms(utc_now())

        for cat_id in catalog_ids:
            payload = await self._get_json(
                self.BINANCE_CMS_URL,
                {"type": 1, "catalogId": cat_id, "pageNo": 1, "pageSize": page_size},
            )
            data_block = payload.get("data") or {}
            catalogs = data_block.get("catalogs") or [data_block]
            hint = catalog_hint_map.get(cat_id, "other")

            for catalog in catalogs:
                for art in catalog.get("articles", []):
                    ann_id = str(art.get("id") or art.get("code") or "")
                    title = str(art.get("title") or "").strip()
                    if not ann_id or not title:
                        continue
                    if (ExchangeId.BINANCE, ann_id) in self._seen_ids:
                        continue
                    self._seen_ids.add((ExchangeId.BINANCE, ann_id))
                    cat, syms, source, summary = await self.classify_announcement(
                        title=title,
                        default_hint=hint,
                    )
                    if cat == "other":
                        continue
                    code = str(art.get("code") or "")
                    url = f"https://www.binance.com/en/support/announcement/{code}" if code else ""
                    events.append(
                        RadarAnnouncementEvent(
                            announcement_id=ann_id,
                            exchange=ExchangeId.BINANCE,
                            category=cat,
                            title=title,
                            url=url,
                            symbols=syms,
                            published_at_ms=int(art.get("releaseDate") or now_ms),
                            classified_by=source,
                            summary=summary,
                        )
                    )
        return events

    async def parse_rss_feed(
        self,
        xml_content: str,
        *,
        exchange: ExchangeId = ExchangeId.BINANCE,
    ) -> list[RadarAnnouncementEvent]:
        """解析 RSS 公告源 XML（用于主 API 限流时的备用链路）。"""
        root = ElementTree.fromstring(xml_content)
        events: list[RadarAnnouncementEvent] = []
        now_ms = to_utc_ms(utc_now())
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            guid = (item.findtext("guid") or link or title).strip()
            desc = (item.findtext("description") or "").strip()
            if not title or (exchange, guid) in self._seen_ids:
                continue
            self._seen_ids.add((exchange, guid))
            cat, syms, source, summary = await self.classify_announcement(title=title, body=desc)
            if cat == "other":
                continue
            events.append(
                RadarAnnouncementEvent(
                    announcement_id=guid,
                    exchange=exchange,
                    category=cat,
                    title=title,
                    url=link,
                    symbols=syms,
                    published_at_ms=now_ms,
                    classified_by=source,
                    summary=summary,
                )
            )
        return events
