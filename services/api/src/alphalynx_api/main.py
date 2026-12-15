"""AlphaLynx · 灵犀 FastAPI 主服务应用工厂。

包含：
- OpenAPI 文档 (/docs, /redoc, /openapi.json)
- CORS 跨域中间件与 TraceIdMiddleware
- 全局异常处理器与统一响应格式 {code, message, data}
- /healthz 与 /readyz 健康检查接口
"""

from contextlib import asynccontextmanager
from typing import Any

from alphalynx_shared.enums import TRADING_MODE_PRESETS
from alphalynx_shared.exceptions import AlphaLynxError, ErrorCode
from alphalynx_shared.logging import configure_logging, get_logger, redact_text, redact_value
from alphalynx_shared.middleware import (
    AdminIpAllowlistMiddleware,
    BodySizeLimitMiddleware,
    SecurityHeadersMiddleware,
    TraceIdMiddleware,
)
from alphalynx_shared.schemas import ApiResponse, error_response, success_response
from alphalynx_shared.types import utc_now
from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from alphalynx_api.deps import ApiSettings, ReadinessChecker, check_dependencies_readiness
from alphalynx_api.metrics import PrometheusHttpMiddleware
from alphalynx_api.routes.admin import router as admin_router
from alphalynx_api.routes.admin_e9_ops import admin_e9_router
from alphalynx_api.routes.ai_research_track import ai_lab_router, track_records_router
from alphalynx_api.routes.ai_suite_open_api_journal import (
    ai_suite_router,
    developer_router,
    journal_reports_router,
    open_api_router,
)
from alphalynx_api.routes.auth import router as auth_router
from alphalynx_api.routes.billing import (
    admin_billing_router,
    billing_router,
    payment_webhooks_router,
    plans_router,
    referrals_router,
)
from alphalynx_api.routes.credentials import router as credentials_router
from alphalynx_api.routes.datahub import admin_datahub_router, datahub_router
from alphalynx_api.routes.exchange_accounts import router as exchange_accounts_router
from alphalynx_api.routes.hub_whitelabel_tma import (
    hub_admin_router,
    hub_v2_router,
    platform_tenants_router,
    pwa_tma_router,
    tenant_admin_router,
    whitelabel_router,
)
from alphalynx_api.routes.market_data import router as market_data_router
from alphalynx_api.routes.notifications import (
    notifications_router,
    telegram_webhook_router,
)
from alphalynx_api.routes.radar_ai_hub import ai_router, hub_router, radar_router
from alphalynx_api.routes.realtime import router as realtime_router
from alphalynx_api.routes.risk_lab import risk_lab_router
from alphalynx_api.routes.routing_earn import router as routing_earn_router
from alphalynx_api.routes.strategies import bot_runtime_router, strategies_router
from alphalynx_api.routes.templates_hub import admin_templates_router, templates_router
from alphalynx_api.routes.terminal_guard_auto import (
    automation_router,
    guard_router,
    macro_admin_router,
    terminal_router,
)
from alphalynx_api.routes.trading import (
    backtests_router,
    bots_router,
    modes_router,
    risk_router,
)
from alphalynx_api.routes.users import invitations_router, users_router
from alphalynx_api.routes.vaults import vaults_router
from alphalynx_api.routes.webhooks import bot_webhook_router, tv_webhook_router

logger = get_logger(__name__)


