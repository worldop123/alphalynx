"""tests/test_radar_ai_hub_routes.py — 机会雷达一键回测/建机器人、Lynx Council、小灵与 Hub 测试。"""

import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from alphalynx_api.auth import get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeCredential, TradingModeProfile
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


async def test_radar_ai_hub_end_to_end_routes(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'radar_ai_hub.db'}"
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
                key_fingerprint="fp_radar_test",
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
                allowed_strategies=["trend_ema"],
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
        # 1. 触发雷达扫描
        scan = client.post(
            "/api/v1/radar/scan",
            headers=headers,
            json={
                "tickers": [
                    {
                        "exchange": "okx",
                        "market_type": "linear_perp",
                        "symbol": "SOL/USDT:USDT",
                        "last_price": "205",
                        "bid_price": "204.9",
                        "ask_price": "205.1",
                        "volume_24h_usdt": "150000000",
                        "price_change_pct_24h": "16.5",
                        "funding_rate": "0.0002",
                    }
                ]
            },
        )
        assert scan.status_code == 200
        opps = scan.json()["data"]
        assert len(opps) == 1
        opp_id = opps[0]["id"]

        # 2. 一键回测 & 一键建机器人
        bt = client.post(
            f"/api/v1/radar/opportunities/{opp_id}/backtest",
            headers=headers,
            json={"strategy_code": "trend_ema"},
        )
        assert bt.status_code == 201
        assert bt.json()["data"]["is_simulated"] is True

        bot = client.post(
            f"/api/v1/radar/opportunities/{opp_id}/create-bot",
            headers=headers,
            json={
                "credential_id": str(cred_id),
                "profile_id": str(profile_id),
                "environment": "demo",
                "strategy_code": "trend_ema",
                "allocated_equity_usdt": "1000",
            },
        )
        assert bot.status_code == 201
        assert bot.json()["data"]["is_simulated"] is True

        # 3. Lynx Council 与 小灵
        council = client.post(
            "/api/v1/ai/council/analyze",
            headers=headers,
            json={"symbol": "SOL/USDT:USDT", "score": "80"},
        )
        assert council.status_code == 200
        assert len(council.json()["data"]["experts"]) == 4

        chat = client.post(
            "/api/v1/ai/assistant/chat",
            headers=headers,
            json={"question": "请介绍我的当前交易模式"},
        )
        assert chat.status_code == 200
        assert "Lynx Shield" in chat.json()["data"]["answer"]

        # 4. Lynx Hub 策略社区
        hub = client.get("/api/v1/hub/strategies")
        assert hub.status_code == 200
        assert len(hub.json()["data"]) >= 3

        cloned = client.post("/api/v1/hub/strategies/trend_ema/clone", headers=headers)
        assert cloned.status_code == 200
        assert cloned.json()["data"]["cloned"] is True

        # 5. Prometheus /metrics 指标端点
        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "python_info" in metrics.text or "process_" in metrics.text or len(metrics.text) > 0
    finally:
        await engine.dispose()
