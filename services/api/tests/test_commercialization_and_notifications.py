"""商业化与多渠道通知/Telegram Bot 综合测试。"""

import hashlib
import hmac
import json
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from alphalynx_api.auth import (
    TenantUserContext,
    get_current_user,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.billing.broker import record_broker_rebate_fill, summarize_broker_rebates
from alphalynx_api.billing.entitlements import (
    check_ai_call_entitlement,
    check_backtest_entitlement,
    check_bot_creation_entitlement,
    ensure_default_plans_seeded,
)
from alphalynx_api.billing.payments import (
    NowPaymentsProvider,
    StripeProvider,
    create_payment_order,
    process_payment_webhook,
    process_subscription_lifecycle,
)
from alphalynx_api.billing.profit_share import settle_profit_share_hwm
from alphalynx_api.billing.referrals import (
    distribute_order_commissions,
    request_commission_withdrawal,
    review_commission_withdrawal,
    unlock_matured_commissions,
)
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_api.notifications.channels import (
    CustomWebhookSender,
    DingTalkWebhookSender,
    FeishuWebhookSender,
    ResendEmailSender,
    TelegramChannelSender,
    WeComWebhookSender,
)
from alphalynx_api.notifications.dispatcher import NotificationDispatcher
from alphalynx_api.notifications.telegram_bot import (
    ensure_telegram_bind_code,
    handle_telegram_command,
)
from alphalynx_engine.exchanges.binance import BinanceAdapter
from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter
from alphalynx_engine.exchanges.types import MarketInfo, OrderRequest, OrderTriggerType
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    AiCallRecord,
    AuditLog,
    Bot,
    ExchangeCredential,
    NotificationPreference,
    ReferralCommission,
    Subscription,
    TelegramBinding,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    CommissionStatus,
    ExchangeId,
    MarketType,
    NotificationChannel,
    NotificationEventType,
    OrderSide,
    PaymentOrderStatus,
    SubscriptionStatus,
    WithdrawalStatus,
)
from alphalynx_shared.exceptions import AuthenticationError, QuotaExceededError
from alphalynx_shared.types import ZERO, utc_now
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def _make_db(tmp_path: Path, name: str = "comm_test.db"):
    db_url = f"sqlite+aiosqlite:///{tmp_path / name}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return db_url, engine, create_session_factory(engine)


async def _seed_user_and_cred(
    sf,
    *,
    plan_tier: str = "free",
    inviter_user_id: uuid.UUID | None = None,
    email: str = "trader@alphalynx.io",
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_id = uuid.uuid4()
    profile_id = uuid.uuid4()
    async with sf() as session, session.begin():
        session.add(
            Tenant(
                id=tenant_id,
                name=f"Tenant-{tenant_id.hex[:6]}",
                slug=f"slug-{tenant_id.hex[:8]}",
                plan_tier=plan_tier,
            )
        )
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email=email,
                display_name="Trader",
                password_hash="argon2-hash",  # noqa: S106
                inviter_user_id=inviter_user_id,
            )
        )
        session.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx-****1234",
                key_fingerprint=f"fp-{cred_id.hex[:12]}",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=False,
            )
        )
        session.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name="Steady Default",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["spot_grid", "trend_following"],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )
    return tenant_id, user_id, cred_id, profile_id


