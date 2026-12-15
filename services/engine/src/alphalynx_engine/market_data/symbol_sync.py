"""全市场交易对定时同步（5-10 分钟）、Diff 事件发布、跨交易所资产映射与 CoinGecko 增强。"""

import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.db.models import Asset, Market
from alphalynx_shared.enums import AccountEnvironment, MarketType
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ONE, to_utc_ms, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.types import MarketInfo
from alphalynx_engine.market_data.metrics import MARKET_SYNC_EVENTS_TOTAL
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker

logger = get_logger(__name__)

_NUMERIC_PREFIX_RE = re.compile(r"^(10+|1M)([A-Z0-9]+)$")
_K_PREFIX_RE = re.compile(r"^[kK]([A-Z]{2,})$")

# CoinGecko 常用标准符号 -> id 快速提示映射
_DEFAULT_COINGECKO_IDS: dict[str, str] = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "SOL": "solana",
    "BNB": "binancecoin",
    "OKB": "okb",
    "PEPE": "pepe",
    "SHIB": "shiba-inu",
    "DOGE": "dogecoin",
    "FLOKI": "floki",
    "BONK": "bonk",
    "ARB": "arbitrum",
    "OP": "optimism",
    "SUI": "sui",
    "TON": "the-open-network",
    "LINK": "chainlink",
    "AVAX": "avalanche-2",
}


def normalize_canonical_symbol(raw_base: str) -> tuple[str, Decimal]:
    """将交易所缩比符号（如 1000PEPE、10000SATS、1MBABYDOGE、kPEPE）映射为统一资产符号与倍数。"""
    cleaned = raw_base.strip().upper()
    if not cleaned:
        return "", ONE

    num_match = _NUMERIC_PREFIX_RE.match(cleaned)
    if num_match:
        prefix, underlying = num_match.group(1), num_match.group(2)
        multiplier = Decimal("1000000") if prefix == "1M" else Decimal(prefix)
        return underlying, multiplier

    k_match = _K_PREFIX_RE.match(cleaned)
    if k_match:
        # 仅将常见千倍合约前缀（kPEPE / kSHIB / kBONK / kFLOKI / kLUNC）映射为 1000 倍
        candidate = k_match.group(1)
        if candidate in {"PEPE", "SHIB", "BONK", "FLOKI", "LUNC", "DOGS"}:
            return candidate, Decimal("1000")

    return cleaned, ONE


@dataclass(frozen=True, slots=True)
class CoinGeckoAssetMetadata:
    """CoinGecko 补充的市值与行业板块标签。"""

    canonical_symbol: str
    coingecko_id: str
    name: str
    market_cap_usd: Decimal | None
    market_cap_rank: int | None
    sectors: tuple[str, ...] = ()


