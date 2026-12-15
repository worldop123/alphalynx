"""AlphaLynx · 灵犀 异步交易引擎控制面与健康检查入口。"""

from contextlib import asynccontextmanager
from typing import Any

from alphalynx_shared.config import Settings
from alphalynx_shared.logging import configure_logging, get_logger
from alphalynx_shared.middleware import TraceIdMiddleware
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import utc_now
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from alphalynx_engine.exchange_adapters.registry import EXCHANGE_CAPABILITIES
from alphalynx_engine.strategies.builtin import STRATEGY_REGISTRY

logger = get_logger(__name__)


def create_engine_app(settings: Settings | None = None) -> FastAPI:
    """构建交易引擎健康检查、能力自检与 Prometheus 控制面服务。"""
    cfg = settings or Settings(service_name="alphalynx-engine", api_port=8090)
    configure_logging(service_name=cfg.service_name, log_level=cfg.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
        logger.info("trading_engine_starting", env=cfg.env)
        yield
        logger.info("trading_engine_stopping", env=cfg.env)

    app = FastAPI(
        title="AlphaLynx · 灵犀 Engine Control Plane",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(TraceIdMiddleware)

    @app.get("/healthz", response_model=ApiResponse[dict[str, Any]], tags=["system"])
    async def healthz() -> ApiResponse[dict[str, Any]]:
        """交易引擎存活探针。"""
        return success_response(
            {
                "status": "healthy",
                "service": cfg.service_name,
                "env": cfg.env,
                "timestamp": utc_now().isoformat(),
            }
        )

    @app.get("/readyz", response_model=ApiResponse[dict[str, Any]], tags=["system"])
    async def readyz() -> ApiResponse[dict[str, Any]]:
        """交易引擎就绪探针。"""
        return success_response(
            {
                "status": "ready",
                "service": cfg.service_name,
                "exchanges_registered": len(EXCHANGE_CAPABILITIES),
                "strategies_registered": len(STRATEGY_REGISTRY),
                "timestamp": utc_now().isoformat(),
            }
        )

    @app.get("/api/v1/engine/capabilities", response_model=ApiResponse[dict[str, Any]])
    async def engine_capabilities() -> ApiResponse[dict[str, Any]]:
        """返回引擎已注册交易所、策略与风控模块能力清单。"""
        return success_response(
            {
                "exchanges": [
                    {
                        "id": cap.exchange_id.value,
                        "tier1": cap.is_tier1,
                        "markets": [m.value for m in cap.supported_markets],
                        "environments": [e.value for e in cap.supported_environments],
                        "supports_stp": cap.supports_stp,
                    }
                    for cap in EXCHANGE_CAPABILITIES.values()
                ],
                "strategies": list(STRATEGY_REGISTRY.keys()),
                "modules": [
                    "lynx_shield",
                    "lynx_radar",
                    "lynx_council",
                    "lynx_lab",
                    "lynx_guard",
                    "shadow_matching",
                ],
            }
        )

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        """暴露交易引擎 Prometheus 监控指标。"""
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_engine_app()
