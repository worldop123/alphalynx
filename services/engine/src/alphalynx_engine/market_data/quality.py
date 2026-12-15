"""公共行情数据质量检查模块：K 线时间戳断档检测与 Decimal 价格异常跳变告警。"""

from dataclasses import dataclass
from decimal import Decimal

from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ZERO

from alphalynx_engine.market_data.metrics import MARKET_QUALITY_ANOMALIES_TOTAL

logger = get_logger(__name__)

_TIMEFRAME_UNIT_MS: dict[str, int] = {
    "s": 1_000,
    "m": 60_000,
    "h": 3_600_000,
    "d": 86_400_000,
    "w": 604_800_000,
}


def timeframe_to_ms(timeframe: str) -> int:
    """将标准周期字符串（如 1m / 5m / 1h / 1d / 1w）转换为毫秒间隔。"""
    cleaned = timeframe.strip()
    if len(cleaned) < 2:
        raise ValueError(f"非法的 K 线周期格式: {timeframe!r}")
    unit = cleaned[-1].lower()
    if unit not in _TIMEFRAME_UNIT_MS:
        raise ValueError(f"不支持的 K 线周期单位: {timeframe!r}")
    count = int(cleaned[:-1])
    if count <= 0:
        raise ValueError(f"K 线周期数值必须大于 0: {timeframe!r}")
    return count * _TIMEFRAME_UNIT_MS[unit]


@dataclass(frozen=True, slots=True)
class QualityAnomaly:
    """数据质量检查发现的异常事件。"""

    anomaly_type: str  # timestamp_gap | price_spike
    exchange: str
    symbol: str
    timeframe: str | None
    expected_ms: int | None = None
    actual_ms: int | None = None
    prev_price: Decimal | None = None
    curr_price: Decimal | None = None
    jump_ratio: Decimal | None = None


class DataQualityChecker:
    """行情数据质量守护器：检测时间戳断档与价格异常跳变（纯 Decimal 计算）。"""

    def __init__(self, *, max_jump_ratio: Decimal = Decimal("0.25")) -> None:
        if max_jump_ratio <= ZERO:
            raise ValueError("max_jump_ratio 必须大于 0")
        self._max_jump_ratio = max_jump_ratio
        self._last_kline_ts: dict[tuple[str, str, str], int] = {}
        self._last_price: dict[tuple[str, str, str], Decimal] = {}

    def check_kline_timestamp(
        self,
        *,
        exchange: str,
        symbol: str,
        timeframe: str,
        open_time_ms: int,
    ) -> QualityAnomaly | None:
        """检查 K 线时间戳连续性；若出现断档返回 QualityAnomaly（含应补齐区间）。"""
        interval_ms = timeframe_to_ms(timeframe)
        key = (exchange, symbol, timeframe)
        prev_ms = self._last_kline_ts.get(key)
        self._last_kline_ts[key] = (
            max(prev_ms, open_time_ms) if prev_ms is not None else open_time_ms
        )

        if prev_ms is None:
            return None
        expected_next_ms = prev_ms + interval_ms
        if open_time_ms > expected_next_ms:
            MARKET_QUALITY_ANOMALIES_TOTAL.labels(
                exchange=exchange,
                anomaly_type="timestamp_gap",
            ).inc()
            logger.warning(
                "market_data_kline_timestamp_gap",
                exchange=exchange,
                symbol=symbol,
                timeframe=timeframe,
                expected_ms=expected_next_ms,
                actual_ms=open_time_ms,
            )
            return QualityAnomaly(
                anomaly_type="timestamp_gap",
                exchange=exchange,
                symbol=symbol,
                timeframe=timeframe,
                expected_ms=expected_next_ms,
                actual_ms=open_time_ms,
            )
        return None

    def check_price_spike(
        self,
        *,
        exchange: str,
        symbol: str,
        price: Decimal,
        data_type: str = "ticker",
    ) -> QualityAnomaly | None:
        """检查单跳价格相对上一笔波动率是否超过阈值。"""
        if price <= ZERO:
            return None
        key = (exchange, symbol, data_type)
        prev_price = self._last_price.get(key)
        self._last_price[key] = price

        if prev_price is None or prev_price <= ZERO:
            return None
        jump_ratio = abs(price - prev_price) / prev_price
        if jump_ratio > self._max_jump_ratio:
            MARKET_QUALITY_ANOMALIES_TOTAL.labels(
                exchange=exchange,
                anomaly_type="price_spike",
            ).inc()
            logger.warning(
                "market_data_price_spike_detected",
                exchange=exchange,
                symbol=symbol,
                data_type=data_type,
                prev_price=str(prev_price),
                curr_price=str(price),
                jump_ratio=str(jump_ratio),
            )
            return QualityAnomaly(
                anomaly_type="price_spike",
                exchange=exchange,
                symbol=symbol,
                timeframe=None,
                prev_price=prev_price,
                curr_price=price,
                jump_ratio=jump_ratio,
            )
        return None