async def test_plans_seeding_and_entitlement_guards(tmp_path: Path) -> None:
    """验证默认套餐初始化、创建机器人配额/实盘/期权/套利限制、回测天数与 AI 日配额拦截。"""
    _, engine, sf = await _make_db(tmp_path, "entitlements.db")
    try:
        tenant_id, user_id, cred_id, profile_id = await _seed_user_and_cred(sf, plan_tier="free")

        async with sf() as session, session.begin():
            plans = await ensure_default_plans_seeded(session)
            assert [p.code for p in plans] == ["free", "pro", "elite", "team"]

            # Free 不允许实盘
            with pytest.raises(QuotaExceededError):
                await check_bot_creation_entitlement(
                    session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    environment="live",
                    market_type="spot",
                    strategy_code="spot_grid",
                )

            # Free 不允许期权
            with pytest.raises(QuotaExceededError):
                await check_bot_creation_entitlement(
                    session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    environment="demo",
                    market_type="option",
                    strategy_code="covered_call",
                )

            # Free 不允许套利
            with pytest.raises(QuotaExceededError):
                await check_bot_creation_entitlement(
                    session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    environment="demo",
                    market_type="perpetual_usdt",
                    strategy_code="funding_arbitrage",
                )

            # Free 最大回测 30 天
            with pytest.raises(QuotaExceededError):
                await check_backtest_entitlement(
                    session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    lookback_days=45,
                )

            # 插入 2 个非停止机器人后，第 3 个应被拒绝
            for idx in range(2):
                session.add(
                    Bot(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        credential_id=cred_id,
                        profile_id=profile_id,
                        name=f"Bot-{idx}",
                        strategy_code="spot_grid",
                        trading_mode="steady",
                        exchange="okx",
                        market_type="spot",
                        environment="demo",
                        symbol="BTC/USDT",
                        status=BotStatus.RUNNING.value,
                        allocated_equity_usdt=Decimal("500"),
                    )
                )
            await session.flush()
            with pytest.raises(QuotaExceededError):
                await check_bot_creation_entitlement(
                    session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    environment="demo",
                    market_type="spot",
                    strategy_code="spot_grid",
                )

            # 超过每日 AI 配额 (Free = 10)
            for _i in range(10):
                session.add(
                    AiCallRecord(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        provider="deepseek",
                        model="deepseek-chat",
                        purpose="council",
                        agent_role="analyst",
                        prompt_tokens=100,
                        completion_tokens=50,
                        total_tokens=150,
                        cost_usd=Decimal("0.0001"),
                        latency_ms=120,
                        status="success",
                        called_at=utc_now(),
                    )
                )
            await session.flush()
            with pytest.raises(QuotaExceededError):
                await check_ai_call_entitlement(session, tenant_id=tenant_id, user_id=user_id)
    finally:
        await engine.dispose()


