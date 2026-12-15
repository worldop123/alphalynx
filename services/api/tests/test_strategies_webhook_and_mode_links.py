"""API 侧 17 策略注册、trading_modes 联动拦截与 TradingView Webhook 验签集成测试。"""

import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

from alphalynx_api.auth import (
    TenantUserContext,
    get_current_user,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_engine.strategies import sign_tv_webhook_payload
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeCredential, Tenant, TradingModeProfile, User
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.commands: list[tuple[str, dict[str, Any]]] = []

    async def set(self, key: str, value: str) -> bool:
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def xadd(self, stream: str, fields: dict[str, Any]) -> str:
        self.commands.append((stream, fields))
        return f"{len(self.commands)}-0"


async def test_api_lists_all17_strategies_enforces_mode_links_and_tv_webhook(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'strategies_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_okx_id = uuid.uuid4()
    conservative_profile_id = uuid.uuid4()
    steady_profile_id = uuid.uuid4()

    async with session_factory() as session, session.begin():
        session.add(Tenant(id=tenant_id, name="T", slug="t-strat17"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="strat17@alphalynx.io",
                display_name="Strat17",
                password_hash="h",  # noqa: S106
            )
        )
        # 初期仅绑定 1 家交易所 (okx)
        session.add(
            ExchangeCredential(
                id=cred_okx_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx_****1234",
                key_fingerprint="fp-okx-only",
                encrypted_envelope={"version": 1},
                is_active=True,
            )
        )
        session.add(
            TradingModeProfile(
                id=conservative_profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name="保守模式配置",
                mode="conservative",
                max_leverage=1,
                risk_per_trade_pct=1,
                daily_loss_limit_pct=2,
                max_drawdown_limit_pct=8,
                allowed_strategies=[],
            )
        )
        session.add(
            TradingModeProfile(
                id=steady_profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name="稳健模式配置",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=[],
            )
        )

    app = create_app(settings=ApiSettings())
    fake_redis = _FakeRedis()
    app.state.bot_command_redis = fake_redis

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(tenant_id=tenant_id, user_id=user_id, roles=("user",))

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as s:
            yield s
            await s.commit()

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session
    app.dependency_overrides[get_public_db_session] = _override_session

    try:
        with TestClient(app) as client:
            # 1. /api/v1/strategies 返回全部 17 个策略与中文指导/2年回测配置
            res_list = client.get("/api/v1/strategies")
            assert res_list.status_code == 200
            items = {item["key"]: item for item in res_list.json()["data"]}
            assert len(items) >= 17
            for k in (
                "spot_grid",
                "futures_grid",
                "smart_dca",
                "trend_following",
                "funding_arbitrage",
                "mean_reversion",
                "momentum_breakout",
                "martingale_capped",
                "rebalance",
                "tv_signal",
                "covered_call",
                "cash_secured_put",
                "short_strangle_hedged",
                "basis_arbitrage",
                "cross_exchange_arbitrage",
                "market_making",
                "ai_regime_switcher",
            ):
                assert k in items
                assert items[k]["default_backtest_config"]["lookback_days"] == 730
                assert items[k]["guide_zh"]["principle"]

            # 2. /api/v1/trading-modes/catalog 自动填充 allowed_strategies 与元数据联动
            res_modes = client.get("/api/v1/trading-modes/catalog")
            assert res_modes.status_code == 200
            modes_map = {m["mode"]: m for m in res_modes.json()["data"]}
            assert "spot_grid" in modes_map["conservative"]["allowed_strategies"]
            assert "martingale_capped" not in modes_map["conservative"]["allowed_strategies"]

            # 3. 创建机器人时，保守模式下尝试使用 martingale_capped 或 market_making 必须被拒绝
            res_bad_mode = client.post(
                "/api/v1/bots",
                json={
                    "credential_id": str(cred_okx_id),
                    "profile_id": str(conservative_profile_id),
                    "name": "非法保守马丁",
                    "exchange": "okx",
                    "environment": "demo",
                    "market_type": "spot",
                    "symbol": "BTC/USDT",
                    "strategy_code": "martingale_capped",
                    "allocated_equity_usdt": "500",
                },
            )
            assert res_bad_mode.status_code == 422 or res_bad_mode.status_code == 400

            # 4. 仅绑定 1 家交易所时创建 cross_exchange_arbitrage 必须被拒绝
            res_bad_cross = client.post(
                "/api/v1/bots",
                json={
                    "credential_id": str(cred_okx_id),
                    "profile_id": str(steady_profile_id),
                    "name": "单所跨所套利报错",
                    "exchange": "okx",
                    "environment": "demo",
                    "market_type": "spot",
                    "symbol": "BTC/USDT",
                    "strategy_code": "cross_exchange_arbitrage",
                    "allocated_equity_usdt": "1000",
                },
            )
            assert res_bad_cross.status_code in (400, 422)

            # 5. 在稳健模式下创建 tv_signal 机器人并生成独立 Webhook URL + Secret + 验签投递
            res_tv_bot = client.post(
                "/api/v1/bots",
                json={
                    "credential_id": str(cred_okx_id),
                    "profile_id": str(steady_profile_id),
                    "name": "TV 信号机器人",
                    "exchange": "okx",
                    "environment": "demo",
                    "market_type": "spot",
                    "symbol": "BTC/USDT",
                    "strategy_code": "tv_signal",
                    "allocated_equity_usdt": "800",
                },
            )
            assert res_tv_bot.status_code == 201
            bot_id = res_tv_bot.json()["data"]["id"]

            res_creds = client.post(f"/api/v1/bots/{bot_id}/webhook-credentials")
            assert res_creds.status_code == 200
            wh_data = res_creds.json()["data"]
            wh_url = wh_data["webhook_url"]
            wh_secret = wh_data["webhook_secret"]

            body_bytes = json.dumps({"action": "buy", "symbol": "BTC/USDT"}).encode("utf-8")

            # 错误签名 -> 拒绝 401
            res_bad_sig = client.post(
                wh_url,
                content=body_bytes,
                headers={"X-Lynx-Signature": "bad-signature", "Content-Type": "application/json"},
            )
            assert res_bad_sig.status_code == 401

            # 合法 HMAC-SHA256 签名 -> 接收并推送至 bot_commands 队列
            valid_sig = sign_tv_webhook_payload(body_bytes, wh_secret)
            res_ok = client.post(
                wh_url,
                content=body_bytes,
                headers={"X-Lynx-Signature": valid_sig, "Content-Type": "application/json"},
            )
            assert res_ok.status_code == 200
            assert res_ok.json()["data"]["accepted"] is True
            assert len(fake_redis.commands) == 1
    finally:
        await engine.dispose()
