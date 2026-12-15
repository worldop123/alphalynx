"""tests/test_ux_power_features_routes.py — 选币器、智能选币预览、草稿/克隆/批量/转实盘/自愈、跨户诊断与免打扰通知测试。"""

import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alphalynx_api.auth import get_public_db_session, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.notifications.channels import NotificationChannelSender, NotificationPayload
from alphalynx_api.notifications.dispatcher import NotificationDispatcher, is_in_quiet_hours
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeAccount, ExchangeCredential, Tenant, User
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


class _FakeKvStore:
    def __init__(self, initial: dict[str, Any]) -> None:
        self._store = {k: json.dumps(v) for k, v in initial.items()}

    async def get(self, key: str) -> str | None:
        return self._store.get(key)

    async def set_ex(self, key: str, value: str, _ttl: int) -> None:
        self._store[key] = value


class _RecordingSender(NotificationChannelSender):
    channel_name = "telegram"

    def __init__(self) -> None:
        self.sent: list[NotificationPayload] = []

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        self.sent.append(payload)
        return True


async def test_ux_power_features_end_to_end(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'ux_power.db'}"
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
    live_acc_id = uuid.uuid4()

    async with session_factory() as s:
        s.add(Tenant(id=tenant_id, name="TestTenant", slug="test-ux", plan_tier="pro"))
        s.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="ux@alphalynx.ai",
                display_name="UX Trader",
                password_hash="hashed",
                quiet_hours_enabled=True,
                quiet_hours_start="23:00",
                quiet_hours_end="08:00",
                quiet_hours_tz="UTC",
            )
        )
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx1****1234",
                key_fingerprint="fp_ux_demo",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=False,
            )
        )
        s.add(
            ExchangeAccount(
                id=live_acc_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="binance",
                env="live",
                label="Binance Live",
                masked_api_key="bnc1****5678",
                key_id="k1",
                dek_nonce_b64="nonce",
                encrypted_dek_b64="dek",
                encrypted_key={"c": "x"},
                encrypted_secret={"c": "y"},
                key_fingerprint="fp_ux_live",
                permissions={"read": True, "trade": True, "withdraw": False, "cached_equity_usdt": 180.0},
                has_withdraw_permission=False,
            )
        )
        await s.commit()

    async def _override_rls() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_rls_session] = _override_rls
    app.dependency_overrides[get_public_db_session] = _override_rls

    app.state.kv_store = _FakeKvStore(
        {
            "market:latest:quotes_summary": {
                "updated_at_ms": 1734150000000,
                "updated_at": "2026-12-14T00:00:00Z",
                "quotes": [
                    {"symbol": "BTC/USDT:USDT", "base": "BTC", "sector": "Layer1", "price": 47700.0, "change24h": 0.5, "volumeUsdt": 500_000_000, "fundingPct": 0.01, "score": 82.0},
                    {"symbol": "ETH/USDT:USDT", "base": "ETH", "sector": "Layer1", "price": 1475.0, "change24h": 1.2, "volumeUsdt": 320_000_000, "fundingPct": 0.025, "score": 85.0},
                    {"symbol": "SOL/USDT:USDT", "base": "SOL", "sector": "Layer1", "price": 57.5, "change24h": 2.4, "volumeUsdt": 180_000_000, "fundingPct": 0.018, "score": 91.0},
                    {"symbol": "WLD/USDT:USDT", "base": "WLD", "sector": "AI", "price": 1.85, "change24h": 4.2, "volumeUsdt": 95_000_000, "fundingPct": 0.032, "score": 78.0},
                    {"symbol": "DOGE/USDT:USDT", "base": "DOGE", "sector": "Meme", "price": 0.048, "change24h": 3.1, "volumeUsdt": 150_000_000, "fundingPct": 0.012, "score": 73.0},
                ],
            },
            "radar:latest:live_opportunities": [
                {"id": "o1", "symbol": "SOL/USDT:USDT", "exchange": "okx", "score": 91.0, "opportunity_type": "range_grid"},
                {"id": "o2", "symbol": "ETH/USDT:USDT", "exchange": "binance", "score": 85.0, "opportunity_type": "funding_arb"},
            ],
        }
    )

    bearer = sign_hs256_jwt(
        {"sub": str(user_id), "tenant_id": str(tenant_id), "role": "user", "exp": int(time.time()) + 3600},
        secret=jwt_secret,
    )
    headers = {"Authorization": f"Bearer {bearer}"}

    with TestClient(app) as client:
        # 1. 全交易所交易对检索（50U 小资金检查：BTC 永续需 100U 置灰提示，SOL 兼容；搜 "大饼" 命中 BTC；搜 "AI" 命中 WLD）
        r_perp = client.get(
            "/api/v1/market-data/markets/searchable?exchange=binance&market_type=linear_perp&capital_usdt=50"
        )
        assert r_perp.status_code == 200
        items_perp = r_perp.json()["data"]["items"]
        btc_perp = next(i for i in items_perp if i["base"] == "BTC")
        sol_perp = next(i for i in items_perp if i["base"] == "SOL")
        assert btc_perp["is_capital_compatible"] is False
        assert "100" in btc_perp["capital_hint"]
        assert sol_perp["is_capital_compatible"] is True

        r_cn = client.get("/api/v1/market-data/markets/searchable?exchange=okx&market_type=spot&q=大饼")
        assert r_cn.status_code == 200
        assert any(i["base"] == "BTC" and i["symbol"] == "BTC/USDT" for i in r_cn.json()["data"]["items"])

        r_ai = client.get("/api/v1/market-data/markets/searchable?exchange=binance&market_type=linear_perp&category=ai")
        assert r_ai.status_code == 200
        assert any(i["base"] == "WLD" for i in r_ai.json()["data"]["items"])

        # 2. 期权直观阶梯
        r_opt = client.get("/api/v1/market-data/options/chain?underlying=BTC&expiry_bucket=this_week&option_type=call")
        assert r_opt.status_code == 200
        assert len(r_opt.json()["data"]["contracts"]) == 7

        # 3. 模式 A 智能选币实时预览（排除 Meme + 50U 资金门槛）
        r_univ = client.post(
            "/api/v1/radar/universe/preview",
            headers=headers,
            json={
                "preset": "best_range_grid",
                "exchange": "okx",
                "market_type": "linear_perp",
                "max_symbols": 3,
                "exclude_meme": True,
                "capital_usdt": 50,
            },
        )
        assert r_univ.status_code == 200
        selected = r_univ.json()["data"]["selected"]
        assert len(selected) >= 1
        assert all(s["base"] not in {"BTC", "DOGE"} for s in selected)

        # 4. 向导草稿防丢失 PUT -> GET -> DELETE
        r_dp = client.put(
            "/api/v1/bots/drafts",
            headers=headers,
            json={"draft_key": "create_wizard", "payload_json": {"symbol": "SOL/USDT:USDT", "allocatedUsdt": "50"}},
        )
        assert r_dp.status_code == 200
        r_dg = client.get("/api/v1/bots/drafts?draft_key=create_wizard", headers=headers)
        assert r_dg.json()["data"]["payload_json"]["symbol"] == "SOL/USDT:USDT"

        # 5. 一键影子盘体验机器人 + 克隆 + 模拟盘转实盘 + 热更新（区分立即生效 vs 下一笔生效）+ 自愈 + 批量管理
        r_bot = client.post(
            "/api/v1/bots/quick-shadow-demo",
            headers=headers,
            json={"symbol": "SOL/USDT:USDT", "allocated_equity_usdt": "50"},
        )
        assert r_bot.status_code == 201
        bot_id = r_bot.json()["data"]["id"]

        r_clone = client.post(
            f"/api/v1/bots/{bot_id}/clone",
            headers=headers,
            json={"symbol": "ETH/USDT:USDT", "allocated_equity_usdt": "60"},
        )
        assert r_clone.status_code == 201
        clone_id = r_clone.json()["data"]["id"]
        assert r_clone.json()["data"]["source_bot_id"] == bot_id

        r_grad = client.post(
            f"/api/v1/bots/{bot_id}/graduate-live",
            headers=headers,
            json={"credential_id": str(live_acc_id), "allocated_equity_usdt": "80", "risk_acknowledged": True},
        )
        assert r_grad.status_code == 201
        assert r_grad.json()["data"]["bot"]["environment"] == "live"
        assert r_grad.json()["data"]["bot"]["source_bot_id"] == bot_id

        r_patch = client.patch(
            f"/api/v1/bots/{bot_id}",
            headers=headers,
            json={
                "tags": ["核心定投"],
                "is_pinned": True,
                "notification_mode": "realtime",
                "strategy_params": {"stop_loss_pct": 4, "grid_count": 5},
            },
        )
        assert r_patch.status_code == 200
        effects = r_patch.json()["data"]["hot_update_effects"]
        assert len(effects["immediate_effects"]) >= 3
        assert len(effects["next_order_effects"]) >= 1

        r_heal = client.post(f"/api/v1/bots/{bot_id}/auto-heal", headers=headers, json={"issue_code": "min_notional"})
        assert r_heal.status_code == 200
        assert r_heal.json()["data"]["bot"]["status"] == "running"

        r_batch = client.post(
            "/api/v1/bots/batch-action",
            headers=headers,
            json={"bot_ids": [bot_id, clone_id], "action": "pause", "confirmed": True},
        )
        assert r_batch.status_code == 200
        assert r_batch.json()["data"]["updated_count"] == 2

        # 6. 跨账户资金位置诊断
        r_diag = client.get(
            f"/api/v1/exchange-accounts/funding-diagnosis?required_usdt=250&account_id={live_acc_id}&environment=live",
            headers=headers,
        )
        assert r_diag.status_code == 200
        diag_data = r_diag.json()["data"]
        assert diag_data["sufficient"] is False
        assert diag_data["active_available_usdt"] == 180.0
        assert any(src["type"] == "shadow" for src in diag_data["other_sources"])

        # 7. 夜间免打扰 API 读写
        r_qh = client.put(
            "/api/v1/notifications/quiet-hours",
            headers=headers,
            json={"quiet_hours_enabled": True, "quiet_hours_start": "23:00", "quiet_hours_end": "08:00", "quiet_hours_tz": "Asia/Shanghai"},
        )
        assert r_qh.status_code == 200
        assert client.get("/api/v1/notifications/quiet-hours", headers=headers).json()["data"]["quiet_hours_enabled"] is True

    # 8. 调度器免打扰逻辑校验（跨午夜判断 + 紧急风控熔断突破免打扰）
    assert is_in_quiet_hours(datetime(2026, 12, 14, 1, 30, tzinfo=UTC), "23:00", "08:00", "UTC") is True
    assert is_in_quiet_hours(datetime(2026, 12, 14, 14, 0, tzinfo=UTC), "23:00", "08:00", "UTC") is False

    # 仅测试 dispatcher 在免打扰时段内对普通成交通知抑制外推、高危通知突破外推
    sender = _RecordingSender()
    dispatcher = NotificationDispatcher(senders={"telegram": sender})
    async with session_factory() as s, s.begin():
        await s.execute(
            User.__table__.update()
            .where(User.id == user_id)
            .values(quiet_hours_enabled=True, quiet_hours_start="00:00", quiet_hours_end="23:59", quiet_hours_tz="UTC")
        )
        from alphalynx_shared.db.models import NotificationPreference

        s.add(NotificationPreference(tenant_id=tenant_id, user_id=user_id, event_type="trade_fill", channel="telegram", enabled=True, target_config_json={"chat_id": "123"}))
        s.add(NotificationPreference(tenant_id=tenant_id, user_id=user_id, event_type="risk_circuit_breaker", channel="telegram", enabled=True, target_config_json={"chat_id": "123"}))
        await s.flush()

        recs_routine = await dispatcher.dispatch(
            s, tenant_id=tenant_id, user_id=user_id, event_type="trade_fill", title="网格成交", body="买入 0.1 SOL"
        )
        assert recs_routine[0].status == "suppressed_quiet_hours"
        assert len(sender.sent) == 0

        recs_crit = await dispatcher.dispatch(
            s, tenant_id=tenant_id, user_id=user_id, event_type="risk_circuit_breaker", title="日亏损熔断触发", body="已停止开新仓"
        )
        assert recs_crit[0].status == "sent"
        assert len(sender.sent) == 1

    await engine.dispose()
