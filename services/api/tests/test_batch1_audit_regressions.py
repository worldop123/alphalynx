"""安全审计回归测试：SSRF / 鉴权兜底 / Admin 2FA / OMS 封顶 / 极限上限。"""

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pyotp
import pytest
from alphalynx_api.billing.payments import NowPaymentsProvider
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.security.totp import encrypt_totp_secret
from alphalynx_api.security.url_guard import validate_outbound_webhook_url
from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter
from alphalynx_engine.exchanges.exceptions import InvalidPrecisionError
from alphalynx_engine.exchanges.types import MarketInfo
from alphalynx_engine.execution.oms import OmsOrderStatus, OrderManager
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.crypto.envelope import EnvelopeCipher
from alphalynx_shared.crypto.kms import build_master_key_provider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import Tenant, User
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RoleCode,
    TradingMode,
)
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import ZERO, utc_now
from fastapi.testclient import TestClient


def test_webhook_ssrf_blocks_http_loopback_private_and_metadata_urls() -> None:
    for bad in (
        "http://example.com/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/internal",
        "https://localhost/admin",
    ):
        with pytest.raises(ValidationError):
            validate_outbound_webhook_url(bad, channel="custom_webhook", resolve_dns=False)

    with pytest.raises(ValidationError):
        validate_outbound_webhook_url(
            "https://evil.example.com/hook", channel="feishu", resolve_dns=False
        )

    ok = validate_outbound_webhook_url(
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc", channel="feishu", resolve_dns=False
    )
    assert ok.startswith("https://open.feishu.cn/")


def test_telegram_and_tma_fail_closed_when_secrets_missing_and_theme_degrades() -> None:
    app = create_app(
        settings=ApiSettings(
            env="development", database_url="sqlite+aiosqlite:///nonexistent_missing.db"
        )
    )
    with TestClient(app) as client:
        tg = client.post(
            "/api/v1/webhooks/telegram", json={"message": {"chat": {"id": 1}, "text": "/status"}}
        )
        assert tg.status_code == 401

        tma = client.post(
            "/api/v1/tma/auth", json={"init_data": "auth_date=1&hash=abc&user=%7B%22id%22%3A1%7D"}
        )
        assert tma.status_code == 401

        theme = client.get("/api/v1/tenant/theme")
        assert theme.status_code == 200
        assert theme.json()["data"]["brand_name"] == "AlphaLynx · 灵犀"


