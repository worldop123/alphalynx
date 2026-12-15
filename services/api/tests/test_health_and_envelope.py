"""tests/test_health_and_envelope.py — FastAPI 骨架、健康检查与统一响应测试。"""

from alphalynx_api.deps import ApiSettings, ReadinessResult
from alphalynx_api.main import create_app
from alphalynx_shared.exceptions import ErrorCode, WithdrawPermissionForbiddenError
from fastapi.testclient import TestClient


def test_healthz_and_trace_id_and_meta() -> None:
    app = create_app(settings=ApiSettings(env="development"))
    client = TestClient(app)

    res = client.get("/healthz", headers={"X-Trace-ID": "trace-api-health-1"})
    assert res.status_code == 200
    assert res.headers["X-Trace-ID"] == "trace-api-health-1"
    body = res.json()
    assert body["code"] == 0
    assert body["message"] == "ok"
    assert body["data"]["status"] == "healthy"
    assert body["data"]["service"] == "alphalynx-api"

    meta = client.get("/api/v1/meta")
    assert meta.status_code == 200
    assert meta.json()["data"]["trading_modes"]["steady"]["max_leverage"] == "3"

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    assert openapi.json()["info"]["title"] == "AlphaLynx · 灵犀 API"


def test_readyz_returns_200_when_ready_and_503_when_degraded() -> None:
    async def ready_ok() -> ReadinessResult:
        return ReadinessResult(
            is_ready=True,
            checks={"postgres": "ok", "redis": "ok", "centrifugo": "ok"},
        )

    app_ok = create_app(readiness_checker=ready_ok)
    res_ok = TestClient(app_ok).get("/readyz")
    assert res_ok.status_code == 200
    assert res_ok.json()["code"] == 0
    assert res_ok.json()["data"]["status"] == "ready"

    async def ready_fail() -> ReadinessResult:
        return ReadinessResult(
            is_ready=False,
            checks={"postgres": "ok", "redis": "error:ConnectionError", "centrifugo": "ok"},
        )

    app_fail = create_app(readiness_checker=ready_fail)
    res_fail = TestClient(app_fail).get("/readyz")
    assert res_fail.status_code == 503
    assert res_fail.json()["code"] == int(ErrorCode.SERVICE_UNAVAILABLE)
    assert res_fail.json()["data"]["status"] == "not_ready"


def test_exception_handler_returns_unified_envelope() -> None:
    app = create_app()

    @app.get("/test-withdraw-error")
    async def trigger_error() -> None:
        raise WithdrawPermissionForbiddenError("api_key=abc123 has withdraw permission")

    client = TestClient(app, raise_server_exceptions=False)
    res = client.get("/test-withdraw-error")
    assert res.status_code == 400
    body = res.json()
    assert body["code"] == int(ErrorCode.WITHDRAW_PERMISSION_FORBIDDEN)
    assert "abc123" not in body["message"]