async def test_nowpayments_and_stripe_webhooks_idempotency_and_referrals(
    tmp_path: Path,
) -> None:
    """验证 NOWPayments(TRC20/ERC20/BEP20) 与 Stripe 验签、幂等重放与三级返佣冻结/解冻/提现审核。"""
    _, engine, sf = await _make_db(tmp_path, "payments_ref.db")
    try:
        # 构造 3 级邀请链: l3 -> l2 -> l1 -> payer
        _, l3_uid, _, _ = await _seed_user_and_cred(sf, email="l3@alphalynx.io")
        _, l2_uid, _, _ = await _seed_user_and_cred(
            sf, inviter_user_id=l3_uid, email="l2@alphalynx.io"
        )
        _, l1_uid, _, _ = await _seed_user_and_cred(
            sf, inviter_user_id=l2_uid, email="l1@alphalynx.io"
        )
        payer_tid, payer_uid, _, _ = await _seed_user_and_cred(
            sf, plan_tier="free", inviter_user_id=l1_uid, email="payer@alphalynx.io"
        )

        np_provider = NowPaymentsProvider(api_key="np_key", ipn_secret="ipn_secret_123")
        stripe_provider = StripeProvider(api_key="sk_test_1", webhook_secret="whsec_abc")

        async with sf() as session, session.begin():
            await ensure_default_plans_seeded(session)

            # 1. 创建幂等订单（TRC20）
            o1 = await create_payment_order(
                session,
                tenant_id=payer_tid,
                user_id=payer_uid,
                plan_code="elite",
                billing_cycle="monthly",
                network="TRC20",
                provider=np_provider,
                idempotency_key="idem-key-0001",
            )
            o2 = await create_payment_order(
                session,
                tenant_id=payer_tid,
                user_id=payer_uid,
                plan_code="elite",
                billing_cycle="monthly",
                network="TRC20",
                provider=np_provider,
                idempotency_key="idem-key-0001",
            )
            assert o1.id == o2.id
            assert o1.amount_usdt == Decimal("149")
            assert o1.pay_address is not None and o1.pay_address.startswith("T")

            # 校验 ERC20 与 BEP20 账单地址格式
            erc_inv = await np_provider.create_invoice(
                order_no="ORD-ERC",
                amount_usdt=Decimal("49"),
                network="ERC20",
                description="Pro",
                expires_at=utc_now() + timedelta(minutes=30),
            )
            bep_inv = await np_provider.create_invoice(
                order_no="ORD-BEP",
                amount_usdt=Decimal("49"),
                network="BEP20",
                description="Pro",
                expires_at=utc_now() + timedelta(minutes=30),
            )
            assert erc_inv.pay_currency == "usdterc20"
            assert bep_inv.pay_currency == "usdtbsc"

            # 2. 错误签名被拒绝
            ipn_body = {
                "payment_id": o1.provider_payment_id,
                "order_id": o1.order_no,
                "payment_status": "finished",
                "actually_paid": "149",
            }
            raw_ipn = json.dumps(ipn_body).encode("utf-8")
            with pytest.raises(AuthenticationError):
                await process_payment_webhook(
                    session,
                    provider=np_provider,
                    raw_body=raw_ipn,
                    signature_header="bad_sig",
                    on_paid_referral_hook=distribute_order_commissions,
                )

            # 3. 正确 HMAC-SHA512 签名推进订单为 PAID，开通 Elite 并生成三级佣金
            canonical = json.dumps(ipn_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
            valid_sig = hmac.new(b"ipn_secret_123", canonical, hashlib.sha512).hexdigest()
            res1 = await process_payment_webhook(
                session,
                provider=np_provider,
                raw_body=raw_ipn,
                signature_header=valid_sig,
                on_paid_referral_hook=distribute_order_commissions,
            )
            assert res1["status"] == PaymentOrderStatus.PAID.value
            assert res1["idempotent_replay"] is False

            # 4. 幂等重放不重复开通和发佣
            res2 = await process_payment_webhook(
                session,
                provider=np_provider,
                raw_body=raw_ipn,
                signature_header=valid_sig,
                on_paid_referral_hook=distribute_order_commissions,
            )
            assert res2["idempotent_replay"] is True

            tenant = await session.scalar(select(Tenant).where(Tenant.id == payer_tid))
            assert tenant is not None and tenant.plan_tier == "elite"

            comms = (
                await session.scalars(
                    select(ReferralCommission)
                    .where(ReferralCommission.order_id == o1.id)
                    .order_by(ReferralCommission.level.asc())
                )
            ).all()
            assert len(comms) == 3
            assert [(c.level, c.beneficiary_user_id, c.amount_usdt) for c in comms] == [
                (1, l1_uid, Decimal("29.8000")),  # 149 * 20%
                (2, l2_uid, Decimal("11.9200")),  # 149 * 8%
                (3, l3_uid, Decimal("4.4700")),  # 149 * 3%
            ]
            assert all(c.status == CommissionStatus.FROZEN.value for c in comms)

            # 5. 模拟冻结期结束 -> 解锁 -> 一级邀请人提现 25 USDT -> 后台审核通过
            comms[0].unlock_at = utc_now() - timedelta(minutes=1)
            await session.flush()
            unlocked = await unlock_matured_commissions(session)
            assert unlocked == 1
            wd = await request_commission_withdrawal(
                session,
                tenant_id=tenant.id,
                user_id=l1_uid,
                amount_usdt=Decimal("25"),
                network="TRC20",
                wallet_address="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
            )
            reviewed = await review_commission_withdrawal(
                session,
                withdrawal_id=wd.id,
                reviewer_id=l3_uid,
                approved=True,
                tx_hash="0xtxhash_paid_001",
            )
            assert reviewed.status == WithdrawalStatus.PAID.value
            assert reviewed.tx_hash == "0xtxhash_paid_001"

            # 6. 验证 Stripe 签名解析与验签
            stripe_order = await create_payment_order(
                session,
                tenant_id=payer_tid,
                user_id=payer_uid,
                plan_code="pro",
                billing_cycle="annual",
                network="CARD",
                provider=stripe_provider,
                idempotency_key="idem-stripe-0001",
            )
            stripe_evt = {
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": stripe_order.provider_payment_id,
                        "client_reference_id": stripe_order.order_no,
                        "amount_total": 46800,
                    }
                },
            }
            raw_stripe = json.dumps(stripe_evt).encode("utf-8")
            ts = "1734100000"
            v1 = hmac.new(
                b"whsec_abc",
                f"{ts}.".encode() + raw_stripe,
                hashlib.sha256,
            ).hexdigest()
            stripe_res = await process_payment_webhook(
                session,
                provider=stripe_provider,
                raw_body=raw_stripe,
                signature_header=f"t={ts},v1={v1}",
            )
            assert stripe_res["status"] == PaymentOrderStatus.PAID.value
    finally:
        await engine.dispose()


