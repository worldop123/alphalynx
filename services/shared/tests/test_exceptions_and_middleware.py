"""tests/test_exceptions_and_middleware.py — 统一异常体系、错误码与 trace_id 中间件测试。"""

from alphalynx_shared.exceptions import (
    ErrorCode,
    RiskRejectedError,
    WithdrawPermissionForbiddenError,
)
from alphalynx_shared.logging import REDACTED_PLACEHOLDER
from alphalynx_shared.middleware import TRACE_HEADER_NAME, TraceIdMiddleware
from alphalynx_shared.schemas import error_response, success_response
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_exception_redacts_sensitive_details() -> None:
    exc = WithdrawPermissionForbiddenError(
        "key failed api_key=my_secret_key_999",
        details={"api_secret": "secret_value_abc", "exchange": "okx"},
    )
    assert exc.code == ErrorCode.WITHDRAW_PERMISSION_FORBIDDEN
    assert exc.http_status == 400
    assert "my_secret_key_999" not in exc.message
    assert exc.details is not None
    assert exc.details["api_secret"] == REDACTED_PLACEHOLDER
    assert exc.details["exchange"] == "okx"

    risk_exc = RiskRejectedError("exceeded max leverage")
    assert risk_exc.code == ErrorCode.RISK_REJECTED
    assert risk_exc.http_status == 403


def test_unified_response_helpers() -> None:
    ok = success_response({"ping": "pong"})
    assert ok.code == 0
    assert ok.message == "ok"
    assert ok.data == {"ping": "pong"}

    err = error_response(code=ErrorCode.NOT_FOUND, message="not found")
    assert err.code == 40400
    assert err.data is None


def test_trace_id_middleware_propagates_and_generates() -> None:
    app = FastAPI()
    app.add_middleware(TraceIdMiddleware)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    client = TestClient(app)
    resp_auto = client.get("/ping")
    assert resp_auto.status_code == 200
    generated = resp_auto.headers[TRACE_HEADER_NAME]
    assert len(generated) == 32

    resp_custom = client.get("/ping", headers={TRACE_HEADER_NAME: "trace-custom-12345"})
    assert resp_custom.headers[TRACE_HEADER_NAME] == "trace-custom-12345"
