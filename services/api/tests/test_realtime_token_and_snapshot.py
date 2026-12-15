"""services/api/tests/test_realtime_token_and_snapshot.py — 实时令牌权限与全频道快照接口测试。"""

import json
import uuid
from decimal import Decimal
from pathlib import Path

from alphalynx_api.auth import get_current_user
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    EquitySnapshot,
    ExchangeAccount,
    Tenant,
    TradingModeProfile,
)
from fastapi.testclient import TestClient
from sqlalchemy import update


class _FakeKv:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)


async def test_realtime_token_rbac_and_all_channel_snapshots(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rt_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    own_bot_id = uuid.uuid4()
    other_bot_id = uuid.uuid4()
    acc_id = uuid.uuid4()
    profile_id = uuid.uuid4()

    async with session_factory() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="FreeTenant", slug="free-tenant", plan_tier="free"))
        session.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                mode="steady",
                name="Steady Profile",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["grid"],
            )
        )
        session.add(
            Bot(
                id=own_bot_id,
                tenant_id=tenant_id,
                user_id=user_id,
                credential_id=acc_id,
                profile_id=profile_id,
                name="OwnBot",
                exchange="okx",
                environment="demo",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                strategy_code="grid",
                trading_mode="steady",
            )
        )
        session.add(
            Bot(
                id=other_bot_id,
                tenant_id=tenant_id,
                user_id=other_user_id,
                credential_id=acc_id,
                profile_id=profile_id,
                name="OtherBot",
                exchange="okx",
                environment="demo",
                market_type="linear_perp",
                symbol="ETH/USDT:USDT",
                strategy_code="grid",
                trading_mode="steady",
            )
        )
        session.add(
            ExchangeAccount(
                id=acc_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                env="demo",
                label="Demo Acc",
                masked_api_key="okx_****1234",
                key_id="k1",
                dek_nonce_b64="n1",
                encrypted_dek_b64="d1",
                encrypted_key={"nonce_b64": "a", "ciphertext_b64": "b"},
                encrypted_secret={"nonce_b64": "c", "ciphertext_b64": "d"},
                key_fingerprint="fp-rt-1",
                permissions={"read": True, "trade": True, "withdraw": False},
                has_withdraw_permission=False,
                status="active",
            )
        )
        session.add(
            EquitySnapshot(
                tenant_id=tenant_id,
                user_id=user_id,
                scope="bot",
                account_id=acc_id,
                bot_id=own_bot_id,
                equity_usdt=Decimal("5250"),
                unrealized_pnl_usdt=Decimal("250"),
            )
        )

    settings = ApiSettings(
        env="development",
        database_url=db_url,
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
    )
    app = create_app(settings=settings)
    kv = _FakeKv()
    kv.store["market:latest:ticker:okx:BTC-USDT"] = json.dumps({"last": "70500"})
    kv.store[f"account:snapshot:{acc_id}:pnl"] = json.dumps({"data": {"equity_usdt": "10250"}})
    app.state.kv_store = kv
    app.state.public_session_factory = session_factory

    from alphalynx_api.auth import TenantUserContext

    current_ctx = [TenantUserContext(tenant_id=tenant_id, user_id=user_id, roles=("user",))]

    async def _override_user() -> TenantUserContext:
        return current_ctx[0]

    app.dependency_overrides[get_current_user] = _override_user

    client = TestClient(app)
    try:
        # 1. 允许订阅自有 user/bot、public 和 free radar
        ok_res = client.post(
            "/api/v1/realtime/token",
            json={
                "channels": [
                    f"user:{user_id}",
                    f"bot:{own_bot_id}",
                    "public:ticker.okx.BTC-USDT",
                    "radar:opportunities",
                ]
            },
        )
        assert ok_res.status_code == 200
        assert len(ok_res.json()["data"]["subscription_tokens"]) == 4

        # 2. 禁止订阅他人 bot、高阶 radar、admin 频道
        other_bot_res = client.post(
            "/api/v1/realtime/token",
            json={"channels": [f"bot:{other_bot_id}"]},
        )
        assert other_bot_res.status_code == 403
        assert (
            client.post("/api/v1/realtime/token", json={"channels": ["radar:pro"]}).status_code
            == 403
        )
        assert (
            client.post("/api/v1/realtime/token", json={"channels": ["admin:audit"]}).status_code
            == 403
        )

        # 3. 升级套餐至 pro 并授予 operator 角色后，radar:pro 和 admin:audit 放行
        async with session_factory() as session, session.begin():
            await session.execute(
                update(Tenant).where(Tenant.id == tenant_id).values(plan_tier="pro")
            )
        current_ctx[0] = TenantUserContext(
            tenant_id=tenant_id, user_id=user_id, roles=("operator",)
        )
        upgraded_res = client.post(
            "/api/v1/realtime/token",
            json={"channels": ["radar:pro", "admin:audit"]},
        )
        assert upgraded_res.status_code == 200

        # 4. 验证各频道 REST 快照接口（首屏加载 + 断档恢复）
        pub_snap = client.get(
            "/api/v1/realtime/snapshot",
            params={"channel": "public:ticker.okx.BTC-USDT"},
        )
        assert pub_snap.status_code == 200
        assert pub_snap.json()["data"]["snapshot"]["last"] == "70500"

        user_snap = client.get(
            "/api/v1/realtime/snapshot",
            params={"channel": f"user:{user_id}"},
        )
        assert user_snap.status_code == 200
        assert user_snap.json()["data"]["snapshot"]["accounts"][0]["pnl"]["equity_usdt"] == "10250"

        bot_snap = client.get(
            "/api/v1/realtime/snapshot",
            params={"channel": f"bot:{own_bot_id}"},
        )
        assert bot_snap.status_code == 200
        assert bot_snap.json()["data"]["snapshot"]["equity_usdt"] == "5250"
    finally:
        await engine.dispose()


async def test_public_radar_preview_endpoint() -> None:
    """免登录公开 Free 级别延迟雷达预览接口返回延迟快照与受限频道 JWT。"""
    import httpx

    settings = ApiSettings(
        env="development",
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
    )
    app = create_app(settings=settings)
    kv = _FakeKv()
    kv.store["realtime:snapshot:radar:opportunities"] = json.dumps(
        {
            "seq": 42,
            "ts_ms": 1734134400000,
            "data": {
                "opportunities": [
                    {
                        "id": f"opp-{i}",
                        "exchange": "okx",
                        "symbol": "BTC/USDT:USDT",
                        "opportunity_type": "trend_breakout",
                        "score": "88.5",
                        "ai_summary": "demo",
                    }
                    for i in range(15)
                ]
            },
        }
    )
    app.state.kv_store = kv

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        res = await client.get("/api/v1/realtime/public-radar-preview")
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["channel"] == "radar:opportunities"
    assert data["plan_tier"] == "free"
    assert data["delayed_minutes"] == 5
    assert data["seq"] == 42
    assert len(data["opportunities"]) == 10
    assert len(data["connection_token"]) > 10
    assert len(data["subscription_token"]) > 10
