"""多渠道通知发送适配器（站内信、Resend/SES、Telegram、企微、飞书、钉钉、自定义 Webhook）。"""

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

from alphalynx_api.security.url_guard import validate_outbound_webhook_url


@dataclass(frozen=True, slots=True)
class NotificationPayload:
    """标准化通知消息内容。"""

    event_type: str
    title: str
    body: str
    dedup_key: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


_FRIENDLY_EVENT_PREFIX: dict[str, tuple[str, str]] = {
    "trade_fill": (
        "✅ 成交提醒",
        "这笔委托已按计划成交，可在控制台随时查看持仓与止损状态。",
    ),
    "risk_circuit_breaker": (
        "🛡️ 安全保护已触发",
        "为了守住本金，系统已暂停新开仓，待次日 08:00 (UTC+8) 自动恢复。",
    ),
    "order_rejected": (
        "⚠️ 下单未通过保护检查",
        "风控卫士或交易所校验拦截了本次下单，资金未受影响。",
    ),
    "radar_hit": (
        "📡 雷达发现关注机会",
        "行情达到你设置的关注条件，可点击查看实时价位（不构成投资建议）。",
    ),
    "anomalous_login": (
        "🔐 异地登录提醒",
        "检测到新设备或新地区登录，如非本人操作请立即在安全设置中修改密码。",
    ),
}


def humanize_notification(payload: NotificationPayload) -> tuple[str, str]:
    """将通知标题与正文转为通俗、清晰、不夸大收益的人话提示。"""
    prefix, hint = _FRIENDLY_EVENT_PREFIX.get(payload.event_type, ("🔔 灵犀管家提醒", ""))
    clean_title = payload.title.strip()
    icons = ("✅", "🛡️", "⚠️", "📡", "🔐", "🔔")
    title = (
        clean_title
        if any(clean_title.startswith(e) for e in icons)
        else f"{prefix}｜{clean_title}"
    )
    body = payload.body.strip()
    if hint and hint not in body:
        body = f"{body}\n\n💡 贴士：{hint}"
    return title, body


class NotificationChannelSender(ABC):
    """通知渠道发送抽象基类。"""

    channel_name: str

    @abstractmethod
    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool: ...


class ResendEmailSender(NotificationChannelSender):
    """基于 Resend HTTP API（兼顾 SES 适配扩展）的邮件通知发送器。"""

    channel_name = "email"

    def __init__(
        self,
        *,
        api_key: str,
        sender_email: str = "noreply@alphalynx.ai",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._sender = sender_email
        self._client = http_client

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        to_email = str(target_config.get("email") or "").strip()
        if not to_email:
            return False
        if not self._api_key:
            return True  # 未配置外部 API Key 时记录已投递占位（本地开发模式）
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=8.0)
        try:
            friendly_title, friendly_body = humanize_notification(payload)
            res = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "from": self._sender,
                    "to": [to_email],
                    "subject": f"[AlphaLynx · 灵犀] {friendly_title}",
                    "text": friendly_body,
                },
            )
            return 200 <= res.status_code < 300
        finally:
            if owns:
                await client.aclose()


class TelegramChannelSender(NotificationChannelSender):
    """Telegram Bot API sendMessage 发送器。"""

    channel_name = "telegram"

    def __init__(
        self,
        *,
        bot_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._bot_token = bot_token
        self._client = http_client

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        chat_id = str(target_config.get("chat_id") or "").strip()
        if not chat_id:
            return False
        if not self._bot_token:
            return True
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=8.0)
        try:
            friendly_title, friendly_body = humanize_notification(payload)
            res = await client.post(
                f"https://api.telegram.org/bot{self._bot_token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": f"*{friendly_title}*\n{friendly_body}",
                    "parse_mode": "Markdown",
                },
            )
            return 200 <= res.status_code < 300
        finally:
            if owns:
                await client.aclose()


