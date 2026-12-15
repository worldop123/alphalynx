"""实时推送事件信封、频道命名规范与单调序列号追踪器。"""

import asyncio
from collections import defaultdict
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import to_utc_ms, utc_now
from pydantic import BaseModel, Field


def sanitize_symbol_for_channel(symbol: str) -> str:
    """将 BTC/USDT:USDT 转为 Centrifugo 合法频道段 BTC-USDT-USDT。"""
    return symbol.replace("/", "-").replace(":", "-")


def channel_for_public_ticker(exchange: str, symbol: str) -> str:
    return f"public:ticker.{exchange}.{sanitize_symbol_for_channel(symbol)}"


def channel_for_public_kline(exchange: str, symbol: str, timeframe: str) -> str:
    return f"public:kline.{exchange}.{sanitize_symbol_for_channel(symbol)}.{timeframe}"


def channel_for_public_orderbook(exchange: str, symbol: str) -> str:
    return f"public:orderbook.{exchange}.{sanitize_symbol_for_channel(symbol)}"


def channel_for_user(user_id: str) -> str:
    return f"user:{user_id}"


def channel_for_bot(bot_id: str) -> str:
    return f"bot:{bot_id}"


def channel_for_admin(topic: str = "risk") -> str:
    return f"admin:{topic}"


def serialize_decimal_payload(obj: Any) -> Any:
    """将包含 Decimal/datetime/Dataclass 的领域对象无损转为 JSON 安全结构。"""
    if isinstance(obj, Decimal):
        return format(obj, "f")
    if isinstance(obj, datetime):
        return obj.isoformat()
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: serialize_decimal_payload(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): serialize_decimal_payload(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize_decimal_payload(item) for item in obj]
    return obj


class RealtimeEnvelope(BaseModel):
    """带序列号与延迟打点的实时推送标准信封。"""

    seq: int = Field(ge=1, description="频道内单调递增序列号，用于浏览器端断档检测")
    channel: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    environment: AccountEnvironment
    is_simulated: bool
    event_ts_ms: int = Field(ge=0)
    published_ts_ms: int = Field(ge=0)
    trace_id: str | None = None
    payload: dict[str, Any]

    @property
    def engine_latency_ms(self) -> int:
        """事件产生到引擎发出之间的延迟（毫秒）。"""
        return max(0, self.published_ts_ms - self.event_ts_ms)


class ChannelSequenceTracker:
    """跨进程（Redis INCR）与单测兜底异步安全的频道单调递增序列号分配器。"""

    def __init__(self, redis_client: Any = None) -> None:
        self._redis = redis_client
        self._counters: dict[str, int] = defaultdict(int)
        self._lock = asyncio.Lock()

    async def next_seq(self, channel: str) -> int:
        if self._redis is not None and hasattr(self._redis, "incr"):
            try:
                val = await self._redis.incr(f"realtime:seq:{channel}")
                return int(val)
            except Exception:
                pass
        async with self._lock:
            self._counters[channel] += 1
            return self._counters[channel]

    async def build_envelope(
        self,
        *,
        channel: str,
        event_type: str,
        environment: AccountEnvironment,
        event_ts_ms: int,
        payload: Any,
        trace_id: str | None = None,
    ) -> RealtimeEnvelope:
        seq = await self.next_seq(channel)
        now_ms = to_utc_ms(utc_now())
        serialized = serialize_decimal_payload(payload)
        if not isinstance(serialized, dict):
            serialized = {"value": serialized}
        return RealtimeEnvelope(
            seq=seq,
            channel=channel,
            event_type=event_type,
            environment=environment,
            is_simulated=(environment != AccountEnvironment.LIVE),
            event_ts_ms=event_ts_ms,
            published_ts_ms=now_ms,
            trace_id=trace_id,
            payload=serialized,
        )
