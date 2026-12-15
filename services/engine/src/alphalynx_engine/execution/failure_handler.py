"""执行失败分类处理与恢复决策（重试、降级或放弃并告警）。"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from alphalynx_engine.exchanges.exceptions import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeMaintenanceError,
    ExchangeNetworkError,
    ExchangeRateLimitError,
    InsufficientBalanceError,
    InvalidPrecisionError,
    MinNotionalError,
    OrderNotFoundError,
)
from alphalynx_engine.risk.shield import RiskTokenVerificationError


class FailureAction(StrEnum):
    """失败后采取的统一处理动作。"""

    RETRY = "retry"  # 网络超时/限流/维护：指数退避并优先做 client_order_id 幂等检查
    DEGRADE = "degrade"  # 精度/Post-Only 穿盘拒绝：自动降级参数或转换订单类型
    ABORT = "abort"  # 余额不足/风控拦截/鉴权失败/低于最小下单额：放弃并发送高优先级告警


@dataclass(frozen=True, slots=True)
class FailureHandlingDecision:
    """单次执行异常的分类及处置策略输出。"""

    action: FailureAction
    reason: str
    error_type: str
    backoff_seconds: float = 0.0
    check_idempotency_before_retry: bool = True
    alert_severity: str = "warning"  # info | warning | critical
    degrade_strategy: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def _is_post_only_reject(exc: Exception) -> bool:
    msg = str(exc).lower()
    raw = str(getattr(exc, "raw_code", "") or "").lower()
    return (
        "post only" in msg
        or "post_only" in msg
        or "post-only" in msg
        or "immediately match" in msg
        or "51006" in raw
        or "-5022" in raw
    )


class ExecutionFailureClassifier:
    """按异常类型决策重试（指数退避）、降级或放弃并触发告警。"""

    def __init__(
        self,
        *,
        max_retries: int = 3,
        base_delay_seconds: float = 0.25,
        max_delay_seconds: float = 5.0,
    ) -> None:
        self._max_retries = max_retries
        self._base_delay = base_delay_seconds
        self._max_delay = max_delay_seconds

    def _compute_backoff(self, attempt: int) -> float:
        delay = self._base_delay * (2**attempt)
        return float(min(self._max_delay, delay))

    def classify(
        self,
        exc: Exception,
        *,
        attempt: int = 0,
        allow_post_only_degrade: bool = True,
    ) -> FailureHandlingDecision:
        """根据异常实例与当前重试次数产出处置决策。"""
        err_name = type(exc).__name__

        # 1. 风控未授权/余额/最小下单额/鉴权错误：严禁重试，直接放弃并告警
        if isinstance(exc, RiskTokenVerificationError):
            return FailureHandlingDecision(
                action=FailureAction.ABORT,
                reason=f"风控令牌校验未通过: {exc}",
                error_type=err_name,
                alert_severity="critical",
            )
        if isinstance(exc, (ExchangeAuthError, InsufficientBalanceError, MinNotionalError)):
            severity = "critical" if isinstance(exc, ExchangeAuthError) else "warning"
            return FailureHandlingDecision(
                action=FailureAction.ABORT,
                reason=str(exc),
                error_type=err_name,
                alert_severity=severity,
            )

        # 2. 精度错或 Post-Only 立即成交被拒：触发降级（对齐精度 / 改挂普通限价或 IOC）
        if isinstance(exc, InvalidPrecisionError):
            return FailureHandlingDecision(
                action=FailureAction.DEGRADE,
                reason=f"精度校验异常，触发自动重新取整降级: {exc}",
                error_type=err_name,
                alert_severity="warning",
                degrade_strategy="realign_precision",
            )
        if allow_post_only_degrade and _is_post_only_reject(exc):
            return FailureHandlingDecision(
                action=FailureAction.DEGRADE,
                reason="Post-Only 委托穿盘被拒，降级为普通限价单或 IOC",
                error_type=err_name,
                alert_severity="info",
                degrade_strategy="fallback_to_ioc_or_limit",
            )

        # 3. 限流、网络超时、交易所维护：若未耗尽重试次数则指数退避重试
        if isinstance(
            exc,
            (
                ExchangeRateLimitError,
                ExchangeNetworkError,
                ExchangeMaintenanceError,
                TimeoutError,
                ConnectionError,
            ),
        ) or getattr(exc, "retryable", False):
            if attempt < self._max_retries:
                return FailureHandlingDecision(
                    action=FailureAction.RETRY,
                    reason=f"可恢复网络/限流/维护异常（第 {attempt + 1} 次重试）: {exc}",
                    error_type=err_name,
                    backoff_seconds=self._compute_backoff(attempt),
                    check_idempotency_before_retry=True,
                    alert_severity="info",
                )
            return FailureHandlingDecision(
                action=FailureAction.ABORT,
                reason=f"达到最大重试次数 ({self._max_retries}) 后仍失败: {exc}",
                error_type=err_name,
                alert_severity="critical",
            )

        if isinstance(exc, OrderNotFoundError):
            return FailureHandlingDecision(
                action=FailureAction.ABORT,
                reason=f"目标订单不存在: {exc}",
                error_type=err_name,
                alert_severity="warning",
            )

        if isinstance(exc, ExchangeError):
            return FailureHandlingDecision(
                action=FailureAction.ABORT,
                reason=str(exc),
                error_type=err_name,
                alert_severity="critical",
            )

        return FailureHandlingDecision(
            action=FailureAction.ABORT,
            reason=f"未知执行异常: {exc}",
            error_type=err_name,
            alert_severity="critical",
        )
