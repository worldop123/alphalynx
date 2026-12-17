"""外部调用韧性组件：超时控制、指数退避重试、熔断器（Circuit Breaker）。"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from alphalynx_shared.logging import get_logger

logger = get_logger(__name__)


class CircuitState(StrEnum):
    """熔断器三态模型。"""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreakerOpenError(RuntimeError):
    """当熔断器处于 OPEN 状态时拒绝外部请求抛出的异常。"""


@dataclass(slots=True)
class RetryPolicy:
    """指数退避重试策略参数。"""

    max_retries: int = 3
    base_delay_seconds: float = 0.25
    max_delay_seconds: float = 8.0
    jitter_ratio: float = 0.2


class AsyncCircuitBreaker:
    """协程安全的异步熔断器。"""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold 必须 >= 1")
        if recovery_timeout_seconds <= 0:
            raise ValueError("recovery_timeout_seconds 必须 > 0")
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = recovery_timeout_seconds
        self._clock = clock or time.monotonic
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: float | None = None
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        """获取当前熔断器状态（若冷却时间已过则反映 HALF_OPEN）。"""
        if (
            self._state == CircuitState.OPEN
            and self._opened_at is not None
            and (self._clock() - self._opened_at) >= self.recovery_timeout_seconds
        ):
            return CircuitState.HALF_OPEN
        return self._state

    async def before_call(self) -> None:
        """调用前检查熔断器是否允许放行。"""
        async with self._lock:
            current = self.state
            if current == CircuitState.OPEN:
                raise CircuitBreakerOpenError(f"熔断器 [{self.name}] 处于开启状态，已阻断外部调用")
            if current == CircuitState.HALF_OPEN and self._state == CircuitState.OPEN:
                self._state = CircuitState.HALF_OPEN
                logger.info("circuit_breaker_half_open", breaker=self.name)

    async def record_success(self) -> None:
        """记录调用成功，重置计数并关闭熔断器。"""
        async with self._lock:
            if self._state != CircuitState.CLOSED or self._failure_count > 0:
                logger.info("circuit_breaker_closed", breaker=self.name)
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._opened_at = None

    async def record_failure(self) -> None:
        """记录调用失败，达到阈值后触发熔断。"""
        async with self._lock:
            self._failure_count += 1
            if (
                self._state == CircuitState.HALF_OPEN
                or self._failure_count >= self.failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                logger.warning(
                    "circuit_breaker_opened",
                    breaker=self.name,
                    failure_count=self._failure_count,
                )


async def execute_with_resilience[T](
    func: Callable[[], Awaitable[T]],
    *,
    timeout_seconds: float,
    retry_policy: RetryPolicy | None = None,
    circuit_breaker: AsyncCircuitBreaker | None = None,
    retry_exceptions: tuple[type[BaseException], ...] = (
        TimeoutError,
        asyncio.TimeoutError,
        OSError,
    ),
    non_breaker_exceptions: tuple[type[BaseException], ...] = (),
) -> T:
    """统一包装外部异步调用：熔断校验 + 单次超时 + 指数退避重试。"""
    policy = retry_policy or RetryPolicy()
    attempt = 0

    while True:
        if circuit_breaker is not None:
            await circuit_breaker.before_call()

        try:
            result = await asyncio.wait_for(func(), timeout=timeout_seconds)
        except CircuitBreakerOpenError:
            raise
        except retry_exceptions as exc:
            if circuit_breaker is not None:
                await circuit_breaker.record_failure()
            if attempt >= policy.max_retries:
                raise
            delay = min(
                policy.max_delay_seconds,
                policy.base_delay_seconds * (2**attempt),
            )
            jitter = delay * policy.jitter_ratio * random.uniform(-1.0, 1.0)  # noqa: S311
            sleep_seconds = max(0.0, delay + jitter)
            logger.warning(
                "external_call_retry",
                attempt=attempt + 1,
                max_retries=policy.max_retries,
                sleep_seconds=round(sleep_seconds, 3),
                error_type=type(exc).__name__,
            )
            attempt += 1
            await asyncio.sleep(sleep_seconds)
        except non_breaker_exceptions:
            raise
        except BaseException:
            if circuit_breaker is not None:
                await circuit_breaker.record_failure()
            raise
        else:
            if circuit_breaker is not None:
                await circuit_breaker.record_success()
            return result
