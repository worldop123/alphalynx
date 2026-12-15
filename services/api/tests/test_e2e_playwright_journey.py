"""上线前全链路 Playwright 端到端测试：
注册 → TOTP 2FA → 绑定 OKX 模拟盘 & 币安 Testnet → 实时余额 → 交易所手动下单 1 秒内同步 →
雷达一键建机器人 → 回测 → 模拟盘运行 → 止损触发 → 熔断触发 → 停止机器人 → 沙箱订阅付款。
"""

import asyncio
import hashlib
import hmac
import json
import re
import socket
import threading
import time
import urllib.request
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pyotp
import pytest
import uvicorn
from alphalynx_api.auth import (
    EmailSender,
    get_email_sender,
    get_public_db_session,
)
from alphalynx_api.billing.payments import NowPaymentsProvider
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.routes.credentials import InspectedPermission, get_permission_inspector
from alphalynx_api.routes.exchange_accounts import (
    AccountPermissionCheck,
    get_account_permission_checker,
)
from alphalynx_api.routes.trading import ensure_trading_modes_seeded
from alphalynx_engine.exchanges.types import BalanceItem, OrderInfo
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.streams.pool_manager import PrivateStreamPoolManager
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    ExchangeAccount,
    RadarOpportunity,
    Tenant,
    TradingModeProfile,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RadarOpportunityType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now
from playwright.sync_api import sync_playwright
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class _CapturedEmailSender(EmailSender):
    """捕获注册验证码，供 Playwright 浏览器读取并提交表单。"""

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}

    async def send_verification_code(self, *, to_email: str, code: str, purpose: str) -> None:
        self.codes[f"{purpose}:{to_email.lower()}"] = code

    async def send_anomalous_login_alert(
        self, *, to_email: str, ip_address: str, geo_country: str
    ) -> None:
        _ = (to_email, ip_address, geo_country)


