"""Centrifugo HTTP API 推送客户端与 Redis Streams → Centrifugo 实时桥接器。

支持：
1. 私有/风控/管理端频道即时零等待推送（保障 P95 < 500ms）。
2. 高频公共行情频道 (public:*) 按 100–250ms 窗口合并最新帧批量推送。
3. 自动计算 exchange_ts → 推送完成 端到端延迟并上报 Prometheus 指标。
"""

import contextlib
import time
from collections.abc import Callable

import httpx
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import to_utc_ms, utc_now

from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import RealtimeEnvelope
from alphalynx_engine.streams.metrics import REALTIME_E2E_LATENCY_MS

logger = get_logger(__name__)


def _extract_exchange_and_ns(env: RealtimeEnvelope) -> tuple[str, str]:
    ns = env.channel.split(":", 1)[0] if ":" in env.channel else "unknown"
    ex = str(env.payload.get("exchange") or "unknown").lower()
    return ex, ns


class CentrifugoPublisher:
    """Centrifugo Server HTTP API 批量/单条实时推送器（含超时、重试、熔断与延迟统计）。"""

    def __init__(
        self,
        *,
        api_url: str,
        api_key: str,
        timeout_seconds: float = 2.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._external_client = http_client
        self._breaker = AsyncCircuitBreaker(
            "centrifugo-http-api",
            failure_threshold=5,
            recovery_timeout_seconds=15.0,
        )
        self._retry_policy = RetryPolicy(max_retries=2, base_delay_seconds=0.05)

    async def publish(self, envelope: RealtimeEnvelope) -> None:
        """推送单条带序列号事件至 Centrifugo 指定频道。"""
        await self.publish_batch([envelope])

    async def publish_batch(self, envelopes: list[RealtimeEnvelope]) -> None:
        """使用 Centrifugo /batch 接口批量推送，并记录端到端延迟指标。"""
        if not envelopes:
            return

        commands = [
            {
                "publish": {
                    "channel": env.channel,
                    "data": env.model_dump(),
                }
            }
            for env in envelopes
        ]
        url = f"{self._api_url}/batch"
        headers = {
            "Content-Type": "application/json",
            "X-API-Key": self._api_key,
        }

        async def _post() -> httpx.Response:
            if self._external_client is not None:
                resp = await self._external_client.post(
                    url, headers=headers, json={"commands": commands}
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
                    resp = await client.post(url, headers=headers, json={"commands": commands})
            resp.raise_for_status()
            return resp

        resp = await execute_with_resilience(
            _post,
            timeout_seconds=self._timeout_seconds,
            retry_policy=self._retry_policy,
            circuit_breaker=self._breaker,
            retry_exceptions=(httpx.TimeoutException, httpx.TransportError, OSError),
        )
        with contextlib.suppress(Exception):
            body = resp.json()
            for idx, reply in enumerate(body.get("replies") or []):
                if isinstance(reply, dict) and reply.get("error"):
                    logger.warning(
                        "centrifugo_publish_reply_error",
                        channel=envelopes[idx].channel if idx < len(envelopes) else "",
                        error=reply.get("error"),
                    )

        pushed_ms = to_utc_ms(utc_now())
        for env in envelopes:
            ex, ns = _extract_exchange_and_ns(env)
            e2e_ms = float(max(0, pushed_ms - env.event_ts_ms))
            REALTIME_E2E_LATENCY_MS.labels(exchange=ex, channel_ns=ns).observe(e2e_ms)


class RealtimeBridge:
    """将 Redis Streams 事件桥接推送至 Centrifugo：支持即时直通或高频公共行情 100-250ms 合并。"""

    def __init__(
        self,
        *,
        bus: RedisEventBus,
        publisher: CentrifugoPublisher,
        group_name: str = "centrifugo-bridge",
        consumer_name: str = "bridge-worker-1",
        public_coalesce_ms: int = 0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if public_coalesce_ms != 0 and not 100 <= public_coalesce_ms <= 250:
            raise ValueError("public_coalesce_ms 必须位于 100~250ms 区间或设为 0 禁用合并")
        self._bus = bus
        self._publisher = publisher
        self._group_name = group_name
        self._consumer_name = consumer_name
        self._coalesce_seconds = public_coalesce_ms / 1000.0
        self._clock = clock or time.monotonic
        self._pending_public: dict[tuple[str, str], RealtimeEnvelope] = {}
        self._last_public_flush_at: float = self._clock()

    async def initialize(self) -> None:
        await self._bus.ensure_consumer_group(self._group_name)

    async def flush_public_buffer(self, *, force: bool = False) -> int:
        """当到达 100-250ms 合并窗口或强制刷新时，将合并后的高频公共行情批量推给 Centrifugo。"""
        if not self._pending_public:
            return 0
        now = self._clock()
        if (
            not force
            and self._coalesce_seconds > 0
            and (now - self._last_public_flush_at) < self._coalesce_seconds
        ):
            return 0
        batch = list(self._pending_public.values())
        self._pending_public.clear()
        self._last_public_flush_at = now
        await self._publisher.publish_batch(batch)
        return len(batch)

    async def forward_once(
        self,
        *,
        count: int = 100,
        block_ms: int = 50,
        flush_public: bool = True,
    ) -> int:
        """拉取一批事件：私有/雷达/管理事件立即发送，高频公共事件按窗口合并后批量发送。"""
        forwarded = 0

        async def _handle(batch: list[RealtimeEnvelope]) -> None:
            nonlocal forwarded
            immediate: list[RealtimeEnvelope] = []
            for item in batch:
                if item.channel.startswith("public:") and self._coalesce_seconds > 0:
                    self._pending_public[(item.channel, item.event_type)] = item
                else:
                    immediate.append(item)

            if immediate:
                await self._publisher.publish_batch(immediate)
                forwarded += len(immediate)
                max_latency = max((item.engine_latency_ms for item in immediate), default=0)
                if max_latency >= 300:
                    logger.warning(
                        "realtime_bridge_latency_elevated",
                        batch_size=len(immediate),
                        max_engine_latency_ms=max_latency,
                    )

        await self._bus.pump_once(
            group_name=self._group_name,
            consumer_name=self._consumer_name,
            handler=_handle,
            count=count,
            block_ms=block_ms,
        )
        if flush_public:
            forwarded += await self.flush_public_buffer(force=False)
        return forwarded


class CoalescingRealtimeBridge(RealtimeBridge):
    """默认开启 150ms 公共行情合并的生产级 Centrifugo 推送服务。"""

    def __init__(
        self,
        *,
        bus: RedisEventBus,
        publisher: CentrifugoPublisher,
        group_name: str = "centrifugo-bridge",
        consumer_name: str = "bridge-worker-1",
        public_coalesce_ms: int = 150,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            bus=bus,
            publisher=publisher,
            group_name=group_name,
            consumer_name=consumer_name,
            public_coalesce_ms=public_coalesce_ms,
            clock=clock,
        )
