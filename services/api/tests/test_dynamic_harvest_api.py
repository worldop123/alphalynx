"""API 路由测试：智能收割与动态仓位预览、持久化及净利字段返回。"""

import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alphalynx_api.auth import get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeCredential, TradingModeProfile
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_dynamic_harvest_preview_and_bot_crud(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'harvest_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    jwt_secret = "test_jwt_secret_key_at_least_32_bytes_ok"
    app = create_app(
        settings=ApiSettings(
            env="development",
            database_url=db_url,
            jwt_secret_key=jwt_secret,  # type: ignore[arg-type]
        )
    )

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    profile_id = uuid.uuid4()

    async with session_factory() as s:
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx1****9999",
                key_fingerprint="fp_harvest_test",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=False,
            )
        )
        s.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name="稳健",
                mode="steady",
                max_leverage=3,
                risk_per_trade_pct="1.5",
                daily_loss_limit_pct=3,
                max_drawdown_limit_pct=12,
                allowed_strategies=[],
                is_circuit_breaker_enabled=True,
            )
        )
        await s.commit()

    async def _override_rls() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_rls_session] = _override_rls

    bearer = sign_hs256_jwt(
        {
            "sub": str(user_id),
            "tenant_id": str(tenant_id),
            "roles": ["user"],
            "token_type": "access",
            "jti": uuid.uuid4().hex,
            "exp": int(time.time()) + 600,
        },
        jwt_secret,
    )
    headers = {"Authorization": f"Bearer {bearer}"}
    client = TestClient(app)

    try:
        # 1. 微利试算：表面 +0.08% 扣费后净负
        prev_resp = client.post(
            "/api/v1/bots/harvest-preview",
            headers=headers,
            json={
                "entry_price": "50000",
                "mark_price": "50040",
                "allocated_usdt": "500",
                "leverage": "2",
                "trading_mode": "steady",
                "dynamic_position_config": {
                    "enabled": True,
                    "harvest_mode": "pulse_adaptive",
                    "entry_fee_bps": "5.0",
                    "exit_fee_bps": "5.0",
                    "estimated_slippage_bps": "3.0",
                },
            },
        )
        assert prev_resp.status_code == 200
        pv = prev_resp.json()["data"]
        assert float(pv["gross_pnl_at_mark_usdt"]) > 0
        assert float(pv["net_pnl_at_mark_usdt"]) < 0
        assert float(pv["true_breakeven_price"]) > 50000
        assert len(pv["ladder_preview"]) >= 1

        # 2. 创建机器人并携带 dynamic_position_config + 热更新
        bot_resp = client.post(
            "/api/v1/bots",
            headers=headers,
            json={
                "name": "智能收割测试机器人",
                "credential_id": str(cred_id),
                "profile_id": str(profile_id),
                "exchange": "okx",
                "environment": "demo",
                "market_type": "linear_perp",
                "symbol": "BTC/USDT:USDT",
                "strategy_code": "trend_following",
                "allocated_equity_usdt": "500",
                "dynamic_position_config": {
                    "enabled": True,
                    "harvest_mode": "pulse_adaptive",
                    "pyramid_enabled": True,
                    "auto_increase_leverage_enabled": False,
                },
            },
        )
        assert bot_resp.status_code == 201
        bot_data = bot_resp.json()["data"]
        assert bot_data["dynamic_position_config"]["harvest_mode"] == "pulse_adaptive"
        assert "net_pnl_summary" in bot_data

        patch_resp = client.patch(
            f"/api/v1/bots/{bot_data['id']}",
            headers=headers,
            json={
                "dynamic_position_config": {
                    "enabled": True,
                    "harvest_mode": "trend_hold",
                    "trailing_drawdown_pct": "1.5",
                }
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["data"]["dynamic_position_config"]["harvest_mode"] == "trend_hold"
    finally:
        await engine.dispose()
