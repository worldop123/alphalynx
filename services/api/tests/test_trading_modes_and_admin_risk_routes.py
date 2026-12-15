"""trading_modes 配置表、用户风控事件查询与后台风控开关接口测试。"""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import RiskEvent, Tenant, User
from alphalynx_shared.enums import RiskDecision, RiskEventSeverity, RoleCode
from alphalynx_shared.types import utc_now
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, key: str) -> Any:
        return self.kv.get(key)

    async def set(self, key: str, val: Any, ex: int | None = None) -> bool:
        _ = ex
        self.kv[key] = val
        return True


async def test_trading_modes_catalog_admin_adjust_and_risk_controls(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'risk_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with sf() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="RiskApiT", slug="risk-api"))
        session.add(
            User(
                id=admin_id,
                tenant_id=tenant_id,
                email="admin@alphalynx.io",
                display_name="Super Admin",
                password_hash="hash",  # noqa: S106
            )
        )
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="trader@alphalynx.io",
                display_name="Trader",
                password_hash="hash",  # noqa: S106
            )
        )
        session.add(
            RiskEvent(
                tenant_id=tenant_id,
                user_id=user_id,
                symbol="BTC/USDT:USDT",
                rule_code="PRICE_DEVIATION_EXCEEDED",
                decision=RiskDecision.REJECTED.value,
                action="reject",
                severity=RiskEventSeverity.WARNING.value,
                reason="胖手指价格偏离拒绝",
                notified=True,
                context_json={},
                occurred_at=utc_now(),
            )
        )

    app = create_app(settings=ApiSettings(env="development"))
    app.state.redis = _FakeRedis()
    current_role = [RoleCode.USER.value]
    current_uid = [user_id]

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(
            tenant_id=tenant_id,
            user_id=current_uid[0],
            roles=tuple(current_role),
            permissions=("*", "admin:risk:read", "admin:risk:write"),
            jti="jti-risk-test",
        )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with sf() as session, session.begin():
            yield session

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session

    with TestClient(app) as client:
        # 1. 普通用户读取 trading_modes 目录（验证标准风控参数）
        cat = client.get("/api/v1/trading-modes/catalog")
        assert cat.status_code == 200
        rows = cat.json()["data"]
        by_mode = {r["mode"]: r for r in rows}
        assert len(by_mode) == 7
        assert by_mode["conservative"]["max_leverage"] == "1"
        assert by_mode["steady"]["daily_loss_limit_pct"] == "3"
        assert by_mode["extreme"]["enabled_by_default"] is False
        assert by_mode["extreme"]["max_equity_usdt"] == "200"

        # 2. 普通用户不能调用 /api/admin/v1 管理端接口
        forbidden = client.post("/api/admin/v1/risk/emergency-stop", json={"enabled": True})
        assert forbidden.status_code == 403

        # 3. 用户查询自己的 risk_events
        user_events = client.get("/api/v1/risk/events")
        assert user_events.status_code == 200
        assert len(user_events.json()["data"]) == 1
        assert user_events.json()["data"][0]["rule_code"] == "PRICE_DEVIATION_EXCEEDED"

        # 4. 切换为 super_admin 调整 trading_modes 与平台急停/交易所暂停/极端行情开关
        current_role[0] = RoleCode.SUPER_ADMIN.value
        current_uid[0] = admin_id

        bad_patch = client.patch(
            "/api/admin/v1/trading-modes/steady",
            json={"is_circuit_breaker_enabled": False},
        )
        assert bad_patch.status_code == 422

        ok_patch = client.patch(
            "/api/admin/v1/trading-modes/steady",
            json={
                "max_leverage": "4",
                "circuit_breaker_action": "close_all",
                "allowed_strategies": ["ema_trend"],
            },
        )
        assert ok_patch.status_code == 200
        assert ok_patch.json()["data"]["max_leverage"] == "4"
        assert ok_patch.json()["data"]["circuit_breaker_action"] == "close_all"

        estop = client.post(
            "/api/admin/v1/risk/emergency-stop",
            json={"enabled": True, "reason": "极端风险演练"},
        )
        assert estop.status_code == 200
        assert estop.json()["data"]["global_emergency_stop"] is True

        ex_pause = client.post(
            "/api/admin/v1/risk/exchanges/okx/pause",
            json={"paused": True, "reason": "OKX API 异常"},
        )
        assert ex_pause.status_code == 200
        assert "okx" in ex_pause.json()["data"]["paused_exchanges"]

        ext_mkt = client.post(
            "/api/admin/v1/risk/extreme-market",
            json={"btc_5m_change_pct": "-6.2", "extreme_market_threshold_pct": "5"},
        )
        assert ext_mkt.status_code == 200
        assert ext_mkt.json()["data"]["btc_5m_change_pct"] == "-6.2"

        admin_events = client.get("/api/admin/v1/risk/events")
        assert admin_events.status_code == 200
        assert len(admin_events.json()["data"]) == 1

    await engine.dispose()