async def test_subscription_lifecycle_grace_and_live_bot_pause(tmp_path: Path) -> None:
    """验证过期订单关闭、到期前 3 天提醒、进入宽限期提醒以及宽限期后降级并仅暂停实盘机器人。"""
    _, engine, sf = await _make_db(tmp_path, "lifecycle.db")
    try:
        tid, uid, cred_id, profile_id = await _seed_user_and_cred(sf, plan_tier="pro")
        now = utc_now()
        notifs: list[tuple[str, str]] = []

        async def _capture_notify(
            _session: AsyncSession, *, event_type: str, title: str, **_kwargs: Any
        ) -> None:
            notifs.append((event_type, title))

        async with sf() as session, session.begin():
            await ensure_default_plans_seeded(session)
            # 1 个已过期的 pending 订单
            np_provider = NowPaymentsProvider(api_key="k", ipn_secret="s")
            expired_po = await create_payment_order(
                session,
                tenant_id=tid,
                user_id=uid,
                plan_code="pro",
                billing_cycle="monthly",
                network="TRC20",
                provider=np_provider,
                idempotency_key="idem-expired-1",
                timeout_minutes=5,
            )
            expired_po.expires_at = now - timedelta(minutes=1)

            # 1 个将在 2 天后到期的订阅
            sub = Subscription(
                tenant_id=tid,
                user_id=uid,
                plan_code="pro",
                status=SubscriptionStatus.ACTIVE.value,
                billing_cycle="monthly",
                starts_at=now - timedelta(days=28),
                expires_at=now + timedelta(days=2),
            )
            session.add(sub)

            # 1 个实盘 running 机器人 + 1 个模拟盘 running 机器人
            live_bot = Bot(
                tenant_id=tid,
                user_id=uid,
                credential_id=cred_id,
                profile_id=profile_id,
                name="Live-Pro-Bot",
                strategy_code="trend_following",
                trading_mode="steady",
                exchange="okx",
                market_type="perpetual_usdt",
                environment=AccountEnvironment.LIVE.value,
                symbol="BTC/USDT:USDT",
                status=BotStatus.RUNNING.value,
                allocated_equity_usdt=Decimal("1000"),
            )
            demo_bot = Bot(
                tenant_id=tid,
                user_id=uid,
                credential_id=cred_id,
                profile_id=profile_id,
                name="Demo-Bot",
                strategy_code="trend_following",
                trading_mode="steady",
                exchange="okx",
                market_type="perpetual_usdt",
                environment=AccountEnvironment.DEMO.value,
                symbol="ETH/USDT:USDT",
                status=BotStatus.RUNNING.value,
                allocated_equity_usdt=Decimal("1000"),
            )
            session.add_all([live_bot, demo_bot])
            await session.flush()

            # Step A: T-2 天运行生命周期 -> 过期订单关闭 + 发送 1 次到期提醒，但实盘仍在运行
            r1 = await process_subscription_lifecycle(
                session, now=now, grace_days=3, notify_callback=_capture_notify
            )
            assert r1["expired_orders"] == 1
            assert r1["reminded"] == 1
            assert r1["downgraded"] == 0
            assert live_bot.status == BotStatus.RUNNING.value

            # Step B: 推进至到期后 1 天 -> 进入宽限期，发宽限期告警，实盘仍不停
            r2 = await process_subscription_lifecycle(
                session,
                now=now + timedelta(days=3),
                grace_days=3,
                notify_callback=_capture_notify,
            )
            assert r2["entered_grace"] == 1
            assert sub.status == SubscriptionStatus.GRACE_PERIOD.value
            assert live_bot.status == BotStatus.RUNNING.value

            # Step C: 推进至宽限期结束 -> 降级为 Free 且仅暂停实盘机器人
            r3 = await process_subscription_lifecycle(
                session,
                now=now + timedelta(days=7),
                grace_days=3,
                notify_callback=_capture_notify,
            )
            assert r3["downgraded"] == 1
            assert r3["paused_live_bots"] == 1
            assert sub.status == SubscriptionStatus.EXPIRED.value
            tenant = await session.scalar(select(Tenant).where(Tenant.id == tid))
            assert tenant is not None and tenant.plan_tier == "free"
            assert live_bot.status == BotStatus.PAUSED.value
            assert demo_bot.status == BotStatus.RUNNING.value
            assert len(notifs) == 2
    finally:
        await engine.dispose()


