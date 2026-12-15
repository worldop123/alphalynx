"""基于 Redis 7 Streams 的异步事件总线。"""

from collections.abc import Awaitable, Callable
from typing import Any

from alphalynx_shared.logging import get_logger
from redis.asyncio import Redis

from alphalynx_engine.realtime.events import RealtimeEnvelope

logger = get_logger(__name__)

DEFAULT_STREAM_KEY = "alphalynx:events:realtime"


class RedisEventBus:
    """Redis Streams 事件发布与消费组读取器。"""

    def __init__(
        self,
        redis_client: Redis,
        *,
        stream_key: str = DEFAULT_STREAM_KEY,
        maxlen: int = 50000,
    ) -> None:
        self._redis = redis_client
        self._stream_key = stream_key
        self._maxlen = maxlen

    async def publish(self, envelope: RealtimeEnvelope) -> str:
        """向 Redis Stream 追加标准实时信封事件，并执行近似长度裁剪。"""
        entry_id = await self._redis.xadd(
            self._stream_key,
            {"envelope": envelope.model_dump_json()},
            maxlen=self._maxlen,
            approximate=True,
        )
        return entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)

    async def ensure_consumer_group(self, group_name: str) -> None:
        """幂等创建 Redis Stream 消费者组。"""
        try:
            await self._redis.xgroup_create(
                name=self._stream_key,
                groupname=group_name,
                id="0-0",
                mkstream=True,
            )
        except Exception as exc:  # noqa: BLE001
            if "BUSYGROUP" not in str(exc):
                raise

    async def read_batch(
        self,
        *,
        group_name: str,
        consumer_name: str,
        count: int = 100,
        block_ms: int = 100,
    ) -> list[tuple[str, RealtimeEnvelope]]:
        """从消费者组读取一批实时事件信封。"""
        records: Any = await self._redis.xreadgroup(
            groupname=group_name,
            consumername=consumer_name,
            streams={self._stream_key: ">"},
            count=count,
            block=block_ms,
        )
        parsed: list[tuple[str, RealtimeEnvelope]] = []
        for _stream, entries in records or []:
            for raw_id, fields in entries:
                entry_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
                raw_json = fields.get(b"envelope") or fields.get("envelope")
                if raw_json is None:
                    continue
                if isinstance(raw_json, bytes):
                    raw_json = raw_json.decode("utf-8")
                parsed.append((entry_id, RealtimeEnvelope.model_validate_json(str(raw_json))))
        return parsed

    async def ack(self, group_name: str, entry_ids: list[str]) -> int:
        """确认已成功处理的 Stream 消息。"""
        if not entry_ids:
            return 0
        acked: int = await self._redis.xack(self._stream_key, group_name, *entry_ids)
        return acked

    async def pump_once(
        self,
        *,
        group_name: str,
        consumer_name: str,
        handler: Callable[[list[RealtimeEnvelope]], Awaitable[None]],
        count: int = 100,
        block_ms: int = 100,
    ) -> int:
        """读取一批消息并交由回调处理后确认 ACK，返回处理条数。"""
        batch = await self.read_batch(
            group_name=group_name,
            consumer_name=consumer_name,
            count=count,
            block_ms=block_ms,
        )
        if not batch:
            return 0
        entry_ids = [item[0] for item in batch]
        envelopes = [item[1] for item in batch]
        await handler(envelopes)
        await self.ack(group_name, entry_ids)
        return len(envelopes)
