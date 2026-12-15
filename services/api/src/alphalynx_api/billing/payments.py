"""支付网关抽象层（NOWPayments USDT-TRC20/ERC20/BEP20 + Stripe）、幂等与生命周期管理。"""

import hashlib
import hmac
import json
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.db.base import set_rls_context
from alphalynx_shared.db.models import Bot, PaymentOrder, Plan, Subscription, Tenant
from alphalynx_shared.enums import (
    AccountEnvironment,
    BotStatus,
    NotificationEventType,
    PaymentOrderStatus,
    RoleCode,
    SubscriptionStatus,
)
from alphalynx_shared.exceptions import (
    AuthenticationError,
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)
from alphalynx_shared.types import ZERO, utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class ProviderInvoiceResult:
    """第三方支付网关创建账单统一返回。"""

    provider: str
    provider_payment_id: str
    pay_address: str | None
    checkout_url: str | None
    pay_currency: str
    pay_amount_usdt: Decimal
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ParsedWebhookEvent:
    """标准化支付回调事件。"""

    provider: str
    provider_payment_id: str
    order_no: str | None
    payment_status: PaymentOrderStatus
    paid_amount: Decimal
    raw_payload: dict[str, Any]


class PaymentProvider(ABC):
    """抽象支付网关接口，便于接入加密货币通道与法币 Stripe 通道。"""

    provider_name: str

    @abstractmethod
    async def create_invoice(
        self,
        *,
        order_no: str,
        amount_usdt: Decimal,
        network: str,
        description: str,
        expires_at: datetime,
    ) -> ProviderInvoiceResult: ...

    @abstractmethod
    def verify_webhook_signature(self, raw_body: bytes, signature_header: str) -> bool: ...

    @abstractmethod
    def parse_webhook_event(self, payload: dict[str, Any]) -> ParsedWebhookEvent: ...