async def test_profit_sharing_high_water_mark_and_broker_rebates(tmp_path: Path) -> None:
    """验证高水位盈利分成（默认关闭，开启后仅新高原值部分计提）与 OKX/Binance broker tag 与对账。"""
    _, engine, sf = await _make_db(tmp_path, "hwm_broker.db")
    try:
        tid, uid, _, _ = await _seed_user_and_cred(sf, plan_tier="pro")
        async with sf() as session, session.begin():
            # 默认关闭 -> 返回 None
            res_disabled = await settle_profit_share_hwm(
                session, tenant_id=tid, user_id=uid, current_equity_usdt=Decimal("12000")
            )
            assert res_disabled is None

            # 开启后：初始 HWM=0 -> 权益 10000 计提 20% = 2000，HWM 刷新为 10000
            from alphalynx_api.billing.profit_share import get_or_create_profit_share_account

            acc = await get_or_create_profit_share_account(session, tenant_id=tid, user_id=uid)
            acc.enabled = True
            acc.share_pct = Decimal("20")
            await session.flush()

            s1 = await settle_profit_share_hwm(
                session, tenant_id=tid, user_id=uid, current_equity_usdt=Decimal("10000")
            )
            assert s1 is not None and s1.fee_due_usdt == Decimal("2000.0000")
            assert acc.high_water_mark_usdt == Decimal("10000")

            # 回撤至 9000 -> 不收费，HWM 不变
            s2 = await settle_profit_share_hwm(
                session, tenant_id=tid, user_id=uid, current_equity_usdt=Decimal("9000")
            )
            assert s2 is not None and s2.status == "no_new_high"
            assert s2.fee_due_usdt == ZERO
            assert acc.high_water_mark_usdt == Decimal("10000")

            # 创新高至 11500 -> 仅对超出 HWM 的 1500 收取 20% = 300
            s3 = await settle_profit_share_hwm(
                session, tenant_id=tid, user_id=uid, current_equity_usdt=Decimal("11500")
            )
            assert s3 is not None and s3.profit_above_hwm_usdt == Decimal("1500")
            assert s3.fee_due_usdt == Decimal("300.0000")
            assert acc.high_water_mark_usdt == Decimal("11500")

            # 经纪商返佣记账汇总
            await record_broker_rebate_fill(
                session,
                tenant_id=tid,
                user_id=uid,
                exchange="okx",
                broker_tag="ALPHALYNXOKX",
                bot_id=None,
                order_id="okx-ord-1",
                client_order_id="alx-1",
                symbol="BTC/USDT",
                notional_usdt=Decimal("5000"),
                fee_usdt=Decimal("5"),
            )
            await record_broker_rebate_fill(
                session,
                tenant_id=tid,
                user_id=uid,
                exchange="binance",
                broker_tag="ALXBN999",
                bot_id=None,
                order_id="bn-ord-1",
                client_order_id="x-ALXBN999-cli1",
                symbol="ETH/USDT",
                notional_usdt=Decimal("2000"),
                fee_usdt=Decimal("2"),
            )
            summary = await summarize_broker_rebates(session)
            assert len(summary) == 2
            bn_row = next(r for r in summary if r["exchange"] == "binance")
            okx_row = next(r for r in summary if r["exchange"] == "okx")
            assert bn_row["estimated_rebate_usdt"] == "0.400000"
            assert okx_row["estimated_rebate_usdt"] == "1.000000"

        # 验证适配器下单自动注入 OKX tag 与 Binance x-{broker_id}- clientOrderId 前缀
        captured_okx: dict[str, Any] = {}
        captured_bn: dict[str, Any] = {}

        class _FakeClient:
            def __init__(self, sink: dict[str, Any]) -> None:
                self._sink = sink

            async def create_order(
                self,
                symbol: str,
                order_type: str,
                side: str,
                amount: str,
                price: str | None = None,
                params: dict[str, Any] | None = None,
            ) -> dict[str, Any]:
                self._sink.update(
                    {
                        "symbol": symbol,
                        "type": order_type,
                        "side": side,
                        "amount": amount,
                        "price": price,
                        "params": params or {},
                    }
                )
                return {
                    "id": "mock-ord-1",
                    "clientOrderId": (params or {}).get("clientOrderId"),
                    "symbol": symbol,
                    "side": side,
                    "type": order_type,
                    "status": "open",
                    "amount": amount,
                    "filled": 0,
                    "remaining": amount,
                    "price": price or 50000,
                    "timestamp": 1734100000000,
                }

        okx_adapter = CcxtAdapter(
            exchange=ExchangeId.OKX,
            env=AccountEnvironment.DEMO,
            broker_tag="ALPHALYNXOKX",
            client=_FakeClient(captured_okx),
        )
        okx_adapter._markets_cache["BTC/USDT"] = MarketInfo(
            symbol="BTC/USDT",
            exchange_symbol="BTC-USDT",
            base="BTC",
            quote="USDT",
            settle=None,
            market_type=MarketType.SPOT,
            price_precision=Decimal("0.1"),
            amount_precision=Decimal("0.001"),
            tick_size=Decimal("0.1"),
            step_size=Decimal("0.001"),
            min_amount=Decimal("0.001"),
            max_amount=Decimal("1000"),
            min_notional=Decimal("5"),
            contract_size=Decimal("1"),
        )
        await okx_adapter.create_order(
            OrderRequest(
                symbol="BTC/USDT",
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=Decimal("0.01"),
                price=Decimal("50000"),
                client_order_id="cli-123",
            )
        )
        assert captured_okx["params"]["tag"] == "ALPHALYNXOKX"

        bn_adapter = BinanceAdapter(
            env=AccountEnvironment.TESTNET,
            account_scope="spot",
            broker_tag="ALXBN999",
            client=_FakeClient(captured_bn),
        )
        bn_adapter._markets_cache["BTC/USDT"] = okx_adapter._markets_cache["BTC/USDT"]
        await bn_adapter.create_order(
            OrderRequest(
                symbol="BTC/USDT",
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=Decimal("0.01"),
                price=Decimal("50000"),
                client_order_id="cli-999",
            )
        )
        bn_cli_id = str(
            captured_bn["params"].get("clientOrderId")
            or captured_bn["params"].get("newClientOrderId")
        )
        assert bn_cli_id.startswith("x-ALXBN999-")
    finally:
        await engine.dispose()


