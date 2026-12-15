"""V2 全模块 API 集成测试：Terminal / Guard / IF->THEN / Hub / 白标 / PWA+TMA / 开放 API。"""

import hashlib
import hmac
import io
import json
import time
import urllib.parse
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from alphalynx_api.auth import get_public_db_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.routes.exchange_accounts import (
    AccountPermissionCheck,
    get_account_permission_checker,
)
from alphalynx_api.security.passwords import hash_password
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    BotFill,
    ExchangeAccount,
    ExchangeCredential,
    PaymentOrder,
    Role,
    TelegramBinding,
    Tenant,
    TradingModeProfile,
    User,
    UserRole,
)
from alphalynx_shared.enums import RoleCode
from alphalynx_shared.types import utc_now
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession


async def test_v2_all_modules_end_to_end(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'v2_modules.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    t_id = uuid.uuid4()
    u1_id = uuid.uuid4()
    u2_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    acc1_id = uuid.uuid4()
    acc2_id = uuid.uuid4()
    u2_acc_id = uuid.uuid4()
    cred1_id = uuid.uuid4()
    prof1_id = uuid.uuid4()
    bot1_id = uuid.uuid4()
    now = utc_now()

    async with sf() as s, s.begin():
        role_admin = Role(code=RoleCode.SUPER_ADMIN.value, name="Super Admin")
        role_user = Role(code=RoleCode.USER.value, name="User")
        s.add_all([role_admin, role_user])
        await s.flush()

        s.add(
            Tenant(
                id=t_id,
                name="QuantDesk WhiteLabel",
                slug="quantdesk",
                plan_tier="pro",
                custom_domain="trade.quantdesk.io",
                ssl_auto_issued=True,
                brand_name="QuantDesk Pro",
                theme_config_json={"primary": "#14F195", "secondary": "#9945FF"},
                revenue_share_pct=Decimal("25"),
            )
        )
        s.add_all(
            [
                User(
                    id=u1_id,
                    tenant_id=t_id,
                    email="u1@quantdesk.io",
                    display_name="LeaderOne",
                    password_hash=hash_password("StrongPass#2026"),
                    email_verified=True,
                ),
                User(
                    id=u2_id,
                    tenant_id=t_id,
                    email="u2@quantdesk.io",
                    display_name="FollowerTwo",
                    password_hash=hash_password("StrongPass#2026"),
                    email_verified=True,
                ),
                User(
                    id=admin_id,
                    tenant_id=t_id,
                    email="admin@quantdesk.io",
                    display_name="SuperAdmin",
                    password_hash=hash_password("StrongPass#2026"),
                    email_verified=True,
                    is_admin=True,
                ),
            ]
        )
        await s.flush()
        s.add_all(
            [
                UserRole(tenant_id=t_id, user_id=u1_id, role_id=role_user.id),
                UserRole(tenant_id=t_id, user_id=u2_id, role_id=role_user.id),
                UserRole(tenant_id=t_id, user_id=admin_id, role_id=role_admin.id),
            ]
        )
        s.add_all(
            [
                ExchangeAccount(
                    id=acc1_id,
                    tenant_id=t_id,
                    user_id=u1_id,
                    exchange="okx",
                    env="demo",
                    label="OKX Demo 1",
                    key_id="k1",
                    dek_nonce_b64="n",
                    encrypted_dek_b64="d",
                    encrypted_key={"nonce_b64": "a", "ciphertext_b64": "b"},
                    encrypted_secret={"nonce_b64": "a", "ciphertext_b64": "b"},
                    key_fingerprint="fp-v2-1",
                    masked_api_key="okx1***1111",
                    permissions={"read": True, "trade": True, "withdraw": False},
                    status="active",
                ),
                ExchangeAccount(
                    id=acc2_id,
                    tenant_id=t_id,
                    user_id=u1_id,
                    exchange="binance",
                    env="testnet",
                    label="BN Testnet 2",
                    key_id="k2",
                    dek_nonce_b64="n",
                    encrypted_dek_b64="d",
                    encrypted_key={"nonce_b64": "a", "ciphertext_b64": "b"},
                    encrypted_secret={"nonce_b64": "a", "ciphertext_b64": "b"},
                    key_fingerprint="fp-v2-2",
                    masked_api_key="bn2***2222",
                    permissions={"read": True, "trade": True, "withdraw": False},
                    status="active",
                ),
                ExchangeAccount(
                    id=u2_acc_id,
                    tenant_id=t_id,
                    user_id=u2_id,
                    exchange="okx",
                    env="demo",
                    label="U2 OKX Demo",
                    key_id="k3",
                    dek_nonce_b64="n",
                    encrypted_dek_b64="d",
                    encrypted_key={"nonce_b64": "a", "ciphertext_b64": "b"},
                    encrypted_secret={"nonce_b64": "a", "ciphertext_b64": "b"},
                    key_fingerprint="fp-v2-3",
                    masked_api_key="u2k***3333",
                    permissions={"read": True, "trade": True, "withdraw": False},
                    status="active",
                ),
                ExchangeCredential(
                    id=cred1_id,
                    tenant_id=t_id,
                    user_id=u1_id,
                    exchange="okx",
                    environment="demo",
                    label="Cred1",
                    masked_api_key="okx1***1111",
                    key_fingerprint="fp-cred-v2",
                    encrypted_envelope={"version": 1},
                ),
                TradingModeProfile(
                    id=prof1_id,
                    tenant_id=t_id,
                    user_id=u1_id,
                    name="Steady",
                    mode="steady",
                    max_leverage=Decimal("3"),
                    risk_per_trade_pct=Decimal("1.5"),
                    daily_loss_limit_pct=Decimal("3"),
                    max_drawdown_limit_pct=Decimal("12"),
                    allowed_strategies=["trend_following"],
                    is_circuit_breaker_enabled=True,
                    is_default=True,
                ),
            ]
        )
        await s.flush()
        s.add(
            Bot(
                id=bot1_id,
                tenant_id=t_id,
                user_id=u1_id,
                credential_id=cred1_id,
                profile_id=prof1_id,
                name="Verified Leader Bot",
                exchange="okx",
                environment="live",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                strategy_code="trend_following",
                trading_mode="steady",
                allocated_equity_usdt=Decimal("1000"),
                current_equity_usdt=Decimal("1240"),
                peak_equity_usdt=Decimal("1260"),
                total_funding_usdt=Decimal("4.25"),
            )
        )
        s.add(
            BotFill(
                tenant_id=t_id,
                user_id=u1_id,
                bot_id=bot1_id,
                exchange_trade_id="fill-v2-1",
                exchange="okx",
                symbol="BTC/USDT:USDT",
                side="buy",
                price=Decimal("90000"),
                amount=Decimal("0.1"),
                fee=Decimal("2.5"),
                fee_currency="USDT",
                realized_pnl=Decimal("120.5"),
                executed_at=now - timedelta(hours=1),
            )
        )
        s.add(
            TelegramBinding(
                tenant_id=t_id,
                user_id=u1_id,
                chat_id="987654321",
                username="leader_one",
                bind_code="TG1234",
                is_verified=True,
            )
        )
        s.add(
            PaymentOrder(
                tenant_id=t_id,
                user_id=u1_id,
                order_no="ORD-WL-1",
                plan_code="pro",
                billing_cycle="monthly",
                amount_usdt=Decimal("100"),
                provider="nowpayments",
                status="paid",
                idempotency_key="wl-pay-1",
                expires_at=now + timedelta(days=1),
            )
        )

    settings = ApiSettings(env="development", database_url=db_url)
    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf
    app.state.telegram_bot_token = "123456:TEST_TG_BOT_TOKEN"

    async def _override_public() -> AsyncIterator[AsyncSession]:
        async with sf() as session:
            try:
                yield session
                if session.in_transaction():
                    await session.commit()
            except Exception:
                if session.in_transaction():
                    await session.rollback()
                raise

    async def _fake_perm(*_a: Any, **_k: Any) -> AccountPermissionCheck:
        return AccountPermissionCheck(read=True, trade=True, withdraw=False, ip_restricted=True)

    app.dependency_overrides[get_public_db_session] = _override_public
    app.dependency_overrides[get_account_permission_checker] = lambda: _fake_perm

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 登录 u1 / u2 / admin
        t1 = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "u1@quantdesk.io", "password": "StrongPass#2026"},
            )
        ).json()["data"]["access_token"]
        t2 = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "u2@quantdesk.io", "password": "StrongPass#2026"},
            )
        ).json()["data"]["access_token"]
        ta = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "admin@quantdesk.io", "password": "StrongPass#2026"},
            )
        ).json()["data"]["access_token"]
        h1 = {"Authorization": f"Bearer {t1}"}
        h2 = {"Authorization": f"Bearer {t2}"}
        ha = {"Authorization": f"Bearer {ta}"}

        # 1. Lynx Terminal：风险预算预览 + 多账户按比例拆单 + 拖拽修改 TP/SL + Esc 批量撤单
        prev = await client.post(
            "/api/v1/terminal/preview",
            json={
                "side": "buy",
                "entry_price": "95000",
                "risk_usdt": "100",
                "sl_price": "93000",
                "leverage": "2",
            },
            headers=h1,
        )
        assert prev.status_code == 200
        assert prev.json()["data"]["computed_quantity"] == "0.0500"

        placed = await client.post(
            "/api/v1/terminal/orders",
            json={
                "accounts": [
                    {"exchange_account_id": str(acc1_id), "ratio_pct": "60"},
                    {"exchange_account_id": str(acc2_id), "ratio_pct": "40"},
                ],
                "symbol": "BTC/USDT:USDT",
                "side": "buy",
                "order_type": "limit",
                "quantity": "0.02",
                "price": "95000",
                "reference_price": "95000",
                "leverage": "2",
                "sl_price": "92000",
                "tp1_price": "98000",
                "tp1_ratio_pct": "50",
                "tp2_price": "101000",
                "tp2_ratio_pct": "30",
                "trailing_stop_pct": "1.5",
                "account_equity_usdt": "10000",
            },
            headers=h1,
        )
        assert placed.status_code == 201
        orders = placed.json()["data"]["orders"]
        assert len(orders) == 2

        drag = await client.patch(
            f"/api/v1/terminal/orders/{orders[0]['id']}/tpsl",
            json={"tp1_price": "99000", "sl_price": "93000"},
            headers=h1,
        )
        assert drag.status_code == 200
        assert Decimal(drag.json()["data"]["tp1_price"]) == Decimal("99000")

        esc = await client.post(
            "/api/v1/terminal/orders/cancel-all",
            json={"confirmed": True},
            headers=h1,
        )
        assert esc.status_code == 200
        assert esc.json()["data"]["canceled_count"] == 2

        # 2. Lynx Guard：创建规则并接管评估手动仓位
        gr = await client.post(
            "/api/v1/guard/rules",
            json={
                "name": "OKX BTC 守护",
                "exchange": "okx",
                "symbol": "BTC/USDT:USDT",
                "direction": "long",
                "sl_mode": "fixed_pct",
                "sl_value": "2",
                "tp_pct": "6",
                "breakeven_trigger_pct": "2",
                "liq_alert_pct": "8",
                "liq_auto_reduce_pct": "50",
            },
            headers=h1,
        )
        assert gr.status_code == 201
        gev = await client.post(
            "/api/v1/guard/evaluate",
            json={
                "exchange_account_id": str(acc1_id),
                "exchange": "okx",
                "environment": "demo",
                "symbol": "BTC/USDT:USDT",
                "direction": "long",
                "quantity": "0.04",
                "entry_price": "90000",
                "mark_price": "93000",
                "liquidation_price": "88000",
                "leverage": "3",
            },
            headers=h1,
        )
        assert gev.status_code == 200
        assert gev.json()["data"]["breakeven_triggered"] is True
        assert gev.json()["data"]["liquidation_alert_triggered"] is True

        # 3. IF -> THEN 自动化 + 宏观事件日历
        mev = await client.post(
            "/api/admin/v1/macro-events",
            json={
                "code": "FOMC",
                "title": "FOMC 利率决议",
                "event_time_utc": (now + timedelta(minutes=20)).isoformat(),
            },
            headers=ha,
        )
        assert mev.status_code == 201
        tpls = (await client.get("/api/v1/automation/templates")).json()["data"]
        fomc_tpl = tpls[1]
        ar = await client.post(
            "/api/v1/automation/rules",
            json={
                "name": fomc_tpl["name"],
                "condition_tree": fomc_tpl["condition_tree"],
                "action_type": fomc_tpl["action_type"],
                "action_params": fomc_tpl["action_params"],
                "cooldown_seconds": 600,
            },
            headers=h1,
        )
        assert ar.status_code == 201
        ares = await client.post(
            "/api/v1/automation/evaluate",
            json={"prices": {"BTC/USDT:USDT": "95000"}},
            headers=h1,
        )
        assert ares.status_code == 200
        assert ares.json()["data"][0]["status"] == "triggered"

        # 4. Lynx Hub 策略商品 + 跟单 + 实盘榜单 + 模拟交易大赛
        hl = await client.post(
            "/api/v1/hub/v2/listings",
            json={"bot_id": str(bot1_id), "title": "实盘趋势王者", "monthly_price_usdt": "50"},
            headers=h1,
        )
        assert hl.status_code == 201
        listing_id = hl.json()["data"]["id"]
        assert Decimal(hl.json()["data"]["verified_roi_pct"]) == Decimal("24.00")

        flw = await client.post(
            f"/api/v1/hub/v2/listings/{listing_id}/follow",
            json={"exchange_account_id": str(u2_acc_id), "copy_ratio": "0.5"},
            headers=h2,
        )
        assert flw.status_code == 200
        fan = await client.post(
            "/api/v1/hub/v2/follow/fanout-preview",
            json={"listing_id": listing_id, "notional_usdt": "500"},
            headers=h1,
        )
        assert fan.status_code == 200
        assert fan.json()["data"][0]["executed"] is True

        comp = await client.post(
            "/api/admin/v1/hub/competitions",
            json={
                "title": "冬季模拟交易排位赛",
                "start_at": now.isoformat(),
                "end_at": (now + timedelta(days=7)).isoformat(),
            },
            headers=ha,
        )
        assert comp.status_code == 201
        comp_id = comp.json()["data"]["id"]
        join_c = await client.post(
            f"/api/v1/hub/v2/competitions/{comp_id}/join",
            json={"exchange_account_id": str(u2_acc_id), "initial_equity_usdt": "10000"},
            headers=h2,
        )
        assert join_c.status_code == 200

        # 5. 白标域名解析 + 租户管理员后台 + 超级结算
        wl = await client.get("/api/v1/tenant/theme", headers={"Host": "trade.quantdesk.io"})
        assert wl.status_code == 200
        assert wl.json()["data"]["is_whitelabel"] is True
        assert wl.json()["data"]["brand_name"] == "QuantDesk Pro"
        settle = await client.get(f"/api/admin/v1/tenants/{t_id}/settlement", headers=ha)
        assert settle.status_code == 200
        assert Decimal(settle.json()["data"]["gross_revenue_usdt"]) == Decimal("100")
        assert settle.json()["data"]["platform_fee_usdt"] == "25.00"

        # 6. PWA + Telegram Mini App initData HMAC 验签
        tg_user_json = json.dumps({"id": 987654321, "username": "leader_one"})
        pairs = {"auth_date": str(int(time.time())), "user": tg_user_json}
        check_str = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        sec_key = hmac.new(b"WebAppData", b"123456:TEST_TG_BOT_TOKEN", hashlib.sha256).digest()
        sig = hmac.new(sec_key, check_str.encode(), hashlib.sha256).hexdigest()
        init_data = urllib.parse.urlencode({**pairs, "hash": sig})
        tma = await client.post("/api/v1/tma/auth", json={"init_data": init_data})
        assert tma.status_code == 200
        assert tma.json()["data"]["bound"] is True
        assert tma.json()["data"]["access_token"]

        # 7. AI 套件 + Open API HMAC Key + 交易日记与 CSV/XLSX 导出
        brief = await client.post("/api/v1/ai/suite/briefings/generate", json={}, headers=h1)
        assert brief.status_code == 200
        coach = await client.post("/api/v1/ai/suite/coach/analyze", json={}, headers=h1)
        assert coach.status_code == 200
        blocks = await client.post(
            "/api/v1/ai/suite/blocks/from-nl",
            json={"prompt": "用网格策略做 ETH 震荡"},
            headers=h1,
        )
        assert blocks.status_code == 200
        assert blocks.json()["data"]["compiled_config"]["strategy_code"] == "futures_grid"

        api_key_res = await client.post(
            "/api/v1/developer/keys",
            json={"name": "External Bot", "scopes": ["readonly"]},
            headers=h1,
        )
        assert api_key_res.status_code == 201
        kd = api_key_res.json()["data"]
        ts_str = str(int(time.time()))
        sign_str = f"{ts_str}:GET:/api/open/v1/account/summary:"
        hmac_sig = hmac.new(
            kd["api_secret"].encode(), sign_str.encode(), hashlib.sha256
        ).hexdigest()
        open_res = await client.get(
            "/api/open/v1/account/summary",
            headers={"X-ALX-KEY": kd["key_id"], "X-ALX-TS": ts_str, "X-ALX-SIGN": hmac_sig},
        )
        assert open_res.status_code == 200
        assert open_res.json()["data"]["bots_count"] == 1

        # 越权作用域拒绝 (仅有 readonly 无 bot_control)
        sign_ctrl = f"{ts_str}:POST:/api/open/v1/bots/{bot1_id}/control:"
        sig_ctrl = hmac.new(
            kd["api_secret"].encode(), sign_ctrl.encode(), hashlib.sha256
        ).hexdigest()
        deny_res = await client.post(
            f"/api/open/v1/bots/{bot1_id}/control",
            headers={"X-ALX-KEY": kd["key_id"], "X-ALX-TS": ts_str, "X-ALX-SIGN": sig_ctrl},
        )
        assert deny_res.status_code == 403

        # 交易日记 + XLSX 报表导出
        j_res = await client.post(
            "/api/v1/journal/entries",
            json={
                "fill_ref_id": "fill-v2-1",
                "exchange": "okx",
                "symbol": "BTC/USDT:USDT",
                "notes": "突破回踩完美买点",
                "tags": ["trend", "breakout"],
            },
            headers=h1,
        )
        assert j_res.status_code == 201
        xlsx_res = await client.get("/api/v1/reports/export?format=xlsx", headers=h1)
        assert xlsx_res.status_code == 200
        wb = load_workbook(io.BytesIO(xlsx_res.content))
        assert "Fills" in wb.sheetnames and "Summary" in wb.sheetnames

    await engine.dispose()