class NowPaymentsProvider(PaymentProvider):
    """NOWPayments 加密货币支付适配器（USDT-TRC20/ERC20/BEP20 与 HMAC-SHA512 验签）。"""

    provider_name = "nowpayments"
    _NETWORK_CURRENCY_MAP = {
        "TRC20": "usdttrc20",
        "ERC20": "usdterc20",
        "BEP20": "usdtbsc",
    }

    def __init__(
        self,
        *,
        api_key: str,
        ipn_secret: str,
        api_base: str = "https://api.nowpayments.io/v1",
        http_client: httpx.AsyncClient | None = None,
        sandbox_stub: bool = False,
    ) -> None:
        self._api_key = api_key
        self._ipn_secret = ipn_secret
        self._api_base = api_base.rstrip("/")
        self._http_client = http_client
        self._sandbox_stub = sandbox_stub

    async def create_invoice(
        self,
        *,
        order_no: str,
        amount_usdt: Decimal,
        network: str,
        description: str,
        expires_at: datetime,
    ) -> ProviderInvoiceResult:
        net_upper = network.upper()
        if net_upper not in self._NETWORK_CURRENCY_MAP:
            raise ValidationError(f"NOWPayments 不支持的 USDT 网络: {network}")
        pay_currency = self._NETWORK_CURRENCY_MAP[net_upper]
        if (self._sandbox_stub or len(self._api_key) < 16) and self._http_client is None:
            payment_id = f"np_{uuid.uuid4().hex[:16]}"
            addr_prefix = "T" if net_upper == "TRC20" else "0x"
            pay_address = f"{addr_prefix}AlphaLynx{net_upper}{uuid.uuid4().hex[:12]}"
            return ProviderInvoiceResult(
                provider=self.provider_name,
                provider_payment_id=payment_id,
                pay_address=pay_address,
                checkout_url=f"https://nowpayments.io/payment/?iid={payment_id}",
                pay_currency=pay_currency,
                pay_amount_usdt=amount_usdt,
                expires_at=expires_at,
            )
        if not self._api_key:
            raise ValidationError("未配置 NOWPayments API Key，无法创建真实支付账单")

        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.post(
                f"{self._api_base}/payment",
                headers={"x-api-key": self._api_key, "Content-Type": "application/json"},
                json={
                    "price_amount": float(amount_usdt),
                    "price_currency": "usd",
                    "pay_currency": pay_currency,
                    "order_id": order_no,
                    "order_description": description,
                },
            )
            if resp.status_code >= 400:
                raise ExternalServiceError(f"NOWPayments 创建账单失败: HTTP {resp.status_code}")
            data = resp.json()
            payment_id = str(data.get("payment_id") or "")
            raw_addr = data.get("pay_address")
            pay_address_opt: str | None = str(raw_addr) if raw_addr else None
            if not payment_id:
                raise ExternalServiceError("NOWPayments 响应缺少 payment_id")
            return ProviderInvoiceResult(
                provider=self.provider_name,
                provider_payment_id=payment_id,
                pay_address=pay_address_opt,
                checkout_url=str(
                    data.get("invoice_url") or f"https://nowpayments.io/payment/?iid={payment_id}"
                ),
                pay_currency=pay_currency,
                pay_amount_usdt=Decimal(str(data.get("pay_amount") or amount_usdt)),
                expires_at=expires_at,
            )
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"NOWPayments 网络通信失败: {exc}") from exc
        finally:
            if owns:
                await client.aclose()

    def verify_webhook_signature(self, raw_body: bytes, signature_header: str) -> bool:
        """严格按 NOWPayments IPN 规范：按字典键排序后做 HMAC-SHA512 比对。"""
        if not self._ipn_secret or not signature_header:
            return False
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        if not isinstance(parsed, dict):
            return False
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
        expected = hmac.new(
            self._ipn_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha512,
        ).hexdigest()
        return hmac.compare_digest(expected.lower(), signature_header.strip().lower())

    def parse_webhook_event(self, payload: dict[str, Any]) -> ParsedWebhookEvent:
        raw_status = str(payload.get("payment_status") or "").lower()
        status_map = {
            "waiting": PaymentOrderStatus.PENDING,
            "confirming": PaymentOrderStatus.CONFIRMING,
            "confirmed": PaymentOrderStatus.PAID,
            "sending": PaymentOrderStatus.PAID,
            "finished": PaymentOrderStatus.PAID,
            "expired": PaymentOrderStatus.EXPIRED,
            "failed": PaymentOrderStatus.FAILED,
            "refunded": PaymentOrderStatus.REFUNDED,
        }
        mapped = status_map.get(raw_status, PaymentOrderStatus.PENDING)
        paid_val = Decimal(str(payload.get("actually_paid") or payload.get("price_amount") or "0"))
        return ParsedWebhookEvent(
            provider=self.provider_name,
            provider_payment_id=str(payload.get("payment_id") or ""),
            order_no=str(payload.get("order_id")) if payload.get("order_id") else None,
            payment_status=mapped,
            paid_amount=paid_val,
            raw_payload=dict(payload),
        )