async def test_notification_dispatcher_all_channels_and_telegram_bot(tmp_path: Path) -> None:
    """验证 6 个外发通知渠道、冷却窗口同类合并及 Telegram Bot 交互与二次确认。"""
    _, engine, sf = await _make_db(tmp_path, "notify_tg.db")
    calls: list[tuple[str, dict[str, str], bytes]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), dict(request.headers), request.content))
        return httpx.Response(200, json={"ok": True})

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        tid, uid, cred_id, profile_id = await _seed_user_and_cred(sf, plan_tier="pro")
        dispatcher = NotificationDispatcher(
            senders={
                "email": ResendEmailSender(api_key="re_123", http_client=mock_http),
                "telegram": TelegramChannelSender(bot_token="tg_123", http_client=mock_http),
                "wecom": WeComWebhookSender(http_client=mock_http),
                "feishu": FeishuWebhookSender(http_client=mock_http),
                "dingtalk": DingTalkWebhookSender(http_client=mock_http),
                "custom_webhook": CustomWebhookSender(http_client=mock_http),
            }
        )

        async with sf() as session, session.begin():
            # 配置 6 个外发渠道 + 站内信
            configs = [
                (NotificationChannel.IN_APP, {}, 60),
                (NotificationChannel.EMAIL, {"email": "user@alphalynx.io"}, 60),
                (NotificationChannel.TELEGRAM, {"chat_id": "998877"}, 60),
                (
                    NotificationChannel.WECOM,
                    {"webhook_url": "https://qyapi.weixin.qq.com/hook"},
                    60,
                ),
                (
                    NotificationChannel.FEISHU,
                    {"webhook_url": "https://open.feishu.cn/hook", "secret": "fs_sec"},
                    60,
                ),
                (
                    NotificationChannel.DINGTALK,
                    {"webhook_url": "https://oapi.dingtalk.com/robot/send", "secret": "dt_sec"},
                    60,
                ),
                (
                    NotificationChannel.CUSTOM_WEBHOOK,
                    {"webhook_url": "https://hooks.user.dev/lynx", "secret": "cw_sec"},
                    60,
                ),
            ]
            for ch, cfg, cd in configs:
                session.add(
                    NotificationPreference(
                        tenant_id=tid,
                        user_id=uid,
                        event_type=NotificationEventType.RISK_CIRCUIT_BREAK.value,
                        channel=ch.value,
                        enabled=True,
                        target_config_json=cfg,
                        cooldown_seconds=cd,
                    )
                )
            await session.flush()

            # 首次派发 -> 7 个渠道各 1 条记录，共 6 次 HTTP 调用
            first = await dispatcher.dispatch(
                session,
                tenant_id=tid,
                user_id=uid,
                event_type=NotificationEventType.RISK_CIRCUIT_BREAK.value,
                title="触发单日熔断",
                body="当日亏损超 3%",
                dedup_key="cb:daily",
            )
            assert len(first) == 7
            assert len(calls) == 6
            custom_call = next(c for c in calls if "hooks.user.dev" in c[0])
            assert "x-alphalynx-signature" in custom_call[1]

            # 冷却窗口内再次触发 -> 合并记录而不刷 HTTP 接口
            second = await dispatcher.dispatch(
                session,
                tenant_id=tid,
                user_id=uid,
                event_type=NotificationEventType.RISK_CIRCUIT_BREAK.value,
                title="触发单日熔断",
                body="当日亏损超 3%",
                dedup_key="cb:daily",
            )
            assert len(second) == 7
            assert all(r.merged_count == 2 for r in second)
            assert len(calls) == 6  # 未重复调用外部渠道

            # Telegram Bot 绑定与指令流程
            bot = Bot(
                tenant_id=tid,
                user_id=uid,
                credential_id=cred_id,
                profile_id=profile_id,
                name="Trend-BTC",
                strategy_code="trend_following",
                trading_mode="steady",
                exchange="okx",
                market_type="perpetual_usdt",
                environment="demo",
                symbol="BTC/USDT:USDT",
                status=BotStatus.RUNNING.value,
                allocated_equity_usdt=Decimal("500"),
            )
            session.add(bot)
            await session.flush()

            binding = await ensure_telegram_bind_code(session, tenant_id=tid, user_id=uid)
            bind_res = await handle_telegram_command(
                session, chat_id="998877", username="lynx_user", text=f"/start {binding.bind_code}"
            )
            assert "绑定成功" in bind_res["reply"]

            status_res = await handle_telegram_command(
                session, chat_id="998877", username="lynx_user", text="/status"
            )
            assert status_res["bots_count"] == 1
            assert "Trend-BTC" in status_res["reply"]

            # /pause 先返回确认口令，不会立刻改变状态
            pause_req = await handle_telegram_command(
                session, chat_id="998877", username="lynx_user", text="/pause Trend-BTC"
            )
            assert pause_req["requires_confirmation"] is True
            assert bot.status == BotStatus.RUNNING.value

            # 错误口令被拒绝
            bad_confirm = await handle_telegram_command(
                session, chat_id="998877", username="lynx_user", text="/confirm WRONG"
            )
            assert "不匹配" in bad_confirm["reply"]
            assert bot.status == BotStatus.RUNNING.value

            # 正确口令执行暂停并写审计日志
            ok_confirm = await handle_telegram_command(
                session,
                chat_id="998877",
                username="lynx_user",
                text=f"/confirm {pause_req['confirm_token']}",
            )
            assert ok_confirm["executed"] is True
            assert bot.status == BotStatus.PAUSED.value

            # /stop 口令过期测试
            stop_req = await handle_telegram_command(
                session, chat_id="998877", username="lynx_user", text="/stop Trend-BTC"
            )
            binding_row = await session.scalar(
                select(TelegramBinding).where(TelegramBinding.user_id == uid)
            )
            assert binding_row is not None and binding_row.pending_confirm_cmd is not None
            expired_pending = dict(binding_row.pending_confirm_cmd)
            expired_pending["expires_at"] = (utc_now() - timedelta(minutes=1)).isoformat()
            binding_row.pending_confirm_cmd = expired_pending
            await session.flush()

            exp_confirm = await handle_telegram_command(
                session,
                chat_id="998877",
                username="lynx_user",
                text=f"/confirm {stop_req['confirm_token']}",
            )
            assert "已过期" in exp_confirm["reply"]

            audits = (
                await session.scalars(
                    select(AuditLog).where(AuditLog.action == "telegram.bot.pause")
                )
            ).all()
            assert len(audits) == 1
    finally:
        await mock_http.aclose()
        await engine.dispose()


