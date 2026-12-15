"""历史 K 线与资金费率批量下载器（支持每批独立事务提交与断点续传）。"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alphalynx_shared.db.models import DownloadCheckpoint
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import from_utc_ms, to_utc_ms
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.market_data.quality import timeframe_to_ms
from alphalynx_engine.market_data.storage import MarketDataStore

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """单次历史数据批量下载任务执行结果。"""

    exchange: str
    symbol: str
    data_type: str
    timeframe: str
    records_downloaded: int
    last_synced_ms: int
    resumed_from_ms: int | None
    completed: bool


class HistoricalDataDownloader:
    """历史 K 线与资金费率下载器（基于 market_download_checkpoints 支持断点续传）。"""

    def __init__(
        self,
        *,
        store: MarketDataStore,
        session_factory: async_sessionmaker[AsyncSession],
        batch_limit: int = 500,
    ) -> None:
        if batch_limit <= 0:
            raise ValueError("batch_limit 必须大于 0")
        self._store = store
        self._session_factory = session_factory
        self._batch_limit = batch_limit

    async def _load_or_init_checkpoint(
        self,
        *,
        exchange: str,
        symbol: str,
        data_type: str,
        timeframe: str,
        initial_start_ms: int,
    ) -> tuple[int | None, int]:
        async with self._session_factory() as session, session.begin():
            row = await session.scalar(
                select(DownloadCheckpoint).where(
                    DownloadCheckpoint.exchange == exchange,
                    DownloadCheckpoint.symbol == symbol,
                    DownloadCheckpoint.data_type == data_type,
                    DownloadCheckpoint.timeframe == timeframe,
                )
            )
            if row is not None:
                resumed = row.last_synced_ms if row.last_synced_ms > 0 else None
                return resumed, row.records_count

            session.add(
                DownloadCheckpoint(
                    exchange=exchange,
                    symbol=symbol,
                    data_type=data_type,
                    timeframe=timeframe,
                    last_synced_ms=0,
                    earliest_ms=initial_start_ms,
                    records_count=0,
                    status="in_progress",
                )
            )
            return None, 0

    async def _update_checkpoint(
        self,
        *,
        exchange: str,
        symbol: str,
        data_type: str,
        timeframe: str,
        last_synced_ms: int | None = None,
        added_records: int = 0,
        status: str = "in_progress",
        error_message: str | None = None,
    ) -> int:
        async with self._session_factory() as session, session.begin():
            row = await session.scalar(
                select(DownloadCheckpoint).where(
                    DownloadCheckpoint.exchange == exchange,
                    DownloadCheckpoint.symbol == symbol,
                    DownloadCheckpoint.data_type == data_type,
                    DownloadCheckpoint.timeframe == timeframe,
                )
            )
            assert row is not None
            if last_synced_ms is not None:
                row.last_synced_ms = last_synced_ms
            row.records_count += added_records
            row.status = status
            row.error_message = error_message
            return row.last_synced_ms

    async def download_ohlcv(
        self,
        *,
        adapter: ExchangeAdapter,
        symbol: str,
        timeframe: str,
        start_time: datetime,
        end_time: datetime,
        on_batch: Callable[[int, int], Any] | None = None,
    ) -> DownloadResult:
        """按时间区间分批下载历史 K 线并独立提交每批进度，中断后自动断点续传。"""
        ex = adapter.exchange
        start_ms = to_utc_ms(start_time)
        end_ms = to_utc_ms(end_time)
        if end_ms < start_ms:
            raise ValueError("end_time 不能早于 start_time")

        tf_ms = timeframe_to_ms(timeframe)
        resumed_ms, _ = await self._load_or_init_checkpoint(
            exchange=ex,
            symbol=symbol,
            data_type="ohlcv",
            timeframe=timeframe,
            initial_start_ms=start_ms,
        )
        cursor_ms = max(start_ms, resumed_ms + tf_ms) if resumed_ms is not None else start_ms
        last_synced = resumed_ms or 0
        total_written = 0

        try:
            while cursor_ms <= end_ms:
                bars = await adapter.fetch_ohlcv(
                    symbol,
                    timeframe,
                    since=from_utc_ms(cursor_ms),
                    limit=self._batch_limit,
                )
                in_range = [b for b in bars if cursor_ms <= to_utc_ms(b.timestamp) <= end_ms]
                if not in_range:
                    break

                last_bar_ms = to_utc_ms(in_range[-1].timestamp)
                async with self._session_factory() as session, session.begin():
                    written = await self._store.upsert_ohlcv_bars(
                        session,
                        exchange=ex,
                        symbol=symbol,
                        timeframe=timeframe,
                        candles=in_range,
                        is_closed=True,
                    )
                    cp = await session.scalar(
                        select(DownloadCheckpoint).where(
                            DownloadCheckpoint.exchange == ex,
                            DownloadCheckpoint.symbol == symbol,
                            DownloadCheckpoint.data_type == "ohlcv",
                            DownloadCheckpoint.timeframe == timeframe,
                        )
                    )
                    if cp is not None:
                        cp.last_synced_ms = last_bar_ms
                        cp.records_count += written
                        cp.status = "in_progress"
                        cp.error_message = None

                last_synced = last_bar_ms
                total_written += written
                if on_batch is not None:
                    on_batch(total_written, last_bar_ms)

                next_cursor = last_bar_ms + tf_ms
                if next_cursor <= cursor_ms:
                    break
                cursor_ms = next_cursor
                if len(bars) < self._batch_limit:
                    break

            await self._update_checkpoint(
                exchange=ex,
                symbol=symbol,
                data_type="ohlcv",
                timeframe=timeframe,
                status="completed",
            )
        except Exception as exc:
            await self._update_checkpoint(
                exchange=ex,
                symbol=symbol,
                data_type="ohlcv",
                timeframe=timeframe,
                status="failed",
                error_message=f"{type(exc).__name__}: {exc}",
            )
            logger.warning(
                "historical_ohlcv_download_interrupted",
                exchange=ex,
                symbol=symbol,
                timeframe=timeframe,
                last_synced_ms=last_synced,
                error_type=type(exc).__name__,
            )
            raise

        return DownloadResult(
            exchange=ex,
            symbol=symbol,
            data_type="ohlcv",
            timeframe=timeframe,
            records_downloaded=total_written,
            last_synced_ms=last_synced,
            resumed_from_ms=resumed_ms,
            completed=True,
        )

    async def download_funding_history(
        self,
        *,
        adapter: ExchangeAdapter,
        symbol: str,
        start_time: datetime,
        end_time: datetime,
    ) -> DownloadResult:
        """分批下载历史资金费率并独立提交进度，支持断点续传。"""
        ex = adapter.exchange
        start_ms = to_utc_ms(start_time)
        end_ms = to_utc_ms(end_time)
        if end_ms < start_ms:
            raise ValueError("end_time 不能早于 start_time")

        resumed_ms, _ = await self._load_or_init_checkpoint(
            exchange=ex,
            symbol=symbol,
            data_type="funding_rate",
            timeframe="",
            initial_start_ms=start_ms,
        )
        cursor_ms = max(start_ms, resumed_ms + 1) if resumed_ms is not None else start_ms
        last_synced = resumed_ms or 0
        total_written = 0

        try:
            while cursor_ms <= end_ms:
                items = await adapter.fetch_funding_history(
                    symbol,
                    since=from_utc_ms(cursor_ms),
                    limit=self._batch_limit,
                )
                in_range = [it for it in items if cursor_ms <= to_utc_ms(it.timestamp) <= end_ms]
                if not in_range:
                    break

                last_ts_ms = to_utc_ms(in_range[-1].timestamp)
                async with self._session_factory() as session, session.begin():
                    written = await self._store.upsert_funding_rates(
                        session,
                        exchange=ex,
                        symbol=symbol,
                        records=[
                            {
                                "funding_time": it.timestamp,
                                "funding_rate": it.funding_rate,
                            }
                            for it in in_range
                        ],
                    )
                    cp = await session.scalar(
                        select(DownloadCheckpoint).where(
                            DownloadCheckpoint.exchange == ex,
                            DownloadCheckpoint.symbol == symbol,
                            DownloadCheckpoint.data_type == "funding_rate",
                            DownloadCheckpoint.timeframe == "",
                        )
                    )
                    if cp is not None:
                        cp.last_synced_ms = last_ts_ms
                        cp.records_count += written
                        cp.status = "in_progress"
                        cp.error_message = None

                last_synced = last_ts_ms
                total_written += written
                if len(items) < self._batch_limit:
                    break
                cursor_ms = last_ts_ms + 1

            await self._update_checkpoint(
                exchange=ex,
                symbol=symbol,
                data_type="funding_rate",
                timeframe="",
                status="completed",
            )
        except Exception as exc:
            await self._update_checkpoint(
                exchange=ex,
                symbol=symbol,
                data_type="funding_rate",
                timeframe="",
                status="failed",
                error_message=f"{type(exc).__name__}: {exc}",
            )
            raise

        return DownloadResult(
            exchange=ex,
            symbol=symbol,
            data_type="funding_rate",
            timeframe="",
            records_downloaded=total_written,
            last_synced_ms=last_synced,
            resumed_from_ms=resumed_ms,
            completed=True,
        )
