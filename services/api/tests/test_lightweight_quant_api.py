"""API 路由单元测试：轻量实时量化推理接口与策略模式白名单联动（零外部 LLM 调用）。"""

import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from alphalynx_api.auth import get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_engine.exchanges.types import OhlcvCandle
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeCredential, TradingModeProfile
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_quant_signal_endpoint_and_strategy_mode_link(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'lq_api.db'}"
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
                key_fingerprint="fp_lq_api_test",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=False,
            )
        )
        s.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name="激进",
                mode="aggressive",
                max_leverage=10,
                risk_per_trade_pct="3.0",
                daily_loss_limit_pct=8,
                max_drawdown_limit_pct=25,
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

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    mock_candles = [
        OhlcvCandle(
            timestamp=t0 + timedelta(hours=i),
            open=Decimal(f"{50000 + i * 15}"),
            high=Decimal(f"{50040 + i * 15}"),
            low=Decimal(f"{49980 + i * 15}"),
            close=Decimal(f"{50020 + i * 15}"),
            volume=Decimal("120"),
        )
        for i in range(90)
    ]

    try:
        with patch(
            "alphalynx_engine.market_data.live_feed.fetch_live_klines",
            new=AsyncMock(return_value=mock_candles),
        ), patch(
            "alphalynx_engine.market_data.live_feed.fetch_live_oi_long_short",
            new=AsyncMock(return_value={"oi_millions": [100.0, 102.0], "long_short_ratios": [1.1, 1.2]}),
        ), patch(
            "alphalynx_engine.market_data.live_feed.fetch_live_multi_exchange_quotes",
            new=AsyncMock(return_value={"quotes": [{"symbol": "BTC/USDT:USDT", "fundingPct": 0.01, "okxPrice": 51000, "binancePrice": 50995}], "fear_greed": {"value": 60}}),
        ):
            sig_resp = client.get(
                "/api/v1/ai/quant-signal?symbol=BTC/USDT:USDT&timeframe=1h",
                headers=headers,
            )
            assert sig_resp.status_code == 200
            data = sig_resp.json()["data"]
            assert data["ready"] is True
            assert data["llm_tokens_used"] == 0
            assert 0.0 < data["prob_up"] < 1.0
            assert len(data["top_factors"]) >= 3

        bot_resp = client.post(
            "/api/v1/bots",
            headers=headers,
            json={
                "name": "测试轻量量化",
                "credential_id": str(cred_id),
                "profile_id": str(profile_id),
                "exchange": "okx",
                "environment": "demo",
                "market_type": "linear_perp",
                "symbol": "BTC/USDT:USDT",
                "strategy_code": "lightweight_quant_alpha",
                "allocated_equity_usdt": "200",
            },
        )
        assert bot_resp.status_code == 201
        assert bot_resp.json()["data"]["strategy_code"] == "lightweight_quant_alpha"
    finally:
        await engine.dispose()