async def test_billing_and_notifications_http_routes_end_to_end(tmp_path: Path) -> None:
    """验证商业化与通知 HTTP 路由（套餐目录、AI 配额、Webhook、提现与 Telegram）。"""
    db_url, engine, sf = await _make_db(tmp_path, "http_routes.db")
    tenant_id, user_id, _, _ = await _seed_user_and_cred(sf, plan_tier="free")
    try:
        app = create_app(settings=ApiSettings(env="development", database_url=db_url))
        app.state.public_session_factory = sf
        app.state.telegram_webhook_secret = "test_tg_secret"
        app.state.payment_providers = {
            "nowpayments": NowPaymentsProvider(api_key="k", ipn_secret="route_ipn_secret")
        }

        async def _override_user() -> TenantUserContext:
            return TenantUserContext(
                tenant_id=tenant_id,
                user_id=user_id,
                roles=("super_admin", "user"),
                permissions=("*",),
                jti="jti-comm-http",
            )

        async def _override_session() -> AsyncIterator[AsyncSession]:
            async with sf() as session, session.begin():
                yield session

        app.dependency_overrides[get_current_user] = _override_user
        app.dependency_overrides[get_rls_session] = _override_session
        app.dependency_overrides[get_public_db_session] = _override_session

        with TestClient(app) as client:
            plans_res = client.get("/api/v1/plans")
            assert plans_res.status_code == 200
            assert len(plans_res.json()["data"]) == 4

            # 管理员修改 free 套餐 daily_ai_quota = 1，测试 AI 聊天第 2 次拦截
            upd_plan = client.put(
                "/api/admin/v1/plans/free",
                json={
                    "name": "Free 体验版",
                    "monthly_price_usdt": "0",
                    "annual_price_usdt": "0",
                    "max_active_bots": 2,
                    "daily_ai_quota": 1,
                    "allowed_strategy_categories": ["grid", "dca"],
                    "max_backtest_days": 30,
                    "backtest_concurrency": 1,
                    "allow_live_trading": False,
                    "allow_options": False,
                    "allow_arbitrage": False,
                    "is_active": True,
                },
            )
            assert upd_plan.status_code == 200

            ai1 = client.post("/api/v1/ai/assistant/chat", json={"question": "查询我的收益"})
            assert ai1.status_code == 200
            ai2 = client.post("/api/v1/ai/assistant/chat", json={"question": "再问一次"})
            assert ai2.status_code == 403

            # 下单 -> NOWPayments Webhook 支付开通 Pro
            order_res = client.post(
                "/api/v1/billing/orders",
                json={
                    "plan_code": "pro",
                    "billing_cycle": "monthly",
                    "provider": "nowpayments",
                    "network": "TRC20",
                    "idempotency_key": "http-order-idem-01",
                },
            )
            assert order_res.status_code == 200
            order_data = order_res.json()["data"]
            hook_payload = {
                "payment_id": order_data["provider_payment_id"],
                "order_id": order_data["order_no"],
                "payment_status": "confirmed",
                "actually_paid": order_data["amount_usdt"],
            }
            canonical = json.dumps(hook_payload, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
            sig = hmac.new(b"route_ipn_secret", canonical, hashlib.sha512).hexdigest()
            wh_res = client.post(
                "/api/v1/webhooks/payments/nowpayments",
                json=hook_payload,
                headers={"x-nowpayments-sig": sig},
            )
            assert wh_res.status_code == 200
            assert wh_res.json()["data"]["status"] == "paid"

            sub_res = client.get("/api/v1/billing/subscription")
            assert sub_res.status_code == 200
            assert sub_res.json()["data"]["plan_code"] == "pro"

            # Telegram 绑定码 + Webhook 交互
            bind_res = client.post("/api/v1/notifications/telegram/bind")
            assert bind_res.status_code == 200
            bind_code = bind_res.json()["data"]["bind_code"]
            tg_hook = client.post(
                "/api/v1/webhooks/telegram",
                headers={"X-Telegram-Bot-Api-Secret-Token": "test_tg_secret"},
                json={
                    "message": {
                        "chat": {"id": 556677, "username": "u"},
                        "text": f"/start {bind_code}",
                    }
                },
            )
            assert tg_hook.status_code == 200
            assert "绑定成功" in tg_hook.json()["data"]["reply"]
    finally:
        await engine.dispose()
