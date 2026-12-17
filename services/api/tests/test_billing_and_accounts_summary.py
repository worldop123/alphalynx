"""套餐积分汇总 (/api/v1/billing/summary) 与多交易所可用余额解析单元测试。"""

import json
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import pytest
from alphalynx_api.auth import get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import AiCallRecord, Bot, ExchangeAccount, ExchangeCredential, Tenant, TradingModeProfile, User
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


class _FakeKvStore:
    def __init__(self, initial: dict[str, str]) -> None:
        self._data = initial

    async def get(self, key: str) -> str | None:
        return self._data.get(key)


@pytest.mark.asyncio
async def test_billing_summary_and_exchange_balances(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'billing_bal.db'}"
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
    okx_acc_id = uuid.uuid4()
    bn_acc_id = uuid.uuid4()

    async with session_factory() as s:
        s.add(Tenant(id=tenant_id, name="Pro Desk", slug=f"t-{tenant_id.hex[:8]}", plan_tier="pro"))
        s.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="trader@alphalynx.ai",
                password_hash="hashed",
                display_name="Trader",
            )
        )
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="live",
                label="OKX Live Cred",
                masked_api_key="okx1****live",
                key_fingerprint="fp_billing_test_cred",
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
                max_leverage=5,
                risk_per_trade_pct="1.0",
                daily_loss_limit_pct=3,
                max_drawdown_limit_pct=10,
                allowed_strategies=[],
                is_circuit_breaker_enabled=True,
            )
        )
        s.add(
            Bot(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                user_id=user_id,
                credential_id=cred_id,
                profile_id=profile_id,
                name="OKX Trend Bot",
                exchange="okx",
                environment="live",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                strategy_code="trend_following",
                trading_mode="steady",
                status="running",
                allocated_equity_usdt=Decimal("100"),
                current_equity_usdt=Decimal("105"),
            )
        )
        s.add(
            AiCallRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                provider="deepseek",
                model="deepseek-chat",
                purpose="council",
                agent_role="cdo",
                cache_hit=False,
                status="success",
                latency_ms=420,
            )
        )
        s.add(
            AiCallRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                provider="deepseek",
                model="deepseek-chat",
                purpose="assistant",
                agent_role="assistant",
                cache_hit=True,
                status="success",
                latency_ms=15,
            )
        )
        s.add(
            ExchangeAccount(
                id=okx_acc_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                env="live",
                label="OKX Live",
                masked_api_key="okx1****live",
                key_id="k1",
                dek_nonce_b64="nonce",
                encrypted_dek_b64="dek",
                encrypted_key={"c": "x"},
                encrypted_secret={"c": "y"},
                key_fingerprint="fp_okx_live",
                permissions={"read": True, "trade": True, "withdraw": False, "cached_equity_usdt": "10.0"},
                has_withdraw_permission=False,
                status="active",
            )
        )
        s.add(
            ExchangeAccount(
                id=bn_acc_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="binance",
                env="testnet",
                label="Binance Testnet",
                masked_api_key="bn11****test",
                key_id="k2",
                dek_nonce_b64="nonce",
                encrypted_dek_b64="dek",
                encrypted_key={"c": "x"},
                encrypted_secret={"c": "y"},
                key_fingerprint="fp_bn_test",
                permissions={"read": True, "trade": True, "withdraw": False},
                has_withdraw_permission=False,
                status="active",
            )
        )
        await s.commit()

    app.state.kv_store = _FakeKvStore(
        {
            f"account:snapshot:{okx_acc_id}:balances": json.dumps(
                {
                    "updated_at_ms": 1797519000000,
                    "data": [{"currency": "USDT", "free": "8.5", "used": "1.5", "total": "10.0"}],
                }
            ),
            f"account:snapshot:{bn_acc_id}:balances": json.dumps(
                {
                    "updated_at_ms": 1797519001000,
                    "data": {
                        "USDT": {"currency": "USDT", "free": "4099.15", "used": "61.83", "total": "4160.98"},
                        "USDC": {"currency": "USDC", "free": "5000", "used": "0", "total": "5000"},
                    },
                }
            ),
            f"account:snapshot:{bn_acc_id}:pnl": json.dumps(
                {"data": {"equity_usdt": "9111.05", "unrealized_pnl_usdt": "-49.93"}}
            ),
        }
    )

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
        secret=jwt_secret,
    )

    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {bearer}"}
        sum_res = client.get("/api/v1/billing/summary", headers=headers)
        assert sum_res.status_code == 200
        sdata = sum_res.json()["data"]
        assert sdata["subscription"]["plan_code"] == "pro"
        assert sdata["quotas"]["bots_active"] == 1
        assert sdata["quotas"]["ai_used_today"] == 1
        assert sdata["quotas"]["ai_cache_hits_today"] == 1
        assert sdata["credits"]["used_today"] == 12  # 1*10 + 1*2
        assert sdata["credits"]["remaining_today"] == sdata["credits"]["daily_total"] - 12
        assert sdata["entitlements"]["allow_live_trading"] is True

        acc_res = client.get("/api/v1/exchange-accounts", headers=headers)
        assert acc_res.status_code == 200
        accs = {row["exchange"]: row for row in acc_res.json()["data"]}
        assert accs["okx"]["free_usdt"] == "8.5"
        assert accs["okx"]["used_usdt"] == "1.5"
        assert accs["binance"]["free_usdt"] == "4099.15"
        assert accs["binance"]["equity_usdt"] == "9111.05"
        assert [a["currency"] for a in accs["binance"]["assets"][:2]] == ["USDT", "USDC"]

    await engine.dispose()
