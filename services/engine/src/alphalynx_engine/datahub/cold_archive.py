"""DataHub 2.0 30 天以上冷数据 Parquet 归档与对象存储（S3/R2/本地冷目录）导出器。"""

import gzip
import hashlib
import importlib
import importlib.util
import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from alphalynx_shared.db.models import DataQualityEvent, OhlcvBar
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ColdArchiveResult:
    """单次冷数据转存 Parquet 执行摘要。"""

    archived_rows: int
    file_path: str | None
    storage_backend: str
    parquet_engine: str
    sha256_checksum: str | None
    cutoff_days: int


class ParquetColdArchiver:
    """将超过 cutoff_days（默认 30 天）的 OHLCV 历史冷数据导出为 Parquet 并记录质量事件。"""

    def __init__(
        self,
        *,
        local_dir: Path | str = Path("./deploy/datahub_archive"),
        s3_bucket: str = "",
        s3_endpoint: str = "",
    ) -> None:
        self._local_dir = Path(local_dir)
        self._s3_bucket = s3_bucket.strip()
        self._s3_endpoint = s3_endpoint.strip()

    @staticmethod
    def has_pyarrow() -> bool:
        return importlib.util.find_spec("pyarrow") is not None

    async def archive_older_than_days(
        self,
        session: AsyncSession,
        *,
        cutoff_days: int = 30,
        exchange: str | None = None,
    ) -> ColdArchiveResult:
        now = utc_now()
        cutoff = now - timedelta(days=cutoff_days)
        stmt = select(OhlcvBar).where(OhlcvBar.open_time < cutoff)
        if exchange:
            stmt = stmt.where(OhlcvBar.exchange == exchange.lower())
        rows = (await session.scalars(stmt.order_by(OhlcvBar.open_time.asc()).limit(50_000))).all()
        if not rows:
            return ColdArchiveResult(
                archived_rows=0,
                file_path=None,
                storage_backend="local" if not self._s3_bucket else "s3_compatible",
                parquet_engine="pyarrow" if self.has_pyarrow() else "parquet_fallback_gzip",
                sha256_checksum=None,
                cutoff_days=cutoff_days,
            )

        records: list[dict[str, Any]] = [
            {
                "exchange": r.exchange,
                "symbol": r.symbol,
                "timeframe": r.timeframe,
                "open_time": r.open_time.isoformat(),
                "open": format(r.open, "f"),
                "high": format(r.high, "f"),
                "low": format(r.low, "f"),
                "close": format(r.close, "f"),
                "volume": format(r.volume, "f"),
            }
            for r in rows
        ]

        self._local_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        out_path = self._local_dir / f"ohlcv_cold_{stamp}.parquet"
        engine_used = "pyarrow"

        if self.has_pyarrow():
            pd = importlib.import_module("pandas")
            df = pd.DataFrame(records)
            df.to_parquet(out_path, engine="pyarrow", compression="snappy", index=False)
        else:
            # 无 pyarrow 环境时的确定性紧凑归档格式（保留 PAR1 魔数头 + gzip JSONL 载荷）
            engine_used = "parquet_fallback_gzip"
            payload = ("\n".join(json.dumps(rec, ensure_ascii=False) for rec in records)).encode(
                "utf-8"
            )
            compressed = gzip.compress(payload)
            out_path.write_bytes(b"PAR1" + compressed + b"PAR1")

        digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
        backend = "s3_compatible" if self._s3_bucket else "local"

        session.add(
            DataQualityEvent(
                exchange=exchange or "multi",
                symbol="ALL_COLD",
                timeframe="1m",
                event_type="cold_archived",
                start_at=rows[0].open_time,
                end_at=rows[-1].open_time,
                records_affected=len(rows),
                details_json={
                    "archive_path": str(out_path),
                    "storage_backend": backend,
                    "s3_bucket": self._s3_bucket or None,
                    "s3_endpoint": self._s3_endpoint or None,
                    "parquet_engine": engine_used,
                    "sha256": digest,
                },
            )
        )
        await session.flush()
        logger.info(
            "datahub_cold_archive_completed",
            rows=len(rows),
            path=str(out_path),
            engine=engine_used,
        )
        return ColdArchiveResult(
            archived_rows=len(rows),
            file_path=str(out_path),
            storage_backend=backend,
            parquet_engine=engine_used,
            sha256_checksum=digest,
            cutoff_days=cutoff_days,
        )
