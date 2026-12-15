"""交易所全量历史回填、已下架/改名谱系防幸存者偏差、缺口自动补齐与异常插针清洗。"""

import asyncio
import hashlib
import io
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import AsyncCircuitBreaker, RetryPolicy, execute_with_resilience
from alphalynx_shared.types import ONE, ZERO, to_decimal

from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.market_data.quality import timeframe_to_ms

logger = get_logger(__name__)


def _ext_dec(val: Any) -> Decimal:
    """外部公开历史 JSON/CSV 解析边界：将 JSON 数值安全转为 Decimal。"""
    return to_decimal(val if isinstance(val, (Decimal, int, str)) else str(val))


@dataclass(frozen=True, slots=True)
class SymbolLineageSpec:
    """已下架币种、合约改名与合并谱系规范（消除回测幸存者偏差）。"""

    exchange: str
    legacy_symbol: str
    canonical_symbol: str
    lineage_type: str  # delisted | renamed | merged | multiplier
    status: str  # delisted | renamed | active
    conversion_ratio: Decimal
    delisted_at: datetime | None
    notes: str


# 内置经典已下架与改名谱系映射表（确保回测包含历史上已归零/暴雷/改名合约）
BUILTIN_SYMBOL_LINEAGES: tuple[SymbolLineageSpec, ...] = (
    SymbolLineageSpec(
        exchange="binance",
        legacy_symbol="LUNA/USDT",
        canonical_symbol="LUNA_CLASSIC_2022/USDT",
        lineage_type="delisted",
        status="delisted",
        conversion_ratio=ONE,
        delisted_at=datetime(2022, 5, 13, 0, 0, tzinfo=UTC),
        notes="2022-05 Terra/LUNA 死亡螺旋崩盘后现货/合约下架历史序列（防幸存者偏差核心样本）",
    ),
    SymbolLineageSpec(
        exchange="binance",
        legacy_symbol="UST/USDT",
        canonical_symbol="USTC/USDT",
        lineage_type="delisted",
        status="delisted",
        conversion_ratio=ONE,
        delisted_at=datetime(2022, 5, 13, 0, 0, tzinfo=UTC),
        notes="2022-05 UST 算法稳定币脱锚退市历史",
    ),
    SymbolLineageSpec(
        exchange="binance",
        legacy_symbol="FTT/USDT",
        canonical_symbol="FTT/USDT",
        lineage_type="delisted",
        status="delisted",
        conversion_ratio=ONE,
        delisted_at=datetime(2022, 11, 14, 0, 0, tzinfo=UTC),
        notes="2022-11 FTX 交易所流动性危机暴雷并下架杠杆与部分交易对",
    ),
    SymbolLineageSpec(
        exchange="okx",
        legacy_symbol="FTT/USDT:USDT",
        canonical_symbol="FTT/USDT:USDT",
        lineage_type="delisted",
        status="delisted",
        conversion_ratio=ONE,
        delisted_at=datetime(2022, 11, 14, 0, 0, tzinfo=UTC),
        notes="OKX FTT 永续合约下架历史",
    ),
    SymbolLineageSpec(
        exchange="binance",
        legacy_symbol="MATIC/USDT",
        canonical_symbol="POL/USDT",
        lineage_type="renamed",
        status="renamed",
        conversion_ratio=ONE,
        delisted_at=datetime(2024, 9, 10, 0, 0, tzinfo=UTC),
        notes="Polygon MATIC 1:1 升级合并映射为 POL/USDT",
    ),
    SymbolLineageSpec(
        exchange="binance",
        legacy_symbol="RNDR/USDT",
        canonical_symbol="RENDER/USDT",
        lineage_type="renamed",
        status="renamed",
        conversion_ratio=ONE,
        delisted_at=datetime(2024, 7, 22, 0, 0, tzinfo=UTC),
        notes="Render RNDR 1:1 迁移更名为 RENDER/USDT",
    ),
    SymbolLineageSpec(
        exchange="okx",
        legacy_symbol="1000PEPE/USDT:USDT",
        canonical_symbol="PEPE/USDT",
        lineage_type="multiplier",
        status="active",
        conversion_ratio=Decimal("1000"),
        delisted_at=None,
        notes="千倍计价合约与现货基准 1000:1 比例映射",
    ),
)


