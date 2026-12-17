"""AlphaLynx · 灵犀 交易所统一异常体系与错误映射。

将 CCXT 异常及 OKX / Binance 原生错误码统一映射为结构化领域异常，
并在基类层面强制脱敏，确保堆栈与日志绝不泄漏 API Key / Secret。
"""

from typing import Any

from alphalynx_shared.exceptions import ErrorCode, ExternalServiceError


class ExchangeError(ExternalServiceError):
    """交易所适配层统一异常基类。"""

    default_code = ErrorCode.EXTERNAL_SERVICE_ERROR
    default_http_status = 502
    default_message = "交易所接口调用异常"
    retryable: bool = False

    def __init__(
        self,
        message: str | None = None,
        *,
        exchange: str | None = None,
        raw_code: str | None = None,
        retryable: bool | None = None,
        code: ErrorCode | None = None,
        http_status: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details: dict[str, Any] = dict(details or {})
        if exchange is not None:
            merged_details.setdefault("exchange", exchange)
        if raw_code is not None:
            merged_details.setdefault("raw_code", raw_code)
        super().__init__(
            message or self.default_message,
            code=code,
            http_status=http_status,
            details=merged_details or None,
        )
        self.exchange = exchange
        self.raw_code = raw_code
        if retryable is not None:
            self.retryable = retryable


class ExchangeRateLimitError(ExchangeError):
    """触发交易所请求限流（HTTP 429 或交易所频控错误码）。"""

    default_code = ErrorCode.RATE_LIMITED
    default_http_status = 429
    default_message = "交易所接口触发限流，请稍后重试"
    retryable = True


class InsufficientBalanceError(ExchangeError):
    """账户可用余额或保证金不足。"""

    default_code = ErrorCode.VALIDATION_ERROR
    default_http_status = 400
    default_message = "账户可用余额或保证金不足"


class InvalidPrecisionError(ExchangeError):
    """下单价格或数量不符合交易所精度 / tick_size / step_size 要求。"""

    default_code = ErrorCode.VALIDATION_ERROR
    default_http_status = 422
    default_message = "下单价格或数量精度不符合交易对规则"


class MinNotionalError(ExchangeError):
    """下单数量或名义价值低于交易所最小下单门槛。"""

    default_code = ErrorCode.VALIDATION_ERROR
    default_http_status = 422
    default_message = "下单数量或名义价值低于交易所最小限制"


class OrderNotFoundError(ExchangeError):
    """目标订单在交易所不存在或已终结归档。"""

    default_code = ErrorCode.NOT_FOUND
    default_http_status = 404
    default_message = "目标订单不存在"


class PositionNotFoundError(ExchangeError):
    """目标仓位不存在或当前为空仓。"""

    default_code = ErrorCode.NOT_FOUND
    default_http_status = 404
    default_message = "目标持仓不存在"


class ExchangeNetworkError(ExchangeError):
    """与交易所通信超时或网络中断。"""

    default_code = ErrorCode.EXTERNAL_SERVICE_ERROR
    default_http_status = 502
    default_message = "交易所网络通信异常或请求超时"
    retryable = True


class ExchangeMaintenanceError(ExchangeError):
    """交易所系统维护或接口暂不可用。"""

    default_code = ErrorCode.SERVICE_UNAVAILABLE
    default_http_status = 503
    default_message = "交易所正在维护或服务暂不可用"
    retryable = True


class ExchangeAuthError(ExchangeError):
    """交易所 API Key 鉴权失败、签名错误、IP 不在白名单或权限不足。"""

    default_code = ErrorCode.UNAUTHORIZED
    default_http_status = 401
    default_message = "交易所 API 凭证鉴权失败或权限不足"


# 常见原生错误码 -> 平台统一异常映射表
_EXCHANGE_CODE_MAP: dict[str, dict[str, type[ExchangeError]]] = {
    "okx": {
        "50011": ExchangeRateLimitError,
        "50013": ExchangeRateLimitError,
        "51008": InsufficientBalanceError,
        "51004": InsufficientBalanceError,
        "51131": InsufficientBalanceError,
        "51000": InvalidPrecisionError,
        "51006": InvalidPrecisionError,
        "51020": MinNotionalError,
        "51121": MinNotionalError,
        "51603": OrderNotFoundError,
        "51400": OrderNotFoundError,
        "51023": PositionNotFoundError,
        "51169": PositionNotFoundError,
        "51170": PositionNotFoundError,
        "50001": ExchangeMaintenanceError,
        "50026": ExchangeMaintenanceError,
        "50030": ExchangeMaintenanceError,
        "50100": ExchangeAuthError,
        "50101": ExchangeAuthError,
        "50102": ExchangeAuthError,
        "50103": ExchangeAuthError,
        "50110": ExchangeAuthError,
        "50111": ExchangeAuthError,
        "50113": ExchangeAuthError,
        "50119": ExchangeAuthError,
    },
    "binance": {
        "-1003": ExchangeRateLimitError,
        "-1015": ExchangeRateLimitError,
        "-2010": InsufficientBalanceError,
        "-2018": InsufficientBalanceError,
        "-2019": InsufficientBalanceError,
        "-1013": InvalidPrecisionError,
        "-1111": InvalidPrecisionError,
        "-4003": InvalidPrecisionError,
        "-4014": InvalidPrecisionError,
        "-4164": MinNotionalError,
        "-2011": OrderNotFoundError,
        "-2013": OrderNotFoundError,
        "-2022": PositionNotFoundError,
        "-1001": ExchangeNetworkError,
        "-1007": ExchangeNetworkError,
        "-1000": ExchangeMaintenanceError,
        "-1022": ExchangeAuthError,
        "-2014": ExchangeAuthError,
        "-2015": ExchangeAuthError,
    },
}


def map_exchange_exception(
    exc: BaseException,
    *,
    exchange: str,
    raw_code: str | None = None,
    raw_message: str | None = None,
) -> ExchangeError:
    """将任意交易所底层异常或原生错误码统一映射为 ExchangeError 子类。"""
    if isinstance(exc, ExchangeError):
        return exc

    normalized_ex = exchange.strip().lower()
    text = raw_message if raw_message is not None else str(exc)
    lowered = text.lower()
    code_str = str(raw_code).strip() if raw_code is not None else None

    # 1. 优先匹配原生错误码映射表
    if code_str is not None:
        mapped_cls = _EXCHANGE_CODE_MAP.get(normalized_ex, {}).get(code_str)
        if mapped_cls is not None:
            return mapped_cls(
                f"[{normalized_ex}] {text}",
                exchange=normalized_ex,
                raw_code=code_str,
            )

    # 2. 按异常类名与消息关键词映射（兼容 CCXT 与 httpx / asyncio 异常）
    cls_name = type(exc).__name__

    if (
        cls_name in {"RateLimitExceeded", "DDoSProtection"}
        or "429" in lowered
        or "too many request" in lowered
    ):
        return ExchangeRateLimitError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if (
        cls_name in {"InsufficientFunds"}
        or "insufficient" in lowered
        or "margin is insufficient" in lowered
    ):
        return InsufficientBalanceError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if any(kw in lowered for kw in ("notional", "min_notional", "minimum amount", "lot size")):
        return MinNotionalError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if any(kw in lowered for kw in ("precision", "tick size", "step size", "price filter")):
        return InvalidPrecisionError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if any(
        kw in lowered
        for kw in (
            "position not found",
            "no position",
            "reduceonly order is rejected",
            "reduce-only order",
            "don't have any positions",
            "same trading direction",
            "51169",
            "51170",
        )
    ):
        return PositionNotFoundError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if (
        cls_name in {"OrderNotFound"}
        or "order does not exist" in lowered
        or "order not found" in lowered
    ):
        return OrderNotFoundError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if (
        cls_name in {"AuthenticationError", "PermissionDenied", "AccountNotEnabled"}
        or "invalid api-key" in lowered
        or "invalid signature" in lowered
    ):
        return ExchangeAuthError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if (
        code_str == "451"
        or cls_name in {"OnMaintenance", "ExchangeNotAvailable"}
        or "maintenance" in lowered
        or "restricted location" in lowered
        or "451" in lowered
        or "503" in lowered
    ):
        return ExchangeMaintenanceError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    if (
        isinstance(exc, (TimeoutError, OSError))
        or cls_name in {"NetworkError", "RequestTimeout"}
        or "timeout" in lowered
    ):
        return ExchangeNetworkError(
            f"[{normalized_ex}] {text}",
            exchange=normalized_ex,
            raw_code=code_str,
        )

    return ExchangeError(
        f"[{normalized_ex}] {text}",
        exchange=normalized_ex,
        raw_code=code_str,
    )
