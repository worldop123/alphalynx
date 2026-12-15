"""AlphaLynx · 灵犀 统一异常体系与业务错误码。

所有异常消息与上下文均自动经过敏感凭证脱敏过滤，防止堆栈泄漏明文 Key/Secret。
"""

from enum import IntEnum
from typing import Any

from alphalynx_shared.logging import redact_text, redact_value


class ErrorCode(IntEnum):
    """平台统一业务错误码定义（0 表示成功）。"""

    OK = 0

    # 4xxxx 客户端与业务规则错误
    BAD_REQUEST = 40000
    VALIDATION_ERROR = 40001
    WITHDRAW_PERMISSION_FORBIDDEN = 40002
    RISK_REJECTED = 40003
    CIRCUIT_BREAKER_TRIPPED = 40004
    EXTREME_MODE_NOT_ELIGIBLE = 40005

    UNAUTHORIZED = 40100
    FORBIDDEN = 40300
    QUOTA_EXCEEDED = 40302
    NOT_FOUND = 40400
    CONFLICT = 40900
    RATE_LIMITED = 42900

    # 5xxxx 服务端与外部依赖错误
    INTERNAL_ERROR = 50000
    EXTERNAL_SERVICE_ERROR = 50200
    SERVICE_UNAVAILABLE = 50300


class AlphaLynxError(Exception):
    """平台统一业务异常基类。"""

    default_code: ErrorCode = ErrorCode.INTERNAL_ERROR
    default_http_status: int = 500
    default_message: str = "系统内部错误"

    def __init__(
        self,
        message: str | None = None,
        *,
        code: ErrorCode | None = None,
        http_status: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        safe_message = redact_text(message or self.default_message)
        super().__init__(safe_message)
        self.code: ErrorCode = code if code is not None else self.default_code
        self.http_status: int = http_status if http_status is not None else self.default_http_status
        self.message: str = safe_message
        self.details: dict[str, Any] | None = redact_value(details) if details is not None else None


class ValidationError(AlphaLynxError):
    """请求参数或业务校验失败。"""

    default_code = ErrorCode.VALIDATION_ERROR
    default_http_status = 422
    default_message = "请求参数校验失败"


class WithdrawPermissionForbiddenError(AlphaLynxError):
    """检测到带提现权限的 API Key，强制拒绝绑定。"""

    default_code = ErrorCode.WITHDRAW_PERMISSION_FORBIDDEN
    default_http_status = 400
    default_message = "安全策略禁止绑定包含提现权限的交易所 API Key"


class RiskRejectedError(AlphaLynxError):
    """Lynx Shield 风控引擎拒绝下单或触发熔断。"""

    default_code = ErrorCode.RISK_REJECTED
    default_http_status = 403
    default_message = "风控引擎 Lynx Shield 已拦截本次操作"


class AuthenticationError(AlphaLynxError):
    """认证失败或令牌无效。"""

    default_code = ErrorCode.UNAUTHORIZED
    default_http_status = 401
    default_message = "未认证或登录凭证已失效"


class AuthorizationError(AlphaLynxError):
    """权限不足或跨租户越权访问。"""

    default_code = ErrorCode.FORBIDDEN
    default_http_status = 403
    default_message = "当前操作权限不足"


class QuotaExceededError(AlphaLynxError):
    """超出当前订阅套餐配额或权益未解锁。"""

    default_code = ErrorCode.QUOTA_EXCEEDED
    default_http_status = 403
    default_message = "当前订阅套餐配额或功能权益不足，请升级套餐"


class NotFoundError(AlphaLynxError):
    """目标资源不存在。"""

    default_code = ErrorCode.NOT_FOUND
    default_http_status = 404
    default_message = "请求的资源不存在"


class ConflictError(AlphaLynxError):
    """资源状态冲突或重复绑定。"""

    default_code = ErrorCode.CONFLICT
    default_http_status = 409
    default_message = "资源状态冲突"


class RateLimitError(AlphaLynxError):
    """触发限流保护。"""

    default_code = ErrorCode.RATE_LIMITED
    default_http_status = 429
    default_message = "请求过于频繁，请稍后重试"


class ExternalServiceError(AlphaLynxError):
    """外部依赖（交易所 / DeepSeek / Vault）调用异常。"""

    default_code = ErrorCode.EXTERNAL_SERVICE_ERROR
    default_http_status = 502
    default_message = "外部服务调用失败"


class ServiceUnavailableError(AlphaLynxError):
    """内部核心依赖（PostgreSQL / Redis / Centrifugo）不可用。"""

    default_code = ErrorCode.SERVICE_UNAVAILABLE
    default_http_status = 503
    default_message = "服务暂不可用"