class SymbolLineageResolver:
    """处理已下架、改名合并与千倍缩比映射，并生成可复现的数据集版本号。"""

    def __init__(self, extra_specs: tuple[SymbolLineageSpec, ...] = ()) -> None:
        self._specs = list(BUILTIN_SYMBOL_LINEAGES) + list(extra_specs)

    def resolve_canonical(self, exchange: str, symbol: str) -> tuple[str, Decimal]:
        ex = exchange.strip().lower()
        sym = symbol.strip().upper()
        for spec in self._specs:
            if spec.exchange == ex and spec.legacy_symbol == sym:
                return spec.canonical_symbol, spec.conversion_ratio
        return sym, ONE

    def list_delisted_symbols(self, exchange: str | None = None) -> list[SymbolLineageSpec]:
        return [
            s
            for s in self._specs
            if s.status == "delisted" and (exchange is None or s.exchange == exchange.lower())
        ]

    def build_dataset_version(
        self,
        *,
        exchange: str,
        symbols: list[str],
        include_delisted: bool = True,
        tag: str = "v2",
    ) -> str:
        """为回测与数据集构建确定性版本号（含已下架样本集合摘要）。"""
        pool = sorted(set(symbols))
        if include_delisted:
            pool = sorted(
                set(pool) | {s.legacy_symbol for s in self.list_delisted_symbols(exchange)}
            )
        digest = hashlib.sha256(
            f"{exchange.lower()}|delisted={include_delisted}|{'|'.join(pool)}".encode()
        ).hexdigest()[:10]
        return f"ds_{tag}_{'sf' if include_delisted else 'live_only'}_{digest}"


@dataclass(frozen=True, slots=True)
class SpikeCleanReport:
    """异常插针清洗报告。"""

    cleaned_bars: tuple[NormalizedKline, ...]
    spikes_detected: int
    gaps_detected: int
    gap_ranges_ms: tuple[tuple[int, int], ...]


class DataHubCleaner:
    """历史 K 线缺口检测与单根极端插针（单跳偏离 >35% 且立即反转）清洗器。"""

    @staticmethod
    def inspect_and_clean(
        bars: list[NormalizedKline],
        *,
        timeframe: str = "1m",
        spike_threshold_pct: Decimal = Decimal("35"),
    ) -> SpikeCleanReport:
        if not bars:
            return SpikeCleanReport(
                cleaned_bars=(), spikes_detected=0, gaps_detected=0, gap_ranges_ms=()
            )
        ordered = sorted(bars, key=lambda b: b.open_time_ms)
        interval_ms = timeframe_to_ms(timeframe)
        gaps: list[tuple[int, int]] = []
        for idx in range(1, len(ordered)):
            prev_ts = ordered[idx - 1].open_time_ms
            curr_ts = ordered[idx].open_time_ms
            if curr_ts - prev_ts > interval_ms:
                gaps.append((prev_ts + interval_ms, curr_ts - interval_ms))

        cleaned: list[NormalizedKline] = []
        spikes = 0
        for idx, bar in enumerate(ordered):
            if 0 < idx < len(ordered) - 1 and bar.open > ZERO:
                prev_close = ordered[idx - 1].close
                next_open = ordered[idx + 1].open
                mid_ref = (prev_close + next_open) / Decimal("2")
                if mid_ref > ZERO:
                    high_dev = ((bar.high - mid_ref) / mid_ref) * Decimal("100")
                    low_dev = ((mid_ref - bar.low) / mid_ref) * Decimal("100")
                    # 仅对“上下瞬间大插针且实体收盘贴近前后的孤立异常影线”做上限截断清洗
                    close_dev = abs(bar.close - mid_ref) / mid_ref * Decimal("100")
                    if close_dev < Decimal("8") and (
                        high_dev > spike_threshold_pct or low_dev > spike_threshold_pct
                    ):
                        spikes += 1
                        safe_high = min(
                            bar.high, mid_ref * (ONE + spike_threshold_pct / Decimal("100"))
                        )
                        safe_low = max(
                            bar.low, mid_ref * (ONE - spike_threshold_pct / Decimal("100"))
                        )
                        bar = NormalizedKline(
                            exchange=bar.exchange,
                            environment=bar.environment,
                            market_type=bar.market_type,
                            symbol=bar.symbol,
                            timeframe=bar.timeframe,
                            open_time_ms=bar.open_time_ms,
                            open=bar.open,
                            high=max(safe_high, bar.open, bar.close),
                            low=min(safe_low, bar.open, bar.close),
                            close=bar.close,
                            volume=bar.volume,
                            is_closed=bar.is_closed,
                        )
            cleaned.append(bar)
        return SpikeCleanReport(
            cleaned_bars=tuple(cleaned),
            spikes_detected=spikes,
            gaps_detected=len(gaps),
            gap_ranges_ms=tuple(gaps),
        )


