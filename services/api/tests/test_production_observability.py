"""生产部署指标与引擎多角色服务入口测试。"""

import pytest
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_engine.services import VALID_ROLES, create_role_app
from fastapi.testclient import TestClient


def test_api_metrics_endpoint_exports_http_histograms_and_counters(tmp_path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'metrics.db'}"
    app = create_app(settings=ApiSettings(env="development", database_url=db_url))
    with TestClient(app) as client:
        r = client.get("/api/v1/meta")
        assert r.status_code == 200
        m = client.get("/metrics")
        assert m.status_code == 200
        text = m.text
        assert "alphalynx_api_http_requests_total" in text
        assert "alphalynx_api_http_request_duration_seconds" in text


@pytest.mark.parametrize("role", VALID_ROLES)
def test_engine_role_apps_expose_health_ready_and_metrics(role: str) -> None:
    app = create_role_app(role)
    with TestClient(app) as client:
        hz = client.get("/healthz")
        rz = client.get("/readyz")
        mt = client.get("/metrics")
        assert hz.status_code == 200
        assert hz.json()["data"]["role"] == role
        assert rz.status_code == 200
        assert mt.status_code == 200
        assert "alphalynx_" in mt.text
