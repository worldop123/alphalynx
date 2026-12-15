"""tests/test_trading_routes.py — 交易模式风控配置、机器人与 Lynx Lab 回测接口测试。"""

import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from alphalynx_api.auth import get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeCredential
from alphalynx_shared.exceptions import ErrorCode
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


async def test_trading_modes_bots_and_backtests_routes(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'trading_routes.db'}"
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
                key_fingerprint="fp_trading_test",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=False,
            )
        )
        await s.commit()

    async def _override_rls_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_rls_session] = _override_rls_session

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
        # 1. 禁止关闭熔断
        bad_mode = client.post(
            "/api/v1/trading-modes/profiles",
            headers=headers,
            json={
                "name": "Unsafe",
                "mode": "custom",
                "is_circuit_breaker_enabled": False,
            },
        )
        assert bad_mode.status_code == 422

        # 2. 极限模式 > 200U 拒绝
        bad_extreme = client.post(
            "/api/v1/trading-modes/profiles",
            headers=headers,
            json={
                "name": "Extreme",
                "mode": "extreme",
                "extreme_mode_enabled": True,
                "extreme_risk_acknowledged": True,
                "declared_equity_usdt": "300",
            },
        )
        assert bad_extreme.status_code == 400
        assert bad_extreme.json()["code"] == int(ErrorCode.EXTREME_MODE_NOT_ELIGIBLE)

        # 3. 稳健模式创建并建机器人
        steady = client.post(
            "/api/v1/trading-modes/profiles",
            headers=headers,
            json={
                "name": "稳健策略",
                "mode": "steady",
                "allowed_strategies": ["trend_ema"],
                "is_default": True,
            },
        )
        assert steady.status_code == 201
        profile_id = steady.json()["data"]["id"]
        assert steady.json()["data"]["max_leverage"] == "3"

        bot = client.post(
            "/api/v1/bots",
            headers=headers,
            json={
                "name": "BTC 趋势一号",
                "credential_id": str(cred_id),
                "profile_id": profile_id,
                "exchange": "okx",
                "environment": "demo",
                "market_type": "linear_perp",
                "symbol": "BTC/USDT:USDT",
                "strategy_code": "trend_ema",
                "allocated_equity_usdt": "1000",
            },
        )
        assert bot.status_code == 201
        bot_id = bot.json()["data"]["id"]
        assert bot.json()["data"]["is_simulated"] is True

        started = client.post(f"/api/v1/bots/{bot_id}/start", headers=headers)
        assert started.status_code == 200
        assert started.json()["data"]["status"] == "running"

        stopped = client.post(f"/api/v1/bots/{bot_id}/stop", headers=headers)
        assert stopped.status_code == 200
        assert stopped.json()["data"]["status"] == "stopped"

        # 4. 创建与查询 Lynx Lab 回测任务
        bt = client.post(
            "/api/v1/backtests",
            headers=headers,
            json={
                "strategy_code": "trend_ema",
                "symbol": "BTC/USDT:USDT",
                "timeframe": "1h",
                "start_at": "2026-11-01T00:00:00Z",
                "end_at": "2026-12-01T00:00:00Z",
                "initial_capital_usdt": "10000",
            },
        )
        assert bt.status_code == 201
        job_id = bt.json()["data"]["id"]
        fetched = client.get(f"/api/v1/backtests/{job_id}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.json()["data"]["is_simulated"] is True
    finally:
        await engine.dispose()
