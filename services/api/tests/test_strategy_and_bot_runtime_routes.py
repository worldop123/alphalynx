"""策略 Schema 与机器人运行时 API 接口测试。"""

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    BotEvent,
    BotFill,
    BotLog,
    BotOrder,
    ExchangeCredential,
    PositionsSnapshot,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.types import utc_now
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


class _FakeStreamRedis:
    def __init__(self) -> None:
        self.commands: list[tuple[str, dict[str, Any]]] = []

    async def xadd(self, stream: str, fields: dict[str, Any]) -> str:
        self.commands.append((stream, fields))
        return "1-0"


async def test_strategies_schema_and_bot_runtime_endpoints(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'runtime_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    profile_id = uuid.uuid4()
    bot_id = uuid.uuid4()

    async with session_factory() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="T", slug="t-rt"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="rt@alphalynx.io",
                display_name="RT",
                password_hash="h",  # noqa: S106
            )
        )
        session.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="L",
                masked_api_key="okx_****1234",
                key_fingerprint="fp-runtime-api",
                encrypted_envelope={"version": 1},
            )
        )
        session.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                mode="steady",
                name="S",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["ema_trend"],
            )
        )
        session.add(
            Bot(
                id=bot_id,
                tenant_id=tenant_id,
                user_id=user_id,
                credential_id=cred_id,
                profile_id=profile_id,
                name="EMA Bot",
                exchange="okx",
                environment="demo",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                strategy_code="ema_trend",
                trading_mode="steady",
                allocated_equity_usdt=Decimal("5000"),
            )
        )
        session.add(
            BotOrder(
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                client_order_id="cli-rt-1",
                exchange_order_id="ex-rt-1",
                exchange="okx",
                env="demo",
                symbol="BTC/USDT:USDT",
                side="buy",
                order_type="market",
                status="filled",
                amount=Decimal("0.1"),
                filled=Decimal("0.1"),
                avg_price=Decimal("70000"),
            )
        )
        session.add(
            BotFill(
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                exchange_trade_id="tr-rt-1",
                exchange="okx",
                symbol="BTC/USDT:USDT",
                side="buy",
                price=Decimal("70000"),
                amount=Decimal("0.1"),
                fee=Decimal("3.5"),
                executed_at=utc_now(),
            )
        )
        session.add(
            PositionsSnapshot(
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                exchange="okx",
                symbol="BTC/USDT:USDT",
                side="long",
                contracts=Decimal("0.1"),
                entry_price=Decimal("70000"),
                mark_price=Decimal("71000"),
                unrealized_pnl=Decimal("100"),
                equity_usdt=Decimal("5096.5"),
                return_pct=Decimal("1.93"),
            )
        )
        session.add(
            BotEvent(
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                event_type="state_transition",
                from_status="created",
                to_status="running",
                reason="用户启动机器人",
            )
        )
        session.add(
            BotLog(
                tenant_id=tenant_id,
                user_id=user_id,
                bot_id=bot_id,
                level="INFO",
                message="EMA 策略完成初始化",
            )
        )

    app = create_app(settings=ApiSettings(env="development", database_url=db_url))
    cmd_redis = _FakeStreamRedis()
    app.state.bot_command_redis = cmd_redis

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(tenant_id=tenant_id, user_id=user_id)

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session

    client = TestClient(app)
    try:
        strats = client.get("/api/v1/strategies")
        assert strats.status_code == 200
        assert any(s["key"] == "ema_trend" for s in strats.json()["data"])

        schema_res = client.get("/api/v1/strategies/ema_trend/schema")
        assert schema_res.status_code == 200
        assert "fast_period" in schema_res.json()["data"]["params_schema"]["properties"]

        cmd_res = client.post(
            f"/api/v1/bots/{bot_id}/commands",
            json={"action": "update_params", "params": {"fast_period": 7}, "reason": "调参"},
        )
        assert cmd_res.status_code == 200
        assert len(cmd_redis.commands) == 1

        curve = client.get(f"/api/v1/bots/{bot_id}/curve")
        assert curve.status_code == 200
        assert curve.json()["data"][0]["equity_usdt"] == "5096.5"

        orders = client.get(f"/api/v1/bots/{bot_id}/orders")
        assert orders.status_code == 200 and len(orders.json()["data"]) == 1

        fills = client.get(f"/api/v1/bots/{bot_id}/fills")
        assert fills.status_code == 200 and len(fills.json()["data"]) == 1

        events = client.get(f"/api/v1/bots/{bot_id}/events")
        assert events.status_code == 200 and events.json()["data"][0]["reason"] == "用户启动机器人"

        logs = client.get(f"/api/v1/bots/{bot_id}/logs")
        assert logs.status_code == 200 and "初始化" in logs.json()["data"][0]["message"]
    finally:
        await engine.dispose()