async def test_admin_forced_totp_extreme_limit_200_and_audit_diff(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'admin_2fa.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)
    settings = ApiSettings(env="development", database_url=db_url)
    cipher = EnvelopeCipher(build_master_key_provider(settings))

    t_id = uuid.uuid4()
    u_id = uuid.uuid4()
    totp_secret = pyotp.random_base32()
    enc_totp = await encrypt_totp_secret(
        cipher, secret=totp_secret, tenant_id=str(t_id), user_id=str(u_id)
    )
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="Sec", slug="sec"))
        s.add(
            User(
                id=u_id,
                tenant_id=t_id,
                email="secadmin@alphalynx.io",
                display_name="SecAdmin",
                password_hash="h",  # noqa: S106
                totp_enabled=True,
                totp_secret_encrypted=enc_totp.model_dump(),
            )
        )

    from alphalynx_api.auth import TenantUserContext, get_current_user

    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf
    app.state.enforce_admin_2fa = True
    app.dependency_overrides[get_current_user] = lambda: TenantUserContext(
        tenant_id=t_id, user_id=u_id, roles=(RoleCode.SUPER_ADMIN.value,), permissions=("*",)
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 缺少 X-TOTP-Code 必须拒绝
        r_no_2fa = await client.post("/api/admin/v1/risk/emergency-stop", json={"enabled": True})
        assert r_no_2fa.status_code == 403

        # 携带有效 X-TOTP-Code 放行
        code = pyotp.TOTP(totp_secret).now()
        r_ok = await client.post(
            "/api/admin/v1/risk/emergency-stop",
            json={"enabled": True, "reason": "drill"},
            headers={"X-TOTP-Code": code},
        )
        assert r_ok.status_code == 200

        # 极限模式禁止配置超过 200U
        r_ext = await client.patch(
            "/api/admin/v1/trading-modes/extreme",
            json={"max_equity_usdt": "500"},
            headers={"X-TOTP-Code": code},
        )
        assert r_ext.status_code == 422

        audits = (await client.get("/api/admin/v1/audit-logs")).json()["data"]
        assert any(
            "before" in (a.get("details") or {}) and "after" in (a.get("details") or {})
            for a in audits
        )

    await engine.dispose()


async def test_oms_degrade_precision_capped_and_ccxt_live_fail_closed() -> None:
    shield = LynxShield(signing_secret="batch1-test-shield-secret")
    oms = OrderManager(shield=shield)

    class _BadPrecisionAdapter:
        exchange = "okx"
        calls = 0

        async def create_order(self, _req: Any) -> Any:
            self.calls += 1
            raise InvalidPrecisionError("tick size invalid", exchange="okx")

        async def load_markets(self) -> dict[str, MarketInfo]:
            return {
                "BTC/USDT": MarketInfo(
                    symbol="BTC/USDT",
                    exchange_symbol="BTC_USDT",
                    base="BTC",
                    quote="USDT",
                    settle=None,
                    market_type=MarketType.SPOT,
                    price_precision=Decimal("0.1"),
                    amount_precision=Decimal("0.01"),
                    tick_size=Decimal("0.1"),
                    step_size=Decimal("0.01"),
                    min_amount=Decimal("0.02"),
                    max_amount=None,
                    min_notional=Decimal("10"),
                    contract_size=Decimal("1"),
                )
            }

    intent = OrderIntent(
        intent_id="deg-cap-1",
        tenant_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        bot_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.SPOT,
        symbol="BTC/USDT",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal(
            "0.01"
        ),  # 触发交易所精度错误后降级校验低于 min_amount，应安全中止为 REJECTED
        price=Decimal("50000"),
        reference_price=Decimal("50000"),
        leverage=Decimal("1"),
        stop_loss_price=Decimal("48000"),
    )
    policy = RiskPolicy.from_mode(TradingMode.CONSERVATIVE)
    acct = AccountRiskSnapshot(Decimal("10000"), Decimal("10000"), Decimal("10000"), ZERO)
    eval_res = shield.evaluate(intent, policy=policy, account=acct)
    assert eval_res.token is not None

    adapter: Any = _BadPrecisionAdapter()
    rec = await oms.submit_idempotent(intent, risk_token=eval_res.token, adapter=adapter)
    assert rec.status == OmsOrderStatus.REJECTED
    assert adapter.calls == 1

    # CcxtAdapter 实盘未支持原生权限接口时保守返回 withdraw=True
    class _FakeGate:
        async def fetch_balance(self, _params: Any = None) -> dict[str, Any]:
            return {"free": {}, "used": {}, "total": {}}

    gate_live = CcxtAdapter(exchange="gate", env=AccountEnvironment.LIVE, client=_FakeGate())
    perm = await gate_live.check_api_permissions()
    assert perm.withdraw is True


async def test_nowpayments_live_invoice_uses_http_client() -> None:
    def _handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/payment"
        return httpx.Response(
            201,
            json={
                "payment_id": "np_real_999",
                "pay_address": "TRealAddress999",
                "pay_amount": "29.0",
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    provider = NowPaymentsProvider(
        api_key="real_live_key_1234567890", ipn_secret="sec", http_client=client
    )
    inv = await provider.create_invoice(
        order_no="ORD-1",
        amount_usdt=Decimal("29"),
        network="TRC20",
        description="Pro",
        expires_at=utc_now() + timedelta(minutes=30),
    )
    assert inv.provider_payment_id == "np_real_999"
    assert inv.pay_address == "TRealAddress999"
    await client.aclose()