class WeComWebhookSender(NotificationChannelSender):
    """企业微信群机器人 Webhook 发送器。"""

    channel_name = "wecom"

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._client = http_client

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        url = str(target_config.get("webhook_url") or "").strip()
        if not url:
            return False
        if self._client is None:
            validate_outbound_webhook_url(url, channel=self.channel_name)
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=8.0, follow_redirects=False)
        try:
            friendly_title, friendly_body = humanize_notification(payload)
            res = await client.post(
                url,
                json={
                    "msgtype": "markdown",
                    "markdown": {"content": f"### {friendly_title}\n{friendly_body}"},
                },
            )
            return 200 <= res.status_code < 300
        finally:
            if owns:
                await client.aclose()


class FeishuWebhookSender(NotificationChannelSender):
    """飞书自定义机器人 Webhook 发送器（支持可选签名校验）。"""

    channel_name = "feishu"

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._client = http_client

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        url = str(target_config.get("webhook_url") or "").strip()
        if not url:
            return False
        if self._client is None:
            validate_outbound_webhook_url(url, channel=self.channel_name)
        secret = str(target_config.get("secret") or "").strip()
        friendly_title, friendly_body = humanize_notification(payload)
        body: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": f"[{friendly_title}]\n{friendly_body}"},
        }
        if secret:
            ts = str(int(time.time()))
            string_to_sign = f"{ts}\n{secret}"
            digest = hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
            body["timestamp"] = ts
            body["sign"] = base64.b64encode(digest).decode("utf-8")

        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=8.0, follow_redirects=False)
        try:
            res = await client.post(url, json=body)
            return 200 <= res.status_code < 300
        finally:
            if owns:
                await client.aclose()


class DingTalkWebhookSender(NotificationChannelSender):
    """钉钉群机器人 Webhook 发送器（支持加签 timestamp + HMAC-SHA256）。"""

    channel_name = "dingtalk"

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._client = http_client

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        url = str(target_config.get("webhook_url") or "").strip()
        if not url:
            return False
        if self._client is None:
            validate_outbound_webhook_url(url, channel=self.channel_name)
        secret = str(target_config.get("secret") or "").strip()
        target_url = url
        if secret:
            ts_ms = str(int(time.time() * 1000))
            to_sign = f"{ts_ms}\n{secret}"
            digest = hmac.new(
                secret.encode("utf-8"), to_sign.encode("utf-8"), hashlib.sha256
            ).digest()
            sig = urllib.parse.quote_plus(base64.b64encode(digest))
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}timestamp={ts_ms}&sign={sig}"

        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=8.0, follow_redirects=False)
        try:
            friendly_title, friendly_body = humanize_notification(payload)
            res = await client.post(
                target_url,
                json={
                    "msgtype": "markdown",
                    "markdown": {
                        "title": friendly_title,
                        "text": f"#### {friendly_title}\n{friendly_body}",
                    },
                },
            )
            return 200 <= res.status_code < 300
        finally:
            if owns:
                await client.aclose()


class CustomWebhookSender(NotificationChannelSender):
    """通用自定义 Webhook 发送器（附加 X-AlphaLynx-Signature HMAC-SHA256 签名）。"""

    channel_name = "custom_webhook"

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._client = http_client

    async def send(
        self,
        *,
        target_config: dict[str, Any],
        payload: NotificationPayload,
    ) -> bool:
        url = str(target_config.get("webhook_url") or "").strip()
        if not url:
            return False
        if self._client is None:
            validate_outbound_webhook_url(url, channel=self.channel_name)
        secret = str(target_config.get("secret") or "").strip()
        raw_bytes = json.dumps(
            {
                "event_type": payload.event_type,
                "title": payload.title,
                "body": payload.body,
                "metadata": payload.metadata,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if secret:
            headers["X-AlphaLynx-Signature"] = hmac.new(
                secret.encode("utf-8"), raw_bytes, hashlib.sha256
            ).hexdigest()

        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=8.0, follow_redirects=False)
        try:
            res = await client.post(url, content=raw_bytes, headers=headers)
            return 200 <= res.status_code < 300
        finally:
            if owns:
                await client.aclose()