class StripeProvider(PaymentProvider):
    """预留 Stripe 法币银行卡支付适配器（支持 Stripe-Signature HMAC-SHA256 验签）。"""

    provider_name = "stripe"

    def __init__(
        self,
        *,
        api_key: str,
        webhook_secret: str,
        api_base: str = "https://api.stripe.com/v1",
        http_client: httpx.AsyncClient | None = None,
        sandbox_stub: bool = False,
    ) -> None:
        self._api_key = api_key
        self._webhook_secret = webhook_secret
        self._api_base = api_base.rstrip("/")
        self._http_client = http_client
        self._sandbox_stub = sandbox_stub

    async def create_invoice(
        self,
        *,
        order_no: str,
        amount_usdt: Decimal,
        network: str,
        description: str,
        expires_at: datetime,
    ) -> ProviderInvoiceResult:
        _ = network
        if (self._sandbox_stub or len(self._api_key) < 16) and self._http_client is None:
            session_id = f"cs_test_{uuid.uuid4().hex[:18]}"
            return ProviderInvoiceResult(
                provider=self.provider_name,
                provider_payment_id=session_id,
                pay_address=None,
                checkout_url=f"https://checkout.stripe.com/c/pay/{session_id}?client_reference_id={order_no}",
                pay_currency="usd",
                pay_amount_usdt=amount_usdt,
                expires_at=expires_at,
            )
        if not self._api_key:
            raise ValidationError("未配置 Stripe API Key，无法创建结算会话")

        cents = int((amount_usdt * Decimal("100")).quantize(Decimal("1")))
        owns = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.post(
                f"{self._api_base}/checkout/sessions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                data={
                    "mode": "payment",
                    "client_reference_id": order_no,
                    "line_items[0][price_data][currency]": "usd",
                    "line_items[0][price_data][unit_amount]": str(cents),
                    "line_items[0][price_data][product_data][name]": description,
                    "line_items[0][quantity]": "1",
                    "success_url": f"https://alphalynx.aigoogle.xyz/billing?order={order_no}&status=success",
                    "cancel_url": f"https://alphalynx.aigoogle.xyz/billing?order={order_no}&status=cancel",
                },
            )
            if resp.status_code >= 400:
                raise ExternalServiceError(f"Stripe Checkout 创建失败: HTTP {resp.status_code}")
            data = resp.json()
            session_id = str(data.get("id") or "")
            if not session_id:
                raise ExternalServiceError("Stripe 响应缺少 session id")
            return ProviderInvoiceResult(
                provider=self.provider_name,
                provider_payment_id=session_id,
                pay_address=None,
                checkout_url=str(
                    data.get("url") or f"https://checkout.stripe.com/c/pay/{session_id}"
                ),
                pay_currency="usd",
                pay_amount_usdt=amount_usdt,
                expires_at=expires_at,
            )
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Stripe 网络通信失败: {exc}") from exc
        finally:
            if owns:
                await client.aclose()

    def verify_webhook_signature(self, raw_body: bytes, signature_header: str) -> bool:
        if not self._webhook_secret or not signature_header:
            return False
        parts: dict[str, str] = {}
        for item in signature_header.split(","):
            if "=" in item:
                k, v = item.split("=", 1)
                parts[k.strip()] = v.strip()
        ts = parts.get("t")
        v1 = parts.get("v1")
        if not ts or not v1:
            return False
        signed_payload = f"{ts}.".encode() + raw_body
        expected = hmac.new(
            self._webhook_secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected.lower(), v1.lower())

    def parse_webhook_event(self, payload: dict[str, Any]) -> ParsedWebhookEvent:
        evt_type = str(payload.get("type") or "")
        obj = dict((payload.get("data") or {}).get("object") or {})
        mapped = (
            PaymentOrderStatus.PAID
            if evt_type == "checkout.session.completed"
            else PaymentOrderStatus.EXPIRED
            if evt_type == "checkout.session.expired"
            else PaymentOrderStatus.PENDING
        )
        cents = Decimal(str(obj.get("amount_total") or "0"))
        return ParsedWebhookEvent(
            provider=self.provider_name,
            provider_payment_id=str(obj.get("id") or ""),
            order_no=str(obj.get("client_reference_id"))
            if obj.get("client_reference_id")
            else None,
            payment_status=mapped,
            paid_amount=cents / Decimal("100"),
            raw_payload=dict(payload),
        )


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        from datetime import UTC

        return dt.replace(tzinfo=UTC)
    return dt