def create_app(
    *,
    settings: ApiSettings | None = None,
    readiness_checker: ReadinessChecker | None = None,
) -> FastAPI:
    """构建配置完整的 FastAPI 应用实例。"""
    cfg = settings or ApiSettings()
    configure_logging(service_name=cfg.service_name, log_level=cfg.log_level)
    checker = readiness_checker or (lambda: check_dependencies_readiness(cfg))

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):  # type: ignore[no-untyped-def]
        logger.info("api_service_starting", env=cfg.env)
        if getattr(fastapi_app.state, "kv_store", None) is None:
            try:
                from redis.asyncio import Redis

                from alphalynx_api.security.tokens import RedisKeyValueStore

                redis_cli = Redis.from_url(
                    cfg.redis_url, socket_connect_timeout=1.5, socket_timeout=2.0
                )
                await redis_cli.ping()
                fastapi_app.state.redis_client = redis_cli
                fastapi_app.state.kv_store = RedisKeyValueStore(redis_cli)
            except Exception as exc:  # noqa: BLE001
                logger.warning("api_redis_kv_unavailable", error_type=type(exc).__name__)
        yield
        redis_cli = getattr(fastapi_app.state, "redis_client", None)
        if redis_cli is not None:
            await redis_cli.aclose()
        for attr in ("db_engine", "db_admin_engine"):
            eng = getattr(fastapi_app.state, attr, None)
            if eng is not None:
                await eng.dispose()
        logger.info("api_service_stopping", env=cfg.env)

    app = FastAPI(
        title="AlphaLynx · 灵犀 API",
        description="洞见先机，纪律执行 / See the Alpha. Trade with Discipline.",
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = cfg

    class _CorsSafeUnhandledErrorMiddleware:
        def __init__(self, asgi_app: Any) -> None:
            self.app = asgi_app

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            if scope.get("type") != "http":
                await self.app(scope, receive, send)
                return
            response_started = False

            async def _tracked_send(message: Any) -> None:
                nonlocal response_started
                if message.get("type") == "http.response.start":
                    response_started = True
                await send(message)

            try:
                await self.app(scope, receive, _tracked_send)
            except Exception as exc:
                if response_started:
                    raise
                logger.exception("unhandled_api_exception", error_type=type(exc).__name__)
                payload: ApiResponse[None] = error_response(
                    code=int(ErrorCode.INTERNAL_ERROR),
                    message="服务器内部错误，请稍后重试",
                    data=None,
                )
                resp = JSONResponse(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    content=payload.model_dump(),
                )
                await resp(scope, receive, send)

    app.add_middleware(_CorsSafeUnhandledErrorMiddleware)
    app.add_middleware(
        SecurityHeadersMiddleware,
        enable_hsts=(cfg.env == "production" or cfg.security_hsts_enabled),
    )
    app.add_middleware(
        AdminIpAllowlistMiddleware,
        allowlist=cfg.admin_ip_allowlist,
        trusted_proxy_hops=cfg.trusted_proxy_hops,
    )
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.max_request_body_bytes)
    app.add_middleware(GZipMiddleware, minimum_size=512)
    app.add_middleware(PrometheusHttpMiddleware)
    app.add_middleware(TraceIdMiddleware)
    # CORSMiddleware 置底即最外层 ASGI 中间件，确保 403/413/500 响应均正确携带 CORS 头
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_allow_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Trace-ID",
            "X-Nowpayments-Sig",
            "Stripe-Signature",
            "X-Lynx-Signature",
            "X-Webhook-Signature",
            "X-Telegram-Bot-Api-Secret-Token",
            "X-TOTP-Code",
            "X-ALX-KEY",
            "X-ALX-TS",
            "X-ALX-SIGN",
            "X-Forwarded-Host",
        ],
        expose_headers=["X-Trace-ID"],
    )

    @app.exception_handler(AlphaLynxError)
    async def handle_alphalynx_error(_request: Request, exc: AlphaLynxError) -> JSONResponse:
        safe_details = redact_value(exc.details) if exc.details is not None else None
        payload = error_response(
            code=int(exc.code),
            message=redact_text(exc.message),
            data=safe_details,
        )
        return JSONResponse(status_code=exc.http_status, content=payload.model_dump())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": err.get("loc"),
                "msg": redact_text(str(err.get("msg", ""))),
                "type": err.get("type"),
            }
            for err in exc.errors()
        ]
        payload = error_response(
            code=int(ErrorCode.VALIDATION_ERROR),
            message="请求参数校验失败",
            data={"errors": sanitized_errors},
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=payload.model_dump(),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_api_exception", error_type=type(exc).__name__)
        payload: ApiResponse[None] = error_response(
            code=int(ErrorCode.INTERNAL_ERROR),
            message="服务器内部错误，请稍后重试",
            data=None,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=payload.model_dump(),
        )

    @app.get("/healthz", response_model=ApiResponse[dict[str, Any]], tags=["system"])
    async def healthz() -> ApiResponse[dict[str, Any]]:
        """存活探针：进程可用即返回 200。"""
        return success_response(
            {
                "status": "healthy",
                "service": cfg.service_name,
                "env": cfg.env,
                "timestamp": utc_now().isoformat(),
            }
        )

    @app.get("/readyz", response_model=ApiResponse[dict[str, Any]], tags=["system"])
    async def readyz() -> JSONResponse:
        """就绪探针：校验 PostgreSQL、Redis 与 Centrifugo 连通性。"""
        result = await checker()
        body_data = {
            "status": "ready" if result.is_ready else "not_ready",
            "checks": result.checks,
            "timestamp": utc_now().isoformat(),
        }
        if result.is_ready:
            payload = success_response(body_data)
            return JSONResponse(status_code=status.HTTP_200_OK, content=payload.model_dump())
        payload = error_response(
            code=int(ErrorCode.SERVICE_UNAVAILABLE),
            message="核心依赖服务未就绪",
            data=body_data,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )

    @app.get("/api/v1/meta", response_model=ApiResponse[dict[str, Any]], tags=["system"])
    async def platform_meta() -> ApiResponse[dict[str, Any]]:
        """返回平台基础元信息与内置交易模式参数概览。"""
        modes = {
            mode.value: {
                "label": spec.label_zh,
                "max_leverage": str(spec.max_leverage),
                "risk_per_trade_pct": str(spec.risk_per_trade_pct),
                "daily_loss_limit_pct": str(spec.daily_loss_limit_pct),
                "max_drawdown_limit_pct": str(spec.max_drawdown_limit_pct),
                "requires_risk_disclosure": spec.requires_risk_disclosure,
            }
            for mode, spec in TRADING_MODE_PRESETS.items()
        }
        return success_response(
            {
                "brand": "AlphaLynx · 灵犀",
                "slogan": "洞见先机，纪律执行 / See the Alpha. Trade with Discipline.",
                "trading_modes": modes,
            }
        )

    app.include_router(auth_router)
    app.include_router(users_router)
    app.include_router(invitations_router)
    app.include_router(admin_router)
    app.include_router(credentials_router)
    app.include_router(exchange_accounts_router)
    app.include_router(market_data_router)
    app.include_router(realtime_router)
    app.include_router(modes_router)
    app.include_router(risk_router)
    app.include_router(bots_router)
    app.include_router(bot_runtime_router)
    app.include_router(strategies_router)
    app.include_router(bot_webhook_router)
    app.include_router(tv_webhook_router)
    app.include_router(backtests_router)
    app.include_router(radar_router)
    app.include_router(ai_router)
    app.include_router(hub_router)
    app.include_router(plans_router)
    app.include_router(billing_router)
    app.include_router(referrals_router)
    app.include_router(payment_webhooks_router)
    app.include_router(admin_billing_router)
    app.include_router(notifications_router)
    app.include_router(telegram_webhook_router)
    app.include_router(terminal_router)
    app.include_router(guard_router)
    app.include_router(automation_router)
    app.include_router(macro_admin_router)
    app.include_router(hub_v2_router)
    app.include_router(hub_admin_router)
    app.include_router(whitelabel_router)
    app.include_router(tenant_admin_router)
    app.include_router(platform_tenants_router)
    app.include_router(pwa_tma_router)
    app.include_router(ai_suite_router)
    app.include_router(developer_router)
    app.include_router(open_api_router)
    app.include_router(journal_reports_router)
    app.include_router(vaults_router)
    app.include_router(datahub_router)
    app.include_router(admin_datahub_router)
    app.include_router(routing_earn_router)
    app.include_router(templates_router)
    app.include_router(admin_templates_router)
    app.include_router(risk_lab_router)
    app.include_router(ai_lab_router)
    app.include_router(track_records_router)
    app.include_router(admin_e9_router)

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        """暴露 Prometheus 指标采集端点。"""
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
