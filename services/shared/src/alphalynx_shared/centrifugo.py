"""Centrifugo JWT 鉴权令牌签发工具（连接令牌与频道订阅令牌）。"""

import base64
import hashlib
import hmac
import json
import time
from typing import Any


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def sign_hs256_jwt(payload: dict[str, Any], secret: str) -> str:
    """使用 HMAC-SHA256 签发标准 JWT（无额外第三方依赖）。"""
    if len(secret.encode()) < 16:
        raise ValueError("Centrifugo JWT HMAC 密钥长度不足 16 字节")
    header = {"alg": "HS256", "typ": "JWT"}
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode())
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


class CentrifugoTokenService:
    """为前端 centrifuge-js 签发连接与私有频道订阅 JWT。"""

    def __init__(self, hmac_secret: str, *, ttl_seconds: int = 3600) -> None:
        self._secret = hmac_secret
        self._ttl_seconds = ttl_seconds

    def issue_connection_token(
        self,
        *,
        user_id: str,
        tenant_id: str,
        ttl_seconds: int | None = None,
    ) -> str:
        """签发客户端连接 Centrifugo 的主 JWT。"""
        now = int(time.time())
        exp = now + (ttl_seconds or self._ttl_seconds)
        payload: dict[str, Any] = {
            "sub": user_id,
            "iat": now,
            "exp": exp,
            "info": {"tenant_id": tenant_id},
        }
        return sign_hs256_jwt(payload, self._secret)

    def issue_subscription_token(
        self,
        *,
        user_id: str,
        channel: str,
        ttl_seconds: int | None = None,
    ) -> str:
        """签发指定频道订阅 JWT（私有频道严格绑定 user_id）。"""
        now = int(time.time())
        exp = now + (ttl_seconds or self._ttl_seconds)
        payload: dict[str, Any] = {
            "sub": user_id,
            "channel": channel,
            "iat": now,
            "exp": exp,
        }
        return sign_hs256_jwt(payload, self._secret)
