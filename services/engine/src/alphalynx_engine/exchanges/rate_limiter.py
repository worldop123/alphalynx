"""双维度异步令牌桶限流器：交易所级（IP/全局配额）+ API Key 级（单凭证配额）。"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class RateLimitSpec:
    """令牌桶容量与每秒补充速率配置。"""

    capacity: float
    refill_per_second: float


class TokenBucket:
    """协程安全的异步令牌桶。"""

    def __init__(
        self,
        *,
        capacity: float,
        refill_per_second: float,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if capacity <= 0 or refill_per_second <= 0:
            raise ValueError("令牌桶 capacity 与 refill_per_second 必须 > 0")
        self.capacity = capacity
        self.refill_per_second = refill_per_second
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or asyncio.sleep
        self._tokens = capacity
        self._last_refill = self._clock()
        self._lock = asyncio.Lock()

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_refill)
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_second)
            self._last_refill = now

    async def acquire(self, weight: float = 1.0) -> float:
        """获取指定权重令牌；不足时异步等待直至补满，返回总等待秒数。"""
        if weight <= 0:
            raise ValueError("weight 必须大于 0")
        if weight > self.capacity:
            raise ValueError(f"单次请求权重 {weight} 超过桶最大容量 {self.capacity}")

        waited = 0.0
        while True:
            sleep_for = 0.0
            async with self._lock:
                now = self._clock()
                self._refill(now)
                if self._tokens >= weight:
                    self._tokens -= weight
                    return waited
                deficit = weight - self._tokens
                sleep_for = deficit / self.refill_per_second

            await self._sleep(sleep_for)
            waited += sleep_for


# 各交易所保守默认令牌桶预算（兼顾公共行情与私有下单权重）
DEFAULT_EXCHANGE_SPECS: dict[str, RateLimitSpec] = {
    "okx": RateLimitSpec(capacity=20.0, refill_per_second=10.0),
    "binance": RateLimitSpec(capacity=60.0, refill_per_second=20.0),
    "bybit": RateLimitSpec(capacity=50.0, refill_per_second=20.0),
    "bitget": RateLimitSpec(capacity=20.0, refill_per_second=10.0),
    "deribit": RateLimitSpec(capacity=20.0, refill_per_second=10.0),
}

DEFAULT_KEY_SPECS: dict[str, RateLimitSpec] = {
    "okx": RateLimitSpec(capacity=15.0, refill_per_second=7.0),
    "binance": RateLimitSpec(capacity=30.0, refill_per_second=10.0),
    "bybit": RateLimitSpec(capacity=30.0, refill_per_second=12.0),
    "bitget": RateLimitSpec(capacity=15.0, refill_per_second=7.0),
    "deribit": RateLimitSpec(capacity=15.0, refill_per_second=7.0),
}


class DualRateLimiter:
    """双维度令牌桶限流器：同时约束交易所维度的全局速率与单 API Key 速率。"""

    def __init__(
        self,
        *,
        exchange_specs: dict[str, RateLimitSpec] | None = None,
        key_specs: dict[str, RateLimitSpec] | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._exchange_specs = exchange_specs or DEFAULT_EXCHANGE_SPECS
        self._key_specs = key_specs or DEFAULT_KEY_SPECS
        self._clock = clock
        self._sleep = sleep_fn
        self._exchange_buckets: dict[tuple[str, str], TokenBucket] = {}
        self._key_buckets: dict[tuple[str, str, str], TokenBucket] = {}
        self._guard = asyncio.Lock()

    async def _get_exchange_bucket(self, exchange: str, env: str) -> TokenBucket:
        key = (exchange, env)
        async with self._guard:
            bucket = self._exchange_buckets.get(key)
            if bucket is None:
                spec = self._exchange_specs.get(
                    exchange, RateLimitSpec(capacity=20.0, refill_per_second=10.0)
                )
                bucket = TokenBucket(
                    capacity=spec.capacity,
                    refill_per_second=spec.refill_per_second,
                    clock=self._clock,
                    sleep_fn=self._sleep,
                )
                self._exchange_buckets[key] = bucket
            return bucket

    async def _get_key_bucket(
        self,
        exchange: str,
        env: str,
        key_fingerprint: str,
    ) -> TokenBucket:
        key = (exchange, env, key_fingerprint)
        async with self._guard:
            bucket = self._key_buckets.get(key)
            if bucket is None:
                spec = self._key_specs.get(
                    exchange, RateLimitSpec(capacity=15.0, refill_per_second=8.0)
                )
                bucket = TokenBucket(
                    capacity=spec.capacity,
                    refill_per_second=spec.refill_per_second,
                    clock=self._clock,
                    sleep_fn=self._sleep,
                )
                self._key_buckets[key] = bucket
            return bucket

    async def acquire(
        self,
        *,
        exchange: str,
        env: str,
        key_fingerprint: str | None = None,
        weight: float = 1.0,
    ) -> float:
        """先获取交易所全局维度配额，再获取（若提供）API Key 维度配额。"""
        ex = exchange.strip().lower()
        norm_env = env.strip().lower()
        total_wait = 0.0

        ex_bucket = await self._get_exchange_bucket(ex, norm_env)
        total_wait += await ex_bucket.acquire(weight=weight)

        if key_fingerprint:
            key_bucket = await self._get_key_bucket(ex, norm_env, key_fingerprint)
            total_wait += await key_bucket.acquire(weight=weight)

        return total_wait


_GLOBAL_LIMITER: DualRateLimiter | None = None


def get_global_rate_limiter() -> DualRateLimiter:
    """获取进程级共享的双维度限流器实例。"""
    global _GLOBAL_LIMITER
    if _GLOBAL_LIMITER is None:
        _GLOBAL_LIMITER = DualRateLimiter()
    return _GLOBAL_LIMITER
