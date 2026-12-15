"""FastAPI 主服务 Prometheus 指标与轻量 HTTP 观测中间件。"""

import time

from prometheus_client import Counter, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

API_HTTP_REQUESTS_TOTAL = Counter(
    "alphalynx_api_http_requests_total",
    "AlphaLynx API HTTP 请求总数",
    labelnames=("method", "path_group", "status_code"),
)

API_HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "alphalynx_api_http_request_duration_seconds",
    "AlphaLynx API HTTP 请求耗时（秒）",
    labelnames=("method", "path_group"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


def _normalize_path_group(path: str) -> str:
    if path.startswith("/api/v1/auth"):
        return "/api/v1/auth"
    if path.startswith("/api/v1/bots"):
        return "/api/v1/bots"
    if path.startswith("/api/v1/backtests"):
        return "/api/v1/backtests"
    if path.startswith("/api/v1/radar"):
        return "/api/v1/radar"
    if path.startswith("/api/v1/ai"):
        return "/api/v1/ai"
    if path.startswith("/api/v1/billing") or path.startswith("/api/v1/plans"):
        return "/api/v1/billing"
    if path.startswith("/api/admin"):
        return "/api/admin"
    if path in ("/healthz", "/readyz", "/metrics"):
        return path
    return "/api/other"


class PrometheusHttpMiddleware:
    """记录 API 请求延迟分布与状态码计数（高基数路径聚合保护）。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET")
        path = str(scope.get("path") or "/")
        if path == "/metrics":
            await self.app(scope, receive, send)
            return

        path_group = _normalize_path_group(path)
        started = time.perf_counter()
        status_code = 500

        async def _send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        finally:
            elapsed = max(0.0, time.perf_counter() - started)
            API_HTTP_REQUEST_DURATION_SECONDS.labels(method=method, path_group=path_group).observe(
                elapsed
            )
            API_HTTP_REQUESTS_TOTAL.labels(
                method=method, path_group=path_group, status_code=str(status_code)
            ).inc()