class HistoricalBackfillService:
    """对接币安公开历史站 / OKX / Bybit / Deribit 历史数据（含 DVOL 与期权链）回填。"""

    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        http_get: Callable[[str, dict[str, Any] | None], Awaitable[bytes | dict[str, Any]]]
        | None = None,
    ) -> None:
        self._timeout = timeout_seconds
        self._http_get_override = http_get
        self._breaker = AsyncCircuitBreaker("datahub:history_backfill", failure_threshold=5)
        self._retry = RetryPolicy(max_retries=2, base_delay_seconds=0.2)

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        override = self._http_get_override
        if override is not None:
            return await execute_with_resilience(
                lambda: override(url, params),
                timeout_seconds=self._timeout,
                retry_policy=self._retry,
                circuit_breaker=self._breaker,
            )

        async def _call() -> Any:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                if url.endswith(".zip"):
                    return resp.content
                return resp.json()

        return await execute_with_resilience(
            _call,
            timeout_seconds=self._timeout,
            retry_policy=self._retry,
            circuit_breaker=self._breaker,
            retry_exceptions=(TimeoutError, asyncio.TimeoutError, OSError, httpx.HTTPError),
        )

    async def fetch_binance_vision_klines(
        self,
        *,
        symbol: str,
        timeframe: str = "1m",
        month: str = "2024-08",
        market_folder: str = "spot",
    ) -> list[NormalizedKline]:
        """从币安公开历史归档站 data.binance.vision 拉取月度/日度 K 线压缩包。"""
        ex_sym = symbol.replace("/", "").replace(":USDT", "").upper()
        url = (
            f"https://data.binance.vision/data/{market_folder}/monthly/klines/"
            f"{ex_sym}/{timeframe}/{ex_sym}-{timeframe}-{month}.zip"
        )
        raw_bytes = await self._get(url, None)
        bars: list[NormalizedKline] = []
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            for name in zf.namelist():
                text = zf.read(name).decode("utf-8", errors="ignore")
                for line in text.splitlines():
                    parts = line.split(",")
                    if len(parts) < 6 or not parts[0].isdigit():
                        continue
                    bars.append(
                        NormalizedKline(
                            exchange=ExchangeId.BINANCE,
                            environment=AccountEnvironment.LIVE,
                            market_type=(
                                MarketType.SPOT
                                if market_folder == "spot"
                                else MarketType.LINEAR_PERP
                            ),
                            symbol=symbol,
                            timeframe=timeframe,
                            open_time_ms=int(parts[0]),
                            open=to_decimal(parts[1]),
                            high=to_decimal(parts[2]),
                            low=to_decimal(parts[3]),
                            close=to_decimal(parts[4]),
                            volume=to_decimal(parts[5]),
                            is_closed=True,
                        )
                    )
        return bars

    async def fetch_okx_history_candles(
        self,
        *,
        inst_id: str,
        symbol: str,
        bar: str = "1m",
        limit: int = 100,
    ) -> list[NormalizedKline]:
        """拉取 OKX history-candles 分页历史 K 线。"""
        raw = await self._get(
            "https://www.okx.com/api/v5/market/history-candles",
            {"instId": inst_id, "bar": bar, "limit": str(limit)},
        )
        rows = raw.get("data", []) if isinstance(raw, dict) else []
        out = [
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.LIVE,
                market_type=MarketType.LINEAR_PERP if "SWAP" in inst_id else MarketType.SPOT,
                symbol=symbol,
                timeframe=bar.lower(),
                open_time_ms=int(r[0]),
                open=to_decimal(r[1]),
                high=to_decimal(r[2]),
                low=to_decimal(r[3]),
                close=to_decimal(r[4]),
                volume=to_decimal(r[5]),
                is_closed=True,
            )
            for r in rows
            if len(r) >= 6
        ]
        return sorted(out, key=lambda x: x.open_time_ms)

    async def fetch_bybit_history_klines(
        self,
        *,
        symbol_code: str,
        symbol: str,
        interval: str = "1",
        category: str = "linear",
        limit: int = 200,
    ) -> list[NormalizedKline]:
        """拉取 Bybit v5 公开历史 K 线。"""
        raw = await self._get(
            "https://api.bybit.com/v5/market/kline",
            {"category": category, "symbol": symbol_code, "interval": interval, "limit": limit},
        )
        rows = ((raw.get("result") or {}).get("list") or []) if isinstance(raw, dict) else []
        out = [
            NormalizedKline(
                exchange=ExchangeId.BYBIT,
                environment=AccountEnvironment.LIVE,
                market_type=MarketType.SPOT if category == "spot" else MarketType.LINEAR_PERP,
                symbol=symbol,
                timeframe=f"{interval}m" if interval.isdigit() else interval,
                open_time_ms=int(r[0]),
                open=to_decimal(r[1]),
                high=to_decimal(r[2]),
                low=to_decimal(r[3]),
                close=to_decimal(r[4]),
                volume=to_decimal(r[5]),
                is_closed=True,
            )
            for r in rows
            if len(r) >= 6
        ]
        return sorted(out, key=lambda x: x.open_time_ms)

    async def fetch_deribit_dvol_history(
        self,
        *,
        currency: str = "BTC",
        start_ms: int,
        end_ms: int,
        resolution: str = "3600",
    ) -> list[dict[str, Any]]:
        """拉取 Deribit DVOL 波动率指数历史序列。"""
        raw = await self._get(
            "https://www.deribit.com/api/v2/public/get_volatility_index_data",
            {
                "currency": currency.upper(),
                "start_timestamp": start_ms,
                "end_timestamp": end_ms,
                "resolution": resolution,
            },
        )
        rows = ((raw.get("result") or {}).get("data") or []) if isinstance(raw, dict) else []
        return [
            {
                "currency": currency.upper(),
                "ts_ms": int(r[0]),
                "open": _ext_dec(r[1]),
                "high": _ext_dec(r[2]),
                "low": _ext_dec(r[3]),
                "close": _ext_dec(r[4]),
            }
            for r in rows
            if len(r) >= 5
        ]
