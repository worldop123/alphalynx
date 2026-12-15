"""API 服务运行时配置与依赖健康探测。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from alphalynx_shared.config import Settings
from alphalynx_shared.db.base import create_async_db_engine
from pydantic import Field
from redis.asyncio import Redis
from sqlalchemy import text


class ApiSettings(Settings):
    """扩展 API 服务专属配置（继承共享基础配置）。"""

    service_name: str = "alphalynx-api"
    cors_allow_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:3001",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:3001",
            "https://app.dddzyw.com",
            "https://admin.dddzyw.com",
            "https://dddzyw.com",
        ]
    )


@dataclass(frozen=True, slots=True)
class ReadinessResult:
    """核心基础设施就绪检查结果。"""

    is_ready: bool
    checks: dict[str, str]


ReadinessChecker = Callable[[], Awaitable[ReadinessResult]]


async def check_dependencies_readiness(settings: ApiSettings) -> ReadinessResult:
    """并发探测 PostgreSQL、Redis 与 Centrifugo 健康状态。"""

    async def _check_postgres() -> str:
        engine = create_async_db_engine(settings.database_url, pool_size=1, max_overflow=0)
        try:
            async with engine.connect() as conn:
                await asyncio.wait_for(conn.execute(text("SELECT 1")), timeout=2.0)
            return "ok"
        except Exception as exc:  # noqa: BLE001
            return f"error:{type(exc).__name__}"
        finally:
            await engine.dispose()

    async def _check_redis() -> str:
        client = Redis.from_url(settings.redis_url, socket_connect_timeout=2.0, socket_timeout=2.0)
        try:
            pong = await asyncio.wait_for(client.ping(), timeout=2.0)
            return "ok" if pong else "error:no_pong"
        except Exception as exc:  # noqa: BLE001
            return f"error:{type(exc).__name__}"
        finally:
            await client.aclose()

    async def _check_centrifugo() -> str:
        health_url = settings.centrifugo_api_url.rstrip("/").removesuffix("/api") + "/health"
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(health_url)
                return "ok" if resp.status_code == 200 else f"error:http_{resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            return f"error:{type(exc).__name__}"

    pg_status, redis_status, centrifugo_status = await asyncio.gather(
        _check_postgres(),
        _check_redis(),
        _check_centrifugo(),
    )
    checks = {
        "postgres": pg_status,
        "redis": redis_status,
        "centrifugo": centrifugo_status,
    }
    is_ready = all(status == "ok" for status in checks.values())
    return ReadinessResult(is_ready=is_ready, checks=checks)
