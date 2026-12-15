"""API 集成测试：支持交易所、Hyperliquid 助记词拦截、统一保证金、SOR、费率及理财与 IDOR。"""

import base64
import os
import uuid
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_api.auth import TenantUserContext, get_current_user
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeAccount, Tenant, User
from alphalynx_shared.enums import RoleCode
from fastapi import Header


async def test_e2_exchanges_sor_fee_earn_api_and_idor(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e2_exchanges_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)
    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    settings = ApiSettings(
        env="development",
        database_url=db_url,
        kms_provider="env",
        kms_master_key_b64=master_b64,  # type: ignore[arg-type]
        jwt_secret_key="test_jwt_secret_key_at_least_32_bytes_ok",  # type: ignore[arg-type]
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
        key_fingerprint_pepper="test_fingerprint_pepper_at_least_32_bytes",  # type: ignore[arg-type]
    )

    t_id = uuid.uuid4()
    u1_id = uuid.uuid4()
    u2_id = uuid.uuid4()
    acc_bybit_id = uuid.uuid4()
    acc_okx_id = uuid.uuid4()
    acc_u2_id = uuid.uuid4()

    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="E2Tenant", slug="e2tenant", plan_tier="elite"))
        s.add(
            User(
                id=u1_id,
                tenant_id=t_id,
                email="e2u1@alphalynx.io",
                display_name="U1",
                password_hash="h1",  # noqa: S106
            )
        )
        s.add(
            User(
                id=u2_id,
                tenant_id=t_id,
                email="e2u2@alphalynx.io",
                display_name="U2",
                password_hash="h2",  # noqa: S106
            )
        )
        s.add(
            ExchangeAccount(
                id=acc_bybit_id,
                tenant_id=t_id,
                user_id=u1_id,
                exchange="bybit",
                env="demo",
                label="Bybit Demo UTA",
                key_id="k1",
                dek_nonce_b64="n1",
                encrypted_dek_b64="ed1",
                encrypted_key={"c": "ek1"},
                encrypted_secret={"c": "es1"},
                key_fingerprint="fp-bybit-1",
                masked_api_key="bybi****demo",
                permissions={"read": True, "trade": True, "withdraw": False},
                status="active",
            )
        )
        s.add(
            ExchangeAccount(
                id=acc_okx_id,
                tenant_id=t_id,
                user_id=u1_id,
                exchange="okx",
                env="demo",
                label="OKX Demo Earn",
                key_id="k2",
                dek_nonce_b64="n2",
                encrypted_dek_b64="ed2",
                encrypted_key={"c": "ek2"},
                encrypted_secret={"c": "es2"},
                key_fingerprint="fp-okx-1",
                masked_api_key="okxd****demo",
                permissions={"read": True, "trade": True, "withdraw": False, "earn": True},
                status="active",
            )
        )
        s.add(
            ExchangeAccount(
                id=acc_u2_id,
                tenant_id=t_id,
                user_id=u2_id,
                exchange="binance",
                env="testnet",
                label="U2 Binance",
                key_id="k3",
                dek_nonce_b64="n3",
                encrypted_dek_b64="ed3",
                encrypted_key={"c": "ek3"},
                encrypted_secret={"c": "es3"},
                key_fingerprint="fp-bn-u2",
                masked_api_key="bina****u2ok",
                permissions={"read": True, "trade": True, "withdraw": False},
                status="active",
            )
        )

    app = create_app(settings=settings)
    app.state.db_session_factory = sf

    async def _fake_user(x_test_user: str = Header("u1")) -> TenantUserContext:
        uid = u1_id if x_test_user == "u1" else u2_id
        return TenantUserContext(
            tenant_id=t_id,
            user_id=uid,
            roles=(RoleCode.USER.value,),
        )

    app.dependency_overrides[get_current_user] = _fake_user

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. 支持交易所目录
        r_sup = await client.get("/api/v1/exchanges/supported")
        assert r_sup.status_code == 200
        sup_map = {item["exchange"]: item for item in r_sup.json()["data"]}
        assert "hyperliquid" in sup_map
        assert sup_map["hyperliquid"]["agent_wallet_only"] is True
        assert sup_map["okx"]["earn_api_supported"] is True
        assert sup_map["bybit"]["earn_api_supported"] is False

        # 2. Hyperliquid 绑定提交主钱包助记词直接被 API 拦截
        mnemonic = (
            "abandon ability able about above absent absorb abstract absurd abuse access accident"
        )
        r_hl_bad = await client.post(
            "/api/v1/exchange-accounts",
            json={
                "exchange": "hyperliquid",
                "env": "testnet",
                "label": "HL Bad",
                "api_key": "0x1234567890abcdef1234567890abcdef12345678",
                "api_secret": mnemonic,
            },
        )
        assert r_hl_bad.status_code == 422
        assert "助记词" in r_hl_bad.json()["message"]

        # 3. 统一保证金列表（仅返回 U1 的账户）
        r_um = await client.get("/api/v1/exchanges/unified-margin")
        assert r_um.status_code == 200
        um_items = r_um.json()["data"]
        assert len(um_items) == 2

        # 4. 智能路由 SOR 比价与 IDOR 拦截
        r_sor = await client.post(
            "/api/v1/exchanges/smart-route-preview",
            json={
                "symbol": "ETH/USDT",
                "side": "buy",
                "quantity": "10",
                "venues": [
                    {
                        "account_id": str(acc_okx_id),
                        "exchange": "okx",
                        "available_balance": "50000",
                        "taker_fee_bps": "4.0",
                        "bids": [["2999", "20"]],
                        "asks": [["3000", "20"]],
                    },
                    {
                        "account_id": str(acc_bybit_id),
                        "exchange": "bybit",
                        "available_balance": "50000",
                        "taker_fee_bps": "5.5",
                        "bids": [["2998", "20"]],
                        "asks": [["3001", "20"]],
                    },
                ],
            },
        )
        assert r_sor.status_code == 200
        assert r_sor.json()["data"]["selected_exchange"] == "okx"
        assert Decimal(r_sor.json()["data"]["estimated_savings_usdt"]) > Decimal("0")

        r_sor_idor = await client.post(
            "/api/v1/exchanges/smart-route-preview",
            json={
                "symbol": "ETH/USDT",
                "side": "buy",
                "quantity": "1",
                "venues": [
                    {
                        "account_id": str(acc_u2_id),
                        "exchange": "binance",
                        "available_balance": "10000",
                        "bids": [["2999", "5"]],
                        "asks": [["3000", "5"]],
                    }
                ],
            },
        )
        assert r_sor_idor.status_code == 404

        # 5. 手续费优化
        r_fee = await client.post(
            "/api/v1/exchanges/fee-optimization",
            json={
                "account_id": str(acc_bybit_id),
                "vip_tier": "VIP0",
                "maker_fee_bps": "1.0",
                "taker_fee_bps": "5.5",
                "thirty_day_volume_usdt": "500000",
                "account_equity_usdt": "1000",
                "recent_fills": [
                    {"is_maker": False, "notional_usdt": "40000", "fee_usdt": "22"},
                ],
            },
        )
        assert r_fee.status_code == 200
        fee_data = r_fee.json()["data"]
        assert fee_data["recommend_maker_first"] is True
        assert fee_data["high_fee_alert"] is True
        assert fee_data["next_vip_tier"] == "VIP1"

        # 6. 活期理财产品 & 申购（支持 vs 降级提醒 vs IDOR）
        r_prod = await client.get("/api/v1/exchanges/earn/products?asset=USDT")
        assert r_prod.status_code == 200
        assert len(r_prod.json()["data"]) >= 3

        r_earn_okx = await client.post(
            "/api/v1/exchanges/earn/action",
            json={"account_id": str(acc_okx_id), "action": "subscribe", "amount": "2000"},
        )
        assert r_earn_okx.status_code == 200
        assert r_earn_okx.json()["data"]["mode"] == "queued"

        r_earn_bybit = await client.post(
            "/api/v1/exchanges/earn/action",
            json={"account_id": str(acc_bybit_id), "action": "subscribe", "amount": "2000"},
        )
        assert r_earn_bybit.status_code == 200
        assert r_earn_bybit.json()["data"]["mode"] == "reminder_only"

        r_earn_idor = await client.post(
            "/api/v1/exchanges/earn/action",
            json={"account_id": str(acc_u2_id), "action": "subscribe", "amount": "100"},
        )
        assert r_earn_idor.status_code == 404

    await engine.dispose()
