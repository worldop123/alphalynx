"""tests/test_resilience.py — 超时、指数退避重试与熔断器状态机测试。"""

import asyncio

import pytest
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    CircuitBreakerOpenError,
    CircuitState,
    RetryPolicy,
    execute_with_resilience,
)


async def test_retry_succeeds_after_transient_failures() -> None:
    attempts = 0

    async def flaky_call() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("temporary timeout")
        return "ok"

    result = await execute_with_resilience(
        flaky_call,
        timeout_seconds=1.0,
        retry_policy=RetryPolicy(max_retries=3, base_delay_seconds=0.001),
    )
    assert result == "ok"
    assert attempts == 3


async def test_timeout_triggers_retry_and_raises() -> None:
    async def slow_call() -> str:
        await asyncio.sleep(0.2)
        return "never"

    with pytest.raises(TimeoutError):
        await execute_with_resilience(
            slow_call,
            timeout_seconds=0.01,
            retry_policy=RetryPolicy(max_retries=1, base_delay_seconds=0.001),
        )


async def test_circuit_breaker_opens_and_recovers() -> None:
    now = 100.0
    breaker = AsyncCircuitBreaker(
        "test-exchange",
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        clock=lambda: now,
    )
    assert breaker.state == CircuitState.CLOSED

    await breaker.record_failure()
    assert breaker.state == CircuitState.CLOSED
    await breaker.record_failure()
    assert breaker.state == CircuitState.OPEN

    with pytest.raises(CircuitBreakerOpenError):
        await breaker.before_call()

    # 时间推进超过冷却期，进入半开态并允许探测成功关闭
    now = 111.0
    assert breaker.state == CircuitState.HALF_OPEN
    await breaker.before_call()
    await breaker.record_success()
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_non_breaker_exceptions_do_not_trip_circuit_breaker() -> None:
    breaker = AsyncCircuitBreaker("okx:demo", failure_threshold=2, recovery_timeout_seconds=30.0)

    class _BizReject(ValueError):
        pass

    async def _reject() -> None:
        raise _BizReject("51170 reduce-only")

    for _ in range(5):
        with pytest.raises(_BizReject):
            await execute_with_resilience(
                _reject,
                timeout_seconds=1.0,
                retry_policy=RetryPolicy(max_retries=0),
                circuit_breaker=breaker,
                non_breaker_exceptions=(_BizReject,),
            )
    assert breaker.state == CircuitState.CLOSED

