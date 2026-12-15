"""基于 Redis 滑动窗口的接口限流器（支持登录/注册/验证码独立配额）。"""

import asyncio
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Coroutine
from typing import Any, Protocol

from alphalynx_shared.exceptions import RateLimitError
from alphalynx_shared.middleware import extract_trusted_client_ip
from fastapi import Request
from redis.asyncio import Redis

from alphalynx_api.deps import ApiSettings


class SlidingWindowBackend(Protocol):
    """滑动窗口限流后端协议。"""

    async def check_and_record(
        self, key: str, *, limit: int, window_seconds: int
    ) -> tuple[bool, int]:
        """返回 (是否放行, 当前窗口内剩余配额)。"""


class RedisSlidingWindowBackend:
    """基于 Redis Sorted Set 的分布式精确滑动窗口限流器。"""

    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client

    async def check_and_record(
        self, key: str, *, limit: int, window_seconds: int
    ) -> tuple[bool, int]:
        now_ms = int(time.time() * 1000)
        window_start_ms = now_ms - window_seconds * 1000
        member = f"{now_ms}:{uuid.uuid4().hex}"

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(key, 0, window_start_ms)
            pipe.zcard(key)
            results = await pipe.execute()

        current_count = int(results[1])
        if current_count >= limit:
            return False, 0

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.zadd(key, {member: now_ms})
            pipe.expire(key, window_seconds + 1)
            await pipe.execute()

        remaining = max(0, limit - current_count - 1)
        return True, remaining


class InMemorySlidingWindowBackend:
    """内存滑动窗口实现（供单元测试或无 Redis 本地调试使用）。"""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check_and_record(
        self, key: str, *, limit: int, window_seconds: int
    ) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                return False, 0
            q.append(now)
            return True, max(0, limit - len(q))


def get_client_ip(request: Request) -> str:
    """按可信反代层数提取客户端真实 IP（防止 X-Forwarded-For 首段伪造）。"""
    settings: ApiSettings | None = getattr(request.app.state, "settings", None)
    hops = int(getattr(settings, "trusted_proxy_hops", 1)) if settings is not None else 1
    direct_ip = request.client.host if request.client is not None else None
    return extract_trusted_client_ip(
        request.headers.get("x-forwarded-for"),
        direct_ip,
        trusted_proxy_hops=hops,
    )


def get_rate_limiter_backend(request: Request) -> SlidingWindowBackend:
    """获取共享限流后端（优先使用 Redis 分布式滑窗，测试无 Redis 时回退内存）。"""
    backend: SlidingWindowBackend | None = getattr(request.app.state, "rate_limiter_backend", None)
    if backend is None:
        redis_client: Redis | None = getattr(request.app.state, "redis", None)
        if redis_client is not None:
            backend = RedisSlidingWindowBackend(redis_client)
        else:
            backend = InMemorySlidingWindowBackend()
        request.app.state.rate_limiter_backend = backend
    return backend


def rate_limit_dependency(
    *,
    scope: str,
    limit: int,
    window_seconds: int,
) -> Callable[[Request], Coroutine[Any, Any, None]]:
    """构造 FastAPI 限流依赖项：超限抛出 RateLimitError (HTTP 429)。"""

    async def _limiter(request: Request) -> None:
        backend = get_rate_limiter_backend(request)

        ip = get_client_ip(request)
        key = f"rl:{scope}:{ip}"
        allowed, _remaining = await backend.check_and_record(
            key, limit=limit, window_seconds=window_seconds
        )
        if not allowed:
            raise RateLimitError(f"操作过于频繁（{scope}），请在 {window_seconds} 秒后重试")

    return _limiter
