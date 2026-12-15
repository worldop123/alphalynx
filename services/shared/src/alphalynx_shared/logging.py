"""结构化 JSON 日志系统，内置上下文字段与敏感凭证自动脱敏。

工程规范要求：
- JSON 格式输出，携带 trace_id、user_id、bot_id。
- 日志、异常中永远不能出现 API Key / Secret / Passphrase 明文。
"""

import logging
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, cast

import structlog

_TRACE_ID_CTX: ContextVar[str | None] = ContextVar("trace_id", default=None)
_USER_ID_CTX: ContextVar[str | None] = ContextVar("user_id", default=None)
_BOT_ID_CTX: ContextVar[str | None] = ContextVar("bot_id", default=None)

REDACTED_PLACEHOLDER = "***REDACTED***"

# 敏感键名匹配（不区分大小写，覆盖交易所请求头、Webhook 密钥与双因素恢复信息）
_SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[_-]?key|api[_-]?secret|secret[_-]?key|client[_-]?secret|webhook[_-]?secret|"
    r"passphrase|password|private[_-]?key|master[_-]?key|dek|kek|vault[_-]?token|"
    r"authorization|jwt|token|signature|hmac|ok-access-key|ok-access-sign|"
    r"ok-access-passphrase|x-mbx-apikey|x-api-key|cookie|set-cookie|"
    r"totp[_-]?secret|recovery[_-]?code|bot[_-]?token|resend[_-]?api[_-]?key)",
    re.IGNORECASE,
)

# 文本内常见凭证赋值模式（覆盖 k=v、JSON 键值、URL 参数与 Bearer/交易所头）
_SENSITIVE_INLINE_PATTERNS = [
    re.compile(
        r"(?i)\b(api[_-]?key|api[_-]?secret|secret[_-]?key|passphrase|secret|"
        r"token|password|signature|ok-access-sign|ok-access-passphrase|x-mbx-apikey)"
        r"\b\s*[:=]\s*['\"]?([^\s,'\"};&\)]+)['\"]?"
    ),
    re.compile(
        r"(?i)\"(api[_-]?key|api[_-]?secret|passphrase|secret|token|password)\""
        r"\s*:\s*\"([^\"]+)\""
    ),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"),
]


def redact_text(text: str) -> str:
    """脱敏字符串中可能内联出现的敏感凭证信息。"""
    sanitized = text
    for pattern in _SENSITIVE_INLINE_PATTERNS:
        if pattern.groups >= 2:
            sanitized = pattern.sub(rf"\1={REDACTED_PLACEHOLDER}", sanitized)
        else:
            sanitized = pattern.sub(REDACTED_PLACEHOLDER, sanitized)
    return sanitized


def redact_value(value: Any, *, key_hint: str | None = None) -> Any:
    """递归脱敏任意日志数据结构中的敏感字段与字符串。"""
    if key_hint and _SENSITIVE_KEY_PATTERN.search(key_hint):
        return REDACTED_PLACEHOLDER
    if isinstance(value, dict):
        return {k: redact_value(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        converted = [redact_value(item) for item in value]
        return tuple(converted) if isinstance(value, tuple) else converted
    if isinstance(value, str):
        return redact_text(value)
    return value


class SensitiveDataLogFilter(logging.Filter):
    """标准库 logging 兜底脱敏过滤器，确保第三方库日志与堆栈不泄漏凭证。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, dict):
            record.msg = redact_value(record.msg)
        else:
            try:
                rendered = record.getMessage()
            except Exception:  # noqa: BLE001
                rendered = str(record.msg)
                if record.args:
                    record.args = redact_value(record.args)
            else:
                record.args = None
            record.msg = redact_text(rendered)
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


def scrub_sentry_event(
    event: dict[str, Any], _hint: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Sentry before_send 事件脱敏钩子：清理请求头、请求体、异常堆栈与额外上下文。"""
    cleaned = dict(event)
    req = cleaned.get("request")
    if isinstance(req, dict):
        req_copy = dict(req)
        if "headers" in req_copy:
            req_copy["headers"] = redact_value(req_copy["headers"])
        if "data" in req_copy:
            req_copy["data"] = redact_value(req_copy["data"])
        if "query_string" in req_copy and isinstance(req_copy["query_string"], str):
            req_copy["query_string"] = redact_text(req_copy["query_string"])
        if "cookies" in req_copy:
            req_copy["cookies"] = REDACTED_PLACEHOLDER
        cleaned["request"] = req_copy

    for section in ("extra", "contexts", "tags", "breadcrumbs", "exception"):
        if section in cleaned:
            cleaned[section] = redact_value(cleaned[section])
    if isinstance(cleaned.get("message"), str):
        cleaned["message"] = redact_text(cleaned["message"])
    return cleaned


def _inject_trace_context(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """将当前异步上下文的 trace_id / user_id / bot_id 注入每条日志。"""
    event_dict.setdefault("trace_id", _TRACE_ID_CTX.get())
    event_dict.setdefault("user_id", _USER_ID_CTX.get())
    event_dict.setdefault("bot_id", _BOT_ID_CTX.get())
    return event_dict


def _redact_event_dict(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Structlog 处理器：确保日志字典与异常文本均经过脱敏处理。"""
    return {key: redact_value(val, key_hint=str(key)) for key, val in event_dict.items()}


def configure_logging(
    *,
    service_name: str = "alphalynx",
    log_level: str = "INFO",
    stream: Any = None,
) -> None:
    """初始化全局 JSON 结构化日志配置。"""
    level = getattr(logging, log_level.upper(), logging.INFO)
    target_stream = stream if stream is not None else sys.stdout

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _inject_trace_context,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _redact_event_dict,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )

    handler = logging.StreamHandler(target_stream)
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
    )
    handler.setFormatter(formatter)
    handler.addFilter(SensitiveDataLogFilter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(level)

    # 绑定默认服务名上下文
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(service=service_name)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """获取绑定了服务上下文的结构化日志器。"""
    return cast(structlog.stdlib.BoundLogger, structlog.get_logger(name))


@contextmanager
def bind_log_context(
    *,
    trace_id: str | None = None,
    user_id: str | None = None,
    bot_id: str | None = None,
) -> Iterator[None]:
    """在作用域内绑定 trace_id / user_id / bot_id，退出时自动恢复。"""
    tokens = []
    if trace_id is not None:
        tokens.append((_TRACE_ID_CTX, _TRACE_ID_CTX.set(trace_id)))
    if user_id is not None:
        tokens.append((_USER_ID_CTX, _USER_ID_CTX.set(user_id)))
    if bot_id is not None:
        tokens.append((_BOT_ID_CTX, _BOT_ID_CTX.set(bot_id)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