class CoinGeckoEnricher:
    """CoinGecko API 异步增强客户端（带超时、退避重试与熔断保护）。"""

    def __init__(
        self,
        *,
        base_url: str = "https://api.coingecko.com/api/v3",
        api_key: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout_seconds,
        )
        self._timeout = timeout_seconds
        self._retry = RetryPolicy(max_retries=2, base_delay_seconds=0.3)
        self._breaker = AsyncCircuitBreaker(
            "external:coingecko",
            failure_threshold=5,
            recovery_timeout_seconds=60.0,
        )

    async def fetch_metadata_batch(
        self,
        canonical_symbols: list[str],
        *,
        include_sectors: bool = True,
    ) -> dict[str, CoinGeckoAssetMetadata]:
        """批量拉取指定资产的市值与行业分类标签（失败时安全降级为空字典）。"""
        id_to_sym: dict[str, str] = {}
        for sym in canonical_symbols:
            norm = sym.strip().upper()
            cg_id = _DEFAULT_COINGECKO_IDS.get(norm)
            if cg_id:
                id_to_sym[cg_id] = norm
        if not id_to_sym:
            return {}

        headers: dict[str, str] = {}
        if self._api_key:
            headers["x-cg-demo-api-key"] = self._api_key

        async def _get_markets() -> list[dict[str, Any]]:
            resp = await self._client.get(
                f"{self._base_url}/coins/markets",
                params={
                    "vs_currency": "usd",
                    "ids": ",".join(sorted(id_to_sym.keys())),
                    "order": "market_cap_desc",
                    "per_page": 250,
                    "page": 1,
                },
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []

        try:
            rows = await execute_with_resilience(
                _get_markets,
                timeout_seconds=self._timeout,
                retry_policy=self._retry,
                circuit_breaker=self._breaker,
                retry_exceptions=(TimeoutError, OSError, httpx.HTTPError),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("coingecko_markets_fetch_failed", error_type=type(exc).__name__)
            return {}

        results: dict[str, CoinGeckoAssetMetadata] = {}
        for item in rows:
            cg_id = str(item.get("id") or "")
            sym = id_to_sym.get(cg_id) or str(item.get("symbol") or "").upper()
            if not sym:
                continue
            sectors: tuple[str, ...] = ()
            if include_sectors and cg_id:
                sectors = await self._fetch_coin_categories(cg_id, headers=headers)
            raw_mcap = item.get("market_cap")
            mcap = Decimal(str(raw_mcap)) if raw_mcap is not None else None
            rank_raw = item.get("market_cap_rank")
            results[sym] = CoinGeckoAssetMetadata(
                canonical_symbol=sym,
                coingecko_id=cg_id,
                name=str(item.get("name") or sym),
                market_cap_usd=mcap,
                market_cap_rank=int(rank_raw) if rank_raw is not None else None,
                sectors=sectors,
            )
        return results

    async def _fetch_coin_categories(
        self,
        cg_id: str,
        *,
        headers: dict[str, str],
    ) -> tuple[str, ...]:
        async def _get_detail() -> dict[str, Any]:
            resp = await self._client.get(
                f"{self._base_url}/coins/{cg_id}",
                params={
                    "localization": "false",
                    "tickers": "false",
                    "market_data": "false",
                    "community_data": "false",
                    "developer_data": "false",
                },
                headers=headers,
            )
            resp.raise_for_status()
            payload = resp.json()
            return payload if isinstance(payload, dict) else {}

        try:
            detail = await execute_with_resilience(
                _get_detail,
                timeout_seconds=self._timeout,
                retry_policy=RetryPolicy(max_retries=1, base_delay_seconds=0.2),
                circuit_breaker=self._breaker,
                retry_exceptions=(TimeoutError, OSError, httpx.HTTPError),
            )
        except Exception:  # noqa: BLE001
            return ()

        cats = detail.get("categories") or []
        return tuple(str(c).strip() for c in cats if str(c).strip())

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


@dataclass(frozen=True, slots=True)
class MarketDiffEvent:
    """交易所全市场扫描产生的差异变更事件。"""

    # new_listing | delisted | status_changed | leverage_tier_changed | new_option_expiry
    event_type: str
    exchange: str
    symbol: str
    canonical_base: str
    market_type: MarketType
    detected_at_ms: int
    details: dict[str, Any] = field(default_factory=dict)


def _extract_leverage_meta(market: MarketInfo) -> tuple[Decimal | None, list[dict[str, Any]]]:
    """从 MarketInfo.raw 中提取最大杠杆与杠杆档位表。"""
    raw = market.raw
    limits = raw.get("limits") or {}
    lev_limits = limits.get("leverage") or {}
    max_lev_raw = lev_limits.get("max") or raw.get("maxLeverage")
    info = raw.get("info") or {}
    if max_lev_raw is None and isinstance(info, dict):
        max_lev_raw = info.get("lever") or info.get("maxLeverage")
    max_lev = Decimal(str(max_lev_raw)) if max_lev_raw not in (None, "") else None
    tiers = raw.get("leverageTiers") or []
    if not isinstance(tiers, list):
        tiers = []
    return max_lev, list(tiers)


def _extract_option_expiry(market: MarketInfo) -> datetime | None:
    if market.market_type != MarketType.OPTION:
        return None
    exp_raw = market.raw.get("expiry")
    if exp_raw is None:
        return None
    from alphalynx_shared.types import from_utc_ms

    return from_utc_ms(int(exp_raw))


class MarketSyncManager:
    """全市场交易对定时同步器：5–10 分钟扫描 diff、落库 markets/assets 并推送 Redis Streams。"""

    def __init__(
        self,
        *,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
        sync_interval_seconds: int = 300,
        coingecko_enricher: CoinGeckoEnricher | None = None,
    ) -> None:
        if not 300 <= sync_interval_seconds <= 600:
            raise ValueError("全市场交易对同步周期 sync_interval_seconds 必须在 300~600 秒之间")
        self.sync_interval_seconds = sync_interval_seconds
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._enricher = coingecko_enricher
        self._snapshots: dict[str, dict[str, MarketInfo]] = {}
        self._known_option_expiries: dict[tuple[str, str], set[str]] = {}

    async def sync_exchange(
        self,
        adapter: ExchangeAdapter,
        *,
        session: AsyncSession | None = None,
        enrich_assets: bool = True,
    ) -> list[MarketDiffEvent]:
        """对指定交易所执行一次全量 load_markets 同步、计算 5 类 Diff 事件、落库并广播。"""
        markets_map = await adapter.load_markets(reload=True)
        ex = adapter.exchange
        prev_map = self._snapshots.get(ex)
        now = utc_now()
        now_ms = to_utc_ms(now)

        events: list[MarketDiffEvent] = []
        if prev_map is None and session is not None:
            prev_map = await self._load_previous_from_db(session, ex)

        if prev_map is not None:
            events.extend(self._compute_diffs(ex, prev_map, markets_map, now_ms))
        else:
            # 首次冷启动将全部有效交易对与期权到期日纳入基线追踪，并记录新期权到期事件
            for sym, m in markets_map.items():
                canonical_base, _ = normalize_canonical_symbol(m.base)
                events.append(
                    MarketDiffEvent(
                        event_type="new_listing",
                        exchange=ex,
                        symbol=sym,
                        canonical_base=canonical_base,
                        market_type=m.market_type,
                        detected_at_ms=now_ms,
                        details={"market_type": m.market_type.value, "initial": True},
                    )
                )
                exp_dt = _extract_option_expiry(m)
                if exp_dt is not None:
                    exp_key = exp_dt.strftime("%Y-%m-%d")
                    seen_set = self._known_option_expiries.setdefault((ex, canonical_base), set())
                    if exp_key not in seen_set:
                        seen_set.add(exp_key)
                        events.append(
                            MarketDiffEvent(
                                event_type="new_option_expiry",
                                exchange=ex,
                                symbol=sym,
                                canonical_base=canonical_base,
                                market_type=m.market_type,
                                detected_at_ms=now_ms,
                                details={"expiry": exp_key},
                            )
                        )

        self._snapshots[ex] = dict(markets_map)

        if session is not None:
            await self._persist_assets_and_markets(
                session=session,
                exchange=ex,
                markets_map=markets_map,
                events=events,
                synced_at=now,
                enrich_assets=enrich_assets,
            )

        for ev in events:
            MARKET_SYNC_EVENTS_TOTAL.labels(exchange=ex, event_type=ev.event_type).inc()
            env_msg = await self._seq_tracker.build_envelope(
                channel="radar:instruments",
                event_type=ev.event_type,
                environment=AccountEnvironment.LIVE,
                event_ts_ms=ev.detected_at_ms,
                payload={
                    "event_type": ev.event_type,
                    "exchange": ev.exchange,
                    "symbol": ev.symbol,
                    "canonical_base": ev.canonical_base,
                    "market_type": ev.market_type.value,
                    "details": ev.details,
                },
            )
            await self._bus.publish(env_msg)

        logger.info(
            "market_sync_completed",
            exchange=ex,
            total_markets=len(markets_map),
            diff_events=len(events),
        )
        return events

    def _compute_diffs(
        self,
        exchange: str,
        prev_map: dict[str, MarketInfo],
        curr_map: dict[str, MarketInfo],
        now_ms: int,
    ) -> list[MarketDiffEvent]:
        diffs: list[MarketDiffEvent] = []
        # 1. 新增上线 / 新期权到期日
        for sym, curr in curr_map.items():
            canonical_base, _ = normalize_canonical_symbol(curr.base)
            prev = prev_map.get(sym)
            if prev is None:
                diffs.append(
                    MarketDiffEvent(
                        event_type="new_listing",
                        exchange=exchange,
                        symbol=sym,
                        canonical_base=canonical_base,
                        market_type=curr.market_type,
                        detected_at_ms=now_ms,
                        details={"exchange_symbol": curr.exchange_symbol},
                    )
                )
            else:
                if prev.active != curr.active:
                    diffs.append(
                        MarketDiffEvent(
                            event_type="status_changed",
                            exchange=exchange,
                            symbol=sym,
                            canonical_base=canonical_base,
                            market_type=curr.market_type,
                            detected_at_ms=now_ms,
                            details={"prev_active": prev.active, "curr_active": curr.active},
                        )
                    )
                prev_max, prev_tiers = _extract_leverage_meta(prev)
                curr_max, curr_tiers = _extract_leverage_meta(curr)
                if prev_max != curr_max or prev_tiers != curr_tiers:
                    diffs.append(
                        MarketDiffEvent(
                            event_type="leverage_tier_changed",
                            exchange=exchange,
                            symbol=sym,
                            canonical_base=canonical_base,
                            market_type=curr.market_type,
                            detected_at_ms=now_ms,
                            details={
                                "prev_max_leverage": str(prev_max) if prev_max else None,
                                "curr_max_leverage": str(curr_max) if curr_max else None,
                            },
                        )
                    )

            exp_dt = _extract_option_expiry(curr)
            if exp_dt is not None:
                exp_key = exp_dt.strftime("%Y-%m-%d")
                seen_exp = self._known_option_expiries.setdefault((exchange, canonical_base), set())
                if exp_key not in seen_exp:
                    seen_exp.add(exp_key)
                    diffs.append(
                        MarketDiffEvent(
                            event_type="new_option_expiry",
                            exchange=exchange,
                            symbol=sym,
                            canonical_base=canonical_base,
                            market_type=curr.market_type,
                            detected_at_ms=now_ms,
                            details={"expiry": exp_key},
                        )
                    )

        # 2. 下架
        for sym, prev in prev_map.items():
            if sym not in curr_map:
                canonical_base, _ = normalize_canonical_symbol(prev.base)
                diffs.append(
                    MarketDiffEvent(
                        event_type="delisted",
                        exchange=exchange,
                        symbol=sym,
                        canonical_base=canonical_base,
                        market_type=prev.market_type,
                        detected_at_ms=now_ms,
                        details={"exchange_symbol": prev.exchange_symbol},
                    )
                )
        return diffs

    async def _load_previous_from_db(
        self,
        session: AsyncSession,
        exchange: str,
    ) -> dict[str, MarketInfo] | None:
        rows = (await session.scalars(select(Market).where(Market.exchange == exchange))).all()
        if not rows:
            return None
        restored: dict[str, MarketInfo] = {}
        for row in rows:
            if row.status == "delisted":
                continue
            m_type = MarketType(row.market_type)
            raw_dict = dict(row.extra_json)
            if row.max_leverage is not None:
                raw_dict["maxLeverage"] = str(row.max_leverage)
            if row.leverage_tiers_json:
                raw_dict["leverageTiers"] = list(row.leverage_tiers_json)
            if row.expiry_at is not None:
                raw_dict["expiry"] = to_utc_ms(row.expiry_at)
                canon, _ = normalize_canonical_symbol(row.base)
                self._known_option_expiries.setdefault((exchange, canon), set()).add(
                    row.expiry_at.strftime("%Y-%m-%d")
                )
            restored[row.symbol] = MarketInfo(
                symbol=row.symbol,
                exchange_symbol=row.exchange_symbol,
                base=row.base,
                quote=row.quote,
                settle=row.settle,
                market_type=m_type,
                price_precision=row.tick_size,
                amount_precision=row.step_size,
                tick_size=row.tick_size,
                step_size=row.step_size,
                min_amount=row.min_amount,
                max_amount=None,
                min_notional=row.min_notional,
                contract_size=row.contract_size,
                active=row.active,
                raw=raw_dict,
            )
        return restored

    async def _persist_assets_and_markets(
        self,
        *,
        session: AsyncSession,
        exchange: str,
        markets_map: dict[str, MarketInfo],
        events: list[MarketDiffEvent],
        synced_at: datetime,
        enrich_assets: bool,
    ) -> None:
        # 1. 维护跨交易所规范资产表 assets（映射 1000PEPE <-> PEPE 等别名及倍数）
        grouped_aliases: dict[str, dict[str, str]] = {}
        for m in markets_map.values():
            raw_base = m.base.strip().upper()
            if not raw_base:
                continue
            canon, mult = normalize_canonical_symbol(raw_base)
            grouped_aliases.setdefault(canon, {})[raw_base] = str(mult)

        canonical_list = sorted(grouped_aliases.keys())
        cg_meta: dict[str, CoinGeckoAssetMetadata] = {}
        if enrich_assets and self._enricher is not None and canonical_list:
            cg_meta = await self._enricher.fetch_metadata_batch(canonical_list)

        asset_rows: dict[str, Asset] = {}
        for canon in canonical_list:
            existing_asset = await session.scalar(
                select(Asset).where(Asset.canonical_symbol == canon)
            )
            alias_mults = grouped_aliases[canon]
            cg = cg_meta.get(canon)
            if existing_asset is None:
                existing_asset = Asset(
                    canonical_symbol=canon,
                    name=cg.name if cg else canon,
                    coingecko_id=cg.coingecko_id if cg else None,
                    market_cap_usd=cg.market_cap_usd if cg else None,
                    market_cap_rank=cg.market_cap_rank if cg else None,
                    sectors_json=list(cg.sectors) if cg else [],
                    symbol_aliases_json=sorted(alias_mults.keys()),
                    multiplier_map_json=alias_mults,
                    last_synced_at=synced_at if cg else None,
                )
                session.add(existing_asset)
                await session.flush()
            else:
                merged_aliases = sorted(
                    set(existing_asset.symbol_aliases_json) | set(alias_mults.keys())
                )
                merged_mults = dict(existing_asset.multiplier_map_json)
                merged_mults.update(alias_mults)
                existing_asset.symbol_aliases_json = merged_aliases
                existing_asset.multiplier_map_json = merged_mults
                if cg is not None:
                    existing_asset.name = cg.name
                    existing_asset.coingecko_id = cg.coingecko_id
                    existing_asset.market_cap_usd = cg.market_cap_usd
                    existing_asset.market_cap_rank = cg.market_cap_rank
                    existing_asset.sectors_json = list(cg.sectors)
                    existing_asset.last_synced_at = synced_at
            asset_rows[canon] = existing_asset

        # 2. 维护 markets 主表及下架状态更新
        for sym, m in markets_map.items():
            canon, mult = normalize_canonical_symbol(m.base)
            max_lev, tiers = _extract_leverage_meta(m)
            exp_dt = _extract_option_expiry(m)
            asset_obj = asset_rows.get(canon)
            status_val = "active" if m.active else "suspended"

            existing_mkt = await session.scalar(
                select(Market).where(Market.exchange == exchange, Market.symbol == sym)
            )
            if existing_mkt is None:
                session.add(
                    Market(
                        asset_id=asset_obj.id if asset_obj else None,
                        exchange=exchange,
                        symbol=sym,
                        exchange_symbol=m.exchange_symbol,
                        base=m.base,
                        canonical_base=canon,
                        base_multiplier=mult,
                        quote=m.quote,
                        settle=m.settle,
                        market_type=m.market_type.value,
                        status=status_val,
                        active=m.active,
                        tick_size=m.tick_size,
                        step_size=m.step_size,
                        min_amount=m.min_amount,
                        min_notional=m.min_notional,
                        contract_size=m.contract_size,
                        max_leverage=max_lev,
                        leverage_tiers_json=tiers,
                        expiry_at=exp_dt,
                        extra_json={
                            "maxLeverage": str(max_lev) if max_lev is not None else None,
                        },
                    )
                )
            else:
                existing_mkt.asset_id = asset_obj.id if asset_obj else existing_mkt.asset_id
                existing_mkt.status = status_val
                existing_mkt.active = m.active
                existing_mkt.tick_size = m.tick_size
                existing_mkt.step_size = m.step_size
                existing_mkt.min_amount = m.min_amount
                existing_mkt.min_notional = m.min_notional
                existing_mkt.contract_size = m.contract_size
                existing_mkt.max_leverage = max_lev
                existing_mkt.leverage_tiers_json = tiers
                existing_mkt.expiry_at = exp_dt

        delisted_symbols = {ev.symbol for ev in events if ev.event_type == "delisted"}
        for delisted_sym in delisted_symbols:
            del_mkt = await session.scalar(
                select(Market).where(Market.exchange == exchange, Market.symbol == delisted_sym)
            )
            if del_mkt is not None:
                del_mkt.status = "delisted"
                del_mkt.active = False

        await session.flush()

    async def run_periodic(
        self,
        adapters: list[ExchangeAdapter],
        stop_event: asyncio.Event,
        *,
        session_factory: Any | None = None,
    ) -> None:
        """按 5–10 分钟周期持续轮询全部交易所执行交易对同步。"""
        while not stop_event.is_set():
            for adapter in adapters:
                if stop_event.is_set():
                    break
                try:
                    if session_factory is not None:
                        async with session_factory() as session, session.begin():
                            await self.sync_exchange(adapter, session=session)
                    else:
                        await self.sync_exchange(adapter)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "periodic_market_sync_failed",
                        exchange=adapter.exchange,
                        error_type=type(exc).__name__,
                    )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.sync_interval_seconds)
            except TimeoutError:
                continue
