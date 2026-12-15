"""ASGI trace_id 上下文注入与结构化请求审计中间件。"""

import json
import re
import time
import uuid
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from alphalynx_shared.logging import bind_log_context, get_logger

TRACE_HEADER_NAME = "X-Trace-ID"
_SAFE_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9\-_.]{8,64}$")
logger = get_logger(__name__)


def _extract_header(scope: Scope, target_name: bytes) -> str | None:
    """从 ASGI scope 中提取指定 HTTP 请求头。"""
    for raw_name, raw_value in scope.get("headers", []):
        if raw_name.lower() == target_name:
            decoded = raw_value.decode("latin-1").strip()
            return decoded or None
    return None


def resolve_trace_id(incoming_trace_id: str | None) -> str:
    """校验传入的 trace_id，合法则沿用，否则生成 32 位十六进制 UUID。"""
    if incoming_trace_id and _SAFE_TRACE_ID_RE.match(incoming_trace_id):
        return incoming_trace_id
    return uuid.uuid4().hex


class TraceIdMiddleware:
    """纯 ASGI trace_id 中间件（兼容 Starlette / FastAPI，零额外缓冲开销）。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        incoming = _extract_header(scope, b"x-trace-id")
        trace_id = resolve_trace_id(incoming)
        scope.setdefault("state", {})["trace_id"] = trace_id

        started = time.perf_counter()
        status_code: int | None = None

        async def send_with_trace_header(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = list(message.get("headers", []))
                headers.append((b"x-trace-id", trace_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        with bind_log_context(trace_id=trace_id):
            try:
                await self.app(scope, receive, send_with_trace_header)
            finally:
                if scope["type"] == "http":
                    duration_ms = round((time.perf_counter() - started) * 1000, 2)
                    logger.info(
                        "http_request_completed",
                        method=scope.get("method"),
                        path=scope.get("path"),
                        status_code=status_code,
                        duration_ms=duration_ms,
                    )


class BodySizeLimitMiddleware:
    """ASGI 请求体大小限制中间件，防范超大载荷 DoS 与内存溢出（返回 413）。"""

    def __init__(self, app: ASGIApp, *, max_bytes: int = 2 * 1024 * 1024) -> None:
        self.app = app
        self._max_bytes = max(4096, int(max_bytes))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        content_len_raw = _extract_header(scope, b"content-length")
        if content_len_raw is not None:
            try:
                if int(content_len_raw) > self._max_bytes:
                    await self._send_413(send)
                    return
            except ValueError:
                pass

        received = 0
        exceeded = False

        async def guarded_receive() -> Message:
            nonlocal received, exceeded
            msg = await receive()
            if msg["type"] == "http.request":
                chunk = msg.get("body", b"")
                received += len(chunk)
                if received > self._max_bytes:
                    exceeded = True
                    raise _PayloadTooLargeError()
            return msg

        try:
            await self.app(scope, guarded_receive, send)
        except _PayloadTooLargeError:
            if exceeded:
                await self._send_413(send)

    async def _send_413(self, send: Send) -> None:
        body = json.dumps(
            {
                "code": 41300,
                "message": f"请求体超过允许上限 ({self._max_bytes} 字节)",
                "data": None,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _PayloadTooLargeError(Exception):
    """内部控制流异常，用于中止超限流式请求体读取。"""


class SecurityHeadersMiddleware:
    """注入严格 API 安全响应头（CSP / HSTS / X-Frame-Options / nosniff / no-store）。"""

    _NO_STORE_PREFIXES = (
        "/api/v1/auth",
        "/api/v1/credentials",
        "/api/v1/exchange-accounts",
        "/api/admin",
    )

    def __init__(self, app: ASGIApp, *, enable_hsts: bool = False) -> None:
        self.app = app
        self._enable_hsts = enable_hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        is_docs = path.startswith(("/docs", "/redoc"))

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                csp = (
                    b"default-src 'self' https://cdn.jsdelivr.net; "
                    b"style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                    b"script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                    b"frame-ancestors 'none'"
                    if is_docs
                    else b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
                )
                extra: list[tuple[bytes, bytes]] = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                    (b"cross-origin-opener-policy", b"same-origin"),
                    (b"content-security-policy", csp),
                ]
                if self._enable_hsts:
                    extra.append(
                        (
                            b"strict-transport-security",
                            b"max-age=31536000; includeSubDomains; preload",
                        )
                    )
                if path.startswith(self._NO_STORE_PREFIXES):
                    extra.append((b"cache-control", b"no-store"))
                headers.extend(extra)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


def extract_trusted_client_ip(
    xff_header: str | None,
    direct_ip: str | None,
    *,
    trusted_proxy_hops: int = 0,
) -> str:
    """按可信代理层数从右向左解析真实客户端 IP，防止 X-Forwarded-For 首段伪造。"""
    if trusted_proxy_hops > 0 and xff_header:
        parts = [p.strip() for p in xff_header.split(",") if p.strip()]
        if parts:
            idx = max(0, len(parts) - trusted_proxy_hops)
            return parts[idx]
    return (direct_ip or "unknown").strip()


class AdminIpAllowlistMiddleware:
    """管理后台 (/api/admin/v1/*) 服务端 IP/CIDR 白名单校验中间件。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowlist: list[str] | tuple[str, ...] | None = None,
        trusted_proxy_hops: int = 0,
    ) -> None:
        import ipaddress

        self.app = app
        self._trusted_proxy_hops = trusted_proxy_hops
        self._networks: list[Any] = []
        for entry in allowlist or ():
            raw = str(entry).strip()
            if not raw:
                continue
            try:
                self._networks.append(ipaddress.ip_network(raw, strict=False))
            except ValueError:
                continue

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._networks:
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        if not path.startswith("/api/admin"):
            await self.app(scope, receive, send)
            return

        import ipaddress

        headers_dict = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in (scope.get("headers") or [])
        }
        client_tuple = scope.get("client")
        direct_ip = client_tuple[0] if client_tuple else None
        client_ip = extract_trusted_client_ip(
            headers_dict.get("x-forwarded-for"),
            direct_ip,
            trusted_proxy_hops=self._trusted_proxy_hops,
        )
        allowed = False
        try:
            addr = ipaddress.ip_address(client_ip)
            allowed = any(addr in net for net in self._networks)
        except ValueError:
            allowed = False

        if not allowed:
            body = json.dumps(
                {
                    "code": 40301,
                    "message": "管理后台访问来源 IP 不在允许白名单内",
                    "data": {"client_ip": client_ip},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)