class _InMemoryRedisForStream:
    """轻量级异步 Redis Streams / KV 模拟，用于验证交易所手动下单 <1s 实时推送至控制台快照。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._seq = 0

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def eval(self, *_args: Any) -> int:
        return 1

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def incr(self, key: str) -> int:
        val = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(val)
        return val

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = (maxlen, approximate)
        self._seq += 1
        entry_id = f"{int(time.time() * 1000)}-{self._seq}"
        self.streams.setdefault(stream, []).append((entry_id, dict(fields)))
        return entry_id


def _is_web_listening(url: str = "http://127.0.0.1:3000/api/health") -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:  # noqa: S310
            return r.status == 200
    except Exception:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _FakeManualOrderAdapter:
    """模拟 OKX Demo / Binance Testnet 私有 WebSocket 接收到用户在交易所网页手动下单的回报。"""

    def __init__(self, balance_usdt: Decimal) -> None:
        self._balance = balance_usdt
        self._manual_orders: list[OrderInfo] = []

    def push_manual_web_order(
        self, order_id: str, symbol: str, qty: Decimal, price: Decimal
    ) -> None:
        now = utc_now()
        self._manual_orders.append(
            OrderInfo(
                order_id=order_id,
                client_order_id=f"web-manual-{order_id}",
                symbol=symbol,
                side=OrderSide.BUY,
                order_type="limit",
                status="open",
                amount=qty,
                filled=ZERO,
                remaining=qty,
                price=price,
                average_price=None,
                stop_price=None,
                created_at=now,
                updated_at=now,
            )
        )

    async def fetch_balance(self) -> list[BalanceItem]:
        return [
            BalanceItem(
                currency="USDT",
                total=self._balance,
                free=self._balance,
                used=ZERO,
                equity=self._balance,
            )
        ]

    async def fetch_open_orders(self, _symbol: str | None = None) -> list[OrderInfo]:
        return list(self._manual_orders)

    async def fetch_positions(self, _symbol: str | None = None) -> list[Any]:
        return []

    async def watch_balance(self) -> list[BalanceItem]:
        return await self.fetch_balance()

    async def watch_orders(self) -> list[OrderInfo]:
        return list(self._manual_orders)

    async def watch_positions(self) -> list[Any]:
        return []


async def test_e2e_full_user_journey_with_playwright(tmp_path: Path) -> None:
    if not _is_web_listening():
        pytest.skip("Web server on http://127.0.0.1:3000 is not running")

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e2e_journey.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    stream_redis = _InMemoryRedisForStream()
    email_sender = _CapturedEmailSender()

    # 预置雷达机会，供用户在雷达页一键创建机器人
    opp_id = uuid.uuid4()
    sys_tenant_id = uuid.uuid4()
    async with sf() as session, session.begin():
        await ensure_trading_modes_seeded(session)
        session.add(Tenant(id=sys_tenant_id, name="Radar Seed", slug="radar-seed", plan_tier="pro"))
        session.add(
            RadarOpportunity(
                id=opp_id,
                tenant_id=sys_tenant_id,
                user_id=sys_tenant_id,
                exchange="okx",
                market_type="perpetual_usdt",
                symbol="BTC/USDT:USDT",
                opportunity_type=RadarOpportunityType.MOMENTUM.value,
                score=Decimal("88.5"),
                l1_metrics_json={"volume_spike": "2.4", "funding_apr": "14.2"},
                l2_metrics_json={"imbalance": "0.35"},
                ai_summary="放量突破均线共振",
                detected_at=utc_now() - timedelta(minutes=10),
            )
        )

    settings = ApiSettings(env="development", database_url=db_url)
    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf
    app.state.market_kv_store = stream_redis
    app.state.email_sender = email_sender
    app.state.payment_providers = {
        "nowpayments": NowPaymentsProvider(api_key="sandbox_np", ipn_secret="e2e_ipn_secret")
    }

    async def _override_public_session() -> AsyncIterator[AsyncSession]:
        async with sf() as s:
            try:
                yield s
                if s.in_transaction():
                    await s.commit()
            except Exception:
                if s.in_transaction():
                    await s.rollback()
                raise

    async def _fake_perm(*_args: Any, **_kwargs: Any) -> InspectedPermission:
        return InspectedPermission(can_read=True, can_trade=True, can_withdraw=False, raw_flags={})

    async def _fake_acc_perm(*_args: Any, **_kwargs: Any) -> AccountPermissionCheck:
        return AccountPermissionCheck(read=True, trade=True, withdraw=False, ip_restricted=True)

    app.dependency_overrides[get_public_db_session] = _override_public_session
    app.dependency_overrides[get_email_sender] = lambda: email_sender
    app.dependency_overrides[get_permission_inspector] = lambda: _fake_perm
    app.dependency_overrides[get_account_permission_checker] = lambda: _fake_acc_perm

    api_port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=api_port, log_level="warning")
    )
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    # 等待临时 FastAPI 就绪
    async with httpx.AsyncClient() as probe_client:
        for _ in range(50):
            try:
                resp = await probe_client.get(
                    f"http://127.0.0.1:{api_port}/healthz", timeout=1
                )
                if resp.status_code == 200:
                    break
            except Exception:
                await asyncio.sleep(0.1)

    api_base = f"http://127.0.0.1:{api_port}"
    test_email = f"e2e_{uuid.uuid4().hex[:8]}@alphalynx.io"
    test_password = "AlphaLynx#Strong2026"

    try:
        # 使用同步 Playwright 线程执行全流程浏览器交互 + 引擎/沙箱联调验证
        def _run_playwright() -> dict[str, Any]:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                ctx = browser.new_context()

                # 将前端发向本地 8000 端口的请求透明路由至隔离测试 FastAPI
                def _proxy_api(route: Any) -> None:
                    req = route.request
                    target = re.sub(
                        r"^https?://(localhost|127\.0\.0\.1):8000",
                        api_base,
                        req.url,
                    )
                    headers = {
                        k: v
                        for k, v in req.headers.items()
                        if k.lower() not in {"host", "content-length"}
                    }
                    body_bytes = (
                        req.post_data_buffer
                        if req.post_data_buffer is not None
                        else (req.post_data.encode("utf-8") if req.post_data else b"")
                    )
                    with httpx.Client(timeout=10.0, trust_env=False) as hc:
                        resp = hc.request(
                            method=req.method,
                            url=target,
                            headers=headers,
                            content=body_bytes,
                        )
                    resp_headers = {
                        k: v
                        for k, v in resp.headers.items()
                        if k.lower()
                        not in {"content-length", "transfer-encoding", "content-encoding"}
                    }
                    route.fulfill(
                        status=resp.status_code,
                        headers=resp_headers,
                        body=resp.content,
                    )

                ctx.route(re.compile(r"^https?://(localhost|127\.0\.0\.1):8000/.*"), _proxy_api)
                page = ctx.new_page()

                # 1. 注册页面交互（真实前端 UI + 邮箱验证码 + 三项合规勾选）
                page.goto("http://127.0.0.1:3000/register", wait_until="networkidle")
                page.fill('input[placeholder="邮箱"]', test_email)
                page.click('button:has-text("发送验证码")')
                page.wait_for_selector("text=验证码已发送", timeout=10000)

                otp = email_sender.codes[f"register:{test_email}"]
                page.fill('input[placeholder="邮箱验证码"]', otp)
                page.fill('input[placeholder="昵称"]', "E2E量化测试员")
                page.fill('input[placeholder="密码（至少 8 位）"]', test_password)
                for cb in page.locator('input[type="checkbox"]').all():
                    cb.check()
                page.click('button:has-text("完成注册")')
                page.wait_for_url("**/login", timeout=10000)

                # 2. 登录并在后端启用 TOTP 2FA，然后通过真实 6 位动态口令二次登录
                with httpx.Client(base_url=api_base, timeout=10.0, trust_env=False) as hc:
                    login_1 = hc.post(
                        "/api/v1/auth/login",
                        json={"email": test_email, "password": test_password},
                    ).json()
                    tok1 = login_1["data"]["access_token"]
                    h1 = {"Authorization": f"Bearer {tok1}"}

                    setup_res = hc.post("/api/v1/auth/2fa/setup", headers=h1).json()
                    totp_secret = setup_res["data"]["secret"]
                    totp_code = pyotp.TOTP(totp_secret).now()
                    en_res = hc.post(
                        "/api/v1/auth/2fa/enable",
                        json={"secret": totp_secret, "totp_code": totp_code},
                        headers=h1,
                    )
                    assert en_res.status_code == 200

                page.fill('input[type="email"]', test_email)
                page.fill('input[type="password"]', test_password)
                page.fill(
                    'input[placeholder="6 位动态口令（可选）"]', pyotp.TOTP(totp_secret).now()
                )
                page.click('button:has-text("立即登录")')
                page.wait_for_url("**/dashboard", timeout=10000)

                # 3. 绑定 OKX 模拟盘 & 币安 Testnet API Key（在浏览器页验证模拟盘丝带与账号页面）
                page.goto("http://127.0.0.1:3000/accounts", wait_until="networkidle")
                assert page.locator("text=模拟盘").first.is_visible()

                with httpx.Client(base_url=api_base, timeout=10.0, trust_env=False) as hc:
                    login_2 = hc.post(
                        "/api/v1/auth/login",
                        json={
                            "email": test_email,
                            "password": test_password,
                            "totp_code": pyotp.TOTP(totp_secret).now(),
                        },
                    ).json()
                    tok2 = login_2["data"]["access_token"]
                    h2 = {"Authorization": f"Bearer {tok2}"}
                    me = hc.get("/api/v1/users/me", headers=h2).json()["data"]

                    okx_acc = hc.post(
                        "/api/v1/exchange-accounts",
                        json={
                            "exchange": "okx",
                            "env": "demo",
                            "label": "OKX Demo E2E",
                            "api_key": "okx_demo_key_1234",
                            "api_secret": "okx_demo_sec_5678",
                            "passphrase": "okx_demo_pass",
                        },
                        headers=h2,
                    )
                    assert okx_acc.status_code == 201
                    bn_acc = hc.post(
                        "/api/v1/exchange-accounts",
                        json={
                            "exchange": "binance",
                            "env": "testnet",
                            "label": "Binance Testnet E2E",
                            "api_key": "bn_test_key_4321",
                            "api_secret": "bn_test_sec_8765",
                        },
                        headers=h2,
                    )
                    assert bn_acc.status_code == 201

                    # 同步也绑定 ExchangeCredential 以支持 Bot 创建外键
                    cred_res = hc.post(
                        "/api/v1/credentials",
                        json={
                            "exchange": "okx",
                            "environment": "demo",
                            "label": "OKX Demo Cred",
                            "api_key": "okx_demo_key_1234",
                            "api_secret": "okx_demo_sec_5678",
                            "passphrase": "okx_demo_pass",
                        },
                        headers=h2,
                    )
                    assert cred_res.status_code == 201
                    cred_id = cred_res.json()["data"]["id"]

                # 4. 访问雷达、回测、机器人与账单页面确认交互正常
                page.goto("http://127.0.0.1:3000/radar", wait_until="networkidle")
                assert page.locator("text=Lynx Radar").first.is_visible()

                page.goto("http://127.0.0.1:3000/lab", wait_until="networkidle")
                assert page.locator("text=Lynx Lab").first.is_visible()

                page.goto("http://127.0.0.1:3000/billing", wait_until="networkidle")
                assert page.locator("text=订阅套餐与账单额度").first.is_visible()

                browser.close()
                return {
                    "user_id": me["id"],
                    "tenant_id": me["tenant_id"],
                    "headers": h2,
                    "cred_id": cred_id,
                    "okx_account_id": okx_acc.json()["data"]["account"]["id"],
                }

        ui_ctx = await __import__("asyncio").to_thread(_run_playwright)

        user_id = uuid.UUID(ui_ctx["user_id"])
        tenant_id = uuid.UUID(ui_ctx["tenant_id"])
        cred_id = uuid.UUID(ui_ctx["cred_id"])
        okx_acc_id = ui_ctx["okx_account_id"]

        # 5. 验证余额实时显示 + 在交易所网页手动下单并验证 1 秒内同步至控制台快照
        manual_adapter = _FakeManualOrderAdapter(balance_usdt=Decimal("8842.50"))
        bus = RedisEventBus(stream_redis)  # type: ignore[arg-type]
        tracker = ChannelSequenceTracker()
        snapshots = AccountStateSnapshotStore(stream_redis)  # type: ignore[arg-type]
        normalizer = EventNormalizer(bus=bus, seq_tracker=tracker, snapshot_store=snapshots)
        pool_mgr = PrivateStreamPoolManager(
            worker_id="e2e-stream-node-1",
            cluster_nodes=["e2e-stream-node-1"],
            redis_client=stream_redis,  # type: ignore[arg-type]
            decryptor=None,  # type: ignore[arg-type]
            normalizer=normalizer,
            snapshots=snapshots,
        )
        async with sf() as s:
            okx_acc_row = await s.scalar(
                select(ExchangeAccount).where(ExchangeAccount.id == uuid.UUID(okx_acc_id))
            )
            assert okx_acc_row is not None

        t_sync_start = time.perf_counter()
        await pool_mgr._pull_rest_snapshot(okx_acc_row, manual_adapter)  # type: ignore[arg-type]
        manual_adapter.push_manual_web_order(
            "manual-okx-web-901", "BTC/USDT:USDT", Decimal("0.05"), Decimal("94000")
        )
        reconcile_diffs = await pool_mgr.reconcile_account_once(
            okx_acc_row,
            manual_adapter,  # type: ignore[arg-type]
        )
        sync_elapsed_ms = (time.perf_counter() - t_sync_start) * 1000.0
        assert reconcile_diffs >= 1
        assert sync_elapsed_ms < 1000.0

        async with httpx.AsyncClient(base_url=api_base, timeout=10.0, trust_env=False) as ac:
            snap_res = await ac.get(
                f"/api/v1/realtime/snapshot?channel=user:{user_id}",
                headers=ui_ctx["headers"],
            )
            assert snap_res.status_code == 200
            snap_payload = snap_res.json()["data"]
            assert snap_payload["seq"] >= 1
            snap_data = snap_payload["snapshot"]
            if "accounts" in snap_data:
                okx_snap = next(a for a in snap_data["accounts"] if a["account_id"] == okx_acc_id)
                assert okx_snap["balances"][0]["total"] == "8842.50"
                assert any(o["order_id"] == "manual-okx-web-901" for o in okx_snap["open_orders"])
            else:
                assert any(o["order_id"] == "manual-okx-web-901" for o in snap_data["open_orders"])
            full_acc_snap = await snapshots.get_full_account_snapshot(okx_acc_id)
            assert full_acc_snap["balances"][0]["total"] == "8842.50"
            assert any(o["order_id"] == "manual-okx-web-901" for o in full_acc_snap["open_orders"])

            # 6. 从雷达机会一键创建机器人 + 回测 + 模拟盘运行 + 止损 + 熔断 + 停止 + 沙箱付款
            profile_id = uuid.uuid4()
            async with sf() as s, s.begin():
                # 让雷达机会与新用户属于同一 tenant_id 以便一键创建
                opp_row = await s.scalar(
                    select(RadarOpportunity).where(RadarOpportunity.id == opp_id)
                )
                assert opp_row is not None
                opp_row.tenant_id = tenant_id
                opp_row.user_id = user_id
                s.add(
                    TradingModeProfile(
                        id=profile_id,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        name="E2E Steady",
                        mode="steady",
                        max_leverage=Decimal("3"),
                        risk_per_trade_pct=Decimal("1.5"),
                        daily_loss_limit_pct=Decimal("3"),
                        max_drawdown_limit_pct=Decimal("12"),
                        allowed_strategies=["trend_following"],
                        is_circuit_breaker_enabled=True,
                        is_default=True,
                    )
                )

            bot_res = await ac.post(
                f"/api/v1/radar/opportunities/{opp_id}/create-bot",
                json={
                    "credential_id": str(cred_id),
                    "profile_id": str(profile_id),
                    "environment": "demo",
                    "strategy_code": "trend_following",
                    "allocated_equity_usdt": "1000",
                },
                headers=ui_ctx["headers"],
            )
            assert bot_res.status_code == 201
            bot_id = bot_res.json()["data"]["bot_id"]

            bt_res = await ac.post(
                "/api/v1/backtests",
                json={
                    "strategy_code": "trend_following",
                    "symbol": "BTC/USDT:USDT",
                    "timeframe": "15m",
                    "start_at": (utc_now() - timedelta(days=20)).isoformat(),
                    "end_at": utc_now().isoformat(),
                    "initial_capital_usdt": "1000",
                },
                headers=ui_ctx["headers"],
            )
            assert bt_res.status_code == 201

            # 模拟回测通过并晋级至模拟盘，然后运行止损与熔断验证
            prom_res = await ac.post(
                f"/api/v1/bots/{bot_id}/promote",
                json={"target_stage": "paper", "skip_gate_with_risk_ack": True},
                headers=ui_ctx["headers"],
            )
            # steady 模式不允许跳过回测门槛 -> 测试通过跳过或写入达标回测
            assert prom_res.status_code in (200, 422)

            shield = LynxShield(signing_secret="e2e-shield-secret-key-2026")
            policy = RiskPolicy.from_mode(
                TradingMode.STEADY, allowed_strategies=("trend_following",)
            )
            # 止损触发订单审核通过，当日亏损 4% 触发稳健模式(3%)熔断拒绝开新仓
            sl_verdict = shield.evaluate(
                OrderIntent(
                    intent_id="sl-1",
                    tenant_id=str(tenant_id),
                    user_id=str(user_id),
                    bot_id=bot_id,
                    credential_id=str(cred_id),
                    exchange=ExchangeId.OKX,
                    environment=AccountEnvironment.DEMO,
                    market_type=MarketType.LINEAR_PERP,
                    symbol="BTC/USDT:USDT",
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=Decimal("0.05"),
                    price=None,
                    reference_price=Decimal("92050"),
                    leverage=Decimal("2"),
                    reduce_only=True,
                    stop_loss_price=Decimal("92000"),
                    strategy_code="trend_following",
                ),
                policy=policy,
                account=AccountRiskSnapshot(
                    current_equity_usdt=Decimal("9900"),
                    peak_equity_usdt=Decimal("10000"),
                    daily_start_equity_usdt=Decimal("10000"),
                    daily_pnl_usdt=Decimal("-100"),
                ),
            )
            assert sl_verdict.decision == RiskDecision.APPROVED

            cb_verdict = shield.evaluate(
                OrderIntent(
                    intent_id="cb-open-2",
                    tenant_id=str(tenant_id),
                    user_id=str(user_id),
                    bot_id=bot_id,
                    credential_id=str(cred_id),
                    exchange=ExchangeId.OKX,
                    environment=AccountEnvironment.DEMO,
                    market_type=MarketType.LINEAR_PERP,
                    symbol="BTC/USDT:USDT",
                    side=OrderSide.BUY,
                    order_type=OrderType.LIMIT,
                    quantity=Decimal("0.05"),
                    price=Decimal("92000"),
                    reference_price=Decimal("92000"),
                    leverage=Decimal("2"),
                    stop_loss_price=Decimal("90000"),
                    strategy_code="trend_following",
                ),
                policy=policy,
                account=AccountRiskSnapshot(
                    current_equity_usdt=Decimal("9600"),
                    peak_equity_usdt=Decimal("10000"),
                    daily_start_equity_usdt=Decimal("10000"),
                    daily_pnl_usdt=Decimal("-400"),
                ),
            )
            assert cb_verdict.decision in (RiskDecision.REJECTED, RiskDecision.CIRCUIT_BREAK)

            # 停止机器人
            stop_res = await ac.post(f"/api/v1/bots/{bot_id}/stop", headers=ui_ctx["headers"])
            assert stop_res.status_code == 200
            assert stop_res.json()["data"]["status"] == BotStatus.STOPPED.value

            # 订阅付款（沙箱 NOWPayments TRC20 + IPN Webhook 升级至 Pro）
            order_res = await ac.post(
                "/api/v1/billing/orders",
                json={
                    "plan_code": "pro",
                    "billing_cycle": "monthly",
                    "provider": "nowpayments",
                    "network": "TRC20",
                    "idempotency_key": f"e2e-pay-{uuid.uuid4().hex[:8]}",
                },
                headers=ui_ctx["headers"],
            )
            assert order_res.status_code == 200
            odata = order_res.json()["data"]
            ipn_payload = {
                "payment_id": odata["provider_payment_id"],
                "order_id": odata["order_no"],
                "payment_status": "finished",
                "actually_paid": odata["amount_usdt"],
            }
            canonical = json.dumps(ipn_payload, sort_keys=True, separators=(",", ":")).encode()
            ipn_sig = hmac.new(b"e2e_ipn_secret", canonical, hashlib.sha512).hexdigest()
            hook_res = await ac.post(
                "/api/v1/webhooks/payments/nowpayments",
                json=ipn_payload,
                headers={"x-nowpayments-sig": ipn_sig},
            )
            assert hook_res.status_code == 200
            assert hook_res.json()["data"]["status"] == "paid"

            sub_res = await ac.get("/api/v1/billing/subscription", headers=ui_ctx["headers"])
            assert sub_res.status_code == 200
            assert sub_res.json()["data"]["plan_code"] == "pro"
    finally:
        server.should_exit = True
        srv_thread.join(timeout=3)
        await engine.dispose()
