"""tests/test_engine_health.py — 交易引擎控制面健康检查测试。"""

from alphalynx_engine.main import create_engine_app
from fastapi.testclient import TestClient


def test_engine_health_endpoints() -> None:
    client = TestClient(create_engine_app())
    h = client.get("/healthz")
    assert h.status_code == 200
    assert h.json()["code"] == 0
    assert h.json()["data"]["status"] == "healthy"

    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "ready"