async def create_payment_order(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    plan_code: str,
    billing_cycle: str,
    network: str,
    provider: PaymentProvider,
    idempotency_key: str,
    timeout_minutes: int = 30,
) -> PaymentOrder:
    """创建支付订单（幂等键去重 + 超时截止时间 + 网关账单创建）。"""
    existing = await session.scalar(
        select(PaymentOrder).where(PaymentOrder.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return existing

    plan = await session.scalar(
        select(Plan).where(Plan.code == plan_code, Plan.is_active.is_(True))
    )
    if plan is None:
        raise NotFoundError(f"订阅套餐不存在或已下线: {plan_code}")

    amount = plan.annual_price_usdt if billing_cycle == "annual" else plan.monthly_price_usdt
    if amount <= ZERO:
        raise ValidationError("免费套餐无需发起支付订单")

    now = utc_now()
    expires_at = now + timedelta(minutes=timeout_minutes)
    order_no = f"ALX{now.strftime('%Y%m%d%H%M%S')}{uuid.uuid4().hex[:6].upper()}"
    invoice = await provider.create_invoice(
        order_no=order_no,
        amount_usdt=amount,
        network=network,
        description=f"AlphaLynx {plan.name} ({billing_cycle})",
        expires_at=expires_at,
    )
    order = PaymentOrder(
        tenant_id=tenant_id,
        user_id=user_id,
        order_no=order_no,
        plan_code=plan.code,
        billing_cycle=billing_cycle,
        amount_usdt=amount,
        currency="USDT" if provider.provider_name == "nowpayments" else "USD",
        network=network.upper(),
        provider=provider.provider_name,
        provider_payment_id=invoice.provider_payment_id,
        pay_address=invoice.pay_address,
        checkout_url=invoice.checkout_url,
        status=PaymentOrderStatus.PENDING.value,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
    )
    session.add(order)
    await session.flush()
    return order


async def activate_or_renew_subscription(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    plan_code: str,
    billing_cycle: str,
) -> Subscription:
    """到账确认后自动开通或顺延订阅周期并更新租户套餐等级。"""
    now = utc_now()
    add_days = 365 if billing_cycle == "annual" else 30

    sub = await session.scalar(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id, Subscription.user_id == user_id)
        .order_by(Subscription.created_at.desc())
        .limit(1)
    )
    if sub is not None and sub.plan_code == plan_code and sub.expires_at is not None:
        base_exp = max(_ensure_aware(sub.expires_at), now)
        sub.expires_at = base_exp + timedelta(days=add_days)
        sub.status = SubscriptionStatus.ACTIVE.value
        sub.grace_until = None
        sub.billing_cycle = billing_cycle
    else:
        sub = Subscription(
            tenant_id=tenant_id,
            user_id=user_id,
            plan_code=plan_code,
            status=SubscriptionStatus.ACTIVE.value,
            billing_cycle=billing_cycle,
            starts_at=now,
            expires_at=now + timedelta(days=add_days),
            grace_until=None,
        )
        session.add(sub)

    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    if tenant is not None:
        tenant.plan_tier = plan_code
    await session.flush()
    return sub


async def process_payment_webhook(
    session: AsyncSession,
    *,
    provider: PaymentProvider,
    raw_body: bytes,
    signature_header: str,
    on_paid_referral_hook: Any | None = None,
) -> dict[str, Any]:
    """校验网关签名并幂等推进支付订单状态机，已支付订单重复回调直接忽略。"""
    if not provider.verify_webhook_signature(raw_body, signature_header):
        raise AuthenticationError(f"支付回调签名校验失败: {provider.provider_name}")

    payload = json.loads(raw_body.decode("utf-8"))
    parsed = provider.parse_webhook_event(payload)

    await set_rls_context(
        session,
        tenant_id=uuid.UUID(int=0),
        user_id=uuid.UUID(int=0),
        role=RoleCode.SUPER_ADMIN.value,
    )
    order = await session.scalar(
        select(PaymentOrder).where(
            (PaymentOrder.provider_payment_id == parsed.provider_payment_id)
            | (PaymentOrder.order_no == (parsed.order_no or "__none__"))
        )
    )
    if order is None:
        raise NotFoundError("未找到对应的支付订单")

    # 幂等保护：终态已支付订单不再重复开通/发佣金
    if order.status == PaymentOrderStatus.PAID.value:
        return {"order_no": order.order_no, "status": order.status, "idempotent_replay": True}

    order.raw_webhook_json = parsed.raw_payload

    if parsed.payment_status == PaymentOrderStatus.PAID:
        if parsed.paid_amount < order.amount_usdt:
            order.status = PaymentOrderStatus.FAILED.value
            await session.flush()
            return {"order_no": order.order_no, "status": order.status, "reason": "underpaid"}
        order.status = PaymentOrderStatus.PAID.value
        order.paid_at = utc_now()
        sub = await activate_or_renew_subscription(
            session,
            tenant_id=order.tenant_id,
            user_id=order.user_id,
            plan_code=order.plan_code,
            billing_cycle=order.billing_cycle,
        )
        if on_paid_referral_hook is not None:
            await on_paid_referral_hook(session, order)
        await session.flush()
        return {
            "order_no": order.order_no,
            "status": order.status,
            "subscription_id": str(sub.id),
            "idempotent_replay": False,
        }

    order.status = parsed.payment_status.value
    await session.flush()
    return {"order_no": order.order_no, "status": order.status, "idempotent_replay": False}


async def process_subscription_lifecycle(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    grace_days: int = 3,
    notify_callback: Any | None = None,
) -> dict[str, int]:
    """定时检查超时支付订单、订阅到期提醒、宽限期警告以及超期降级暂停实盘机器人。"""
    curr = _ensure_aware(now or utc_now())
    expired_orders = 0
    reminded = 0
    entered_grace = 0
    downgraded = 0
    paused_live_bots = 0

    # 1. 未支付超时订单自动关闭
    pending_orders = (
        await session.scalars(
            select(PaymentOrder).where(
                PaymentOrder.status.in_(
                    [PaymentOrderStatus.PENDING.value, PaymentOrderStatus.CONFIRMING.value]
                )
            )
        )
    ).all()
    for po in pending_orders:
        if _ensure_aware(po.expires_at) <= curr:
            po.status = PaymentOrderStatus.EXPIRED.value
            expired_orders += 1

    # 2. 订阅到期提醒 / 宽限期 / 降级暂停实盘
    subs = (
        await session.scalars(
            select(Subscription).where(
                Subscription.plan_code != "free",
                Subscription.status.in_(
                    [SubscriptionStatus.ACTIVE.value, SubscriptionStatus.GRACE_PERIOD.value]
                ),
            )
        )
    ).all()

    for sub in subs:
        if sub.expires_at is None:
            continue
        exp = _ensure_aware(sub.expires_at)

        # 到期前 3 天内发送提醒
        if sub.status == SubscriptionStatus.ACTIVE.value and exp > curr:
            if exp - curr <= timedelta(days=3) and sub.last_reminded_at is None:
                sub.last_reminded_at = curr
                reminded += 1
                if notify_callback is not None:
                    await notify_callback(
                        session,
                        tenant_id=sub.tenant_id,
                        user_id=sub.user_id,
                        event_type=NotificationEventType.SUBSCRIPTION_EXPIRING.value,
                        title="订阅即将到期提醒",
                        body=(
                            f"您的 {sub.plan_code.upper()} 套餐将于 {exp.isoformat()} 到期，"
                            "请及时续费以免实盘机器人暂停。"
                        ),
                    )
            continue

        # 刚刚到期 -> 进入宽限期，先发告警不立刻停实盘
        if sub.status == SubscriptionStatus.ACTIVE.value and exp <= curr:
            sub.status = SubscriptionStatus.GRACE_PERIOD.value
            sub.grace_until = curr + timedelta(days=grace_days)
            entered_grace += 1
            if notify_callback is not None:
                await notify_callback(
                    session,
                    tenant_id=sub.tenant_id,
                    user_id=sub.user_id,
                    event_type=NotificationEventType.SUBSCRIPTION_EXPIRING.value,
                    title="订阅已进入宽限期（实盘机器人即将暂停）",
                    body=(
                        f"您的 {sub.plan_code.upper()} 套餐已过期，宽限期至 "
                        f"{sub.grace_until.isoformat()}；逾期将降级并暂停实盘机器人。"
                    ),
                )
            continue

        # 宽限期结束 -> 降级为 Free 并暂停所有 running 的实盘机器人
        if (
            sub.status == SubscriptionStatus.GRACE_PERIOD.value
            and sub.grace_until is not None
            and _ensure_aware(sub.grace_until) <= curr
        ):
            sub.status = SubscriptionStatus.EXPIRED.value
            tenant = await session.scalar(select(Tenant).where(Tenant.id == sub.tenant_id))
            if tenant is not None:
                tenant.plan_tier = "free"
            downgraded += 1

            live_bots = (
                await session.scalars(
                    select(Bot).where(
                        Bot.user_id == sub.user_id,
                        Bot.environment == AccountEnvironment.LIVE.value,
                        Bot.status == BotStatus.RUNNING.value,
                    )
                )
            ).all()
            for bot in live_bots:
                bot.status = BotStatus.PAUSED.value
                paused_live_bots += 1

    await session.flush()
    return {
        "expired_orders": expired_orders,
        "reminded": reminded,
        "entered_grace": entered_grace,
        "downgraded": downgraded,
        "paused_live_bots": paused_live_bots,
    }
