"""Google OAuth 2.0 预留登录客户端与可注入回调校验协议。"""

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx
from alphalynx_shared.exceptions import ExternalServiceError
from alphalynx_shared.resilience import RetryPolicy, execute_with_resilience


@dataclass(frozen=True, slots=True)
class GoogleUserProfile:
    """Google OAuth 认证返回的标准化用户信息。"""

    sub: str
    email: str
    email_verified: bool
    display_name: str
    avatar_url: str | None = None


class GoogleOAuthVerifier(Protocol):
    """Google OAuth 授权码交换与用户信息获取协议。"""

    def build_authorize_url(self, *, state: str) -> str: ...
    async def exchange_code(self, *, code: str) -> GoogleUserProfile: ...


class GoogleOAuthClient:
    """标准 Google OAuth 2.0 客户端实现（带超时与指数退避重试）。"""

    AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"  # noqa: S105
    USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._http_client = http_client

    def build_authorize_url(self, *, state: str) -> str:
        """构造 Google OAuth 2.0 授权跳转 URL。"""
        query = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": self._redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "access_type": "offline",
                "state": state,
                "prompt": "select_account",
            }
        )
        return f"{self.AUTH_ENDPOINT}?{query}"

    async def exchange_code(self, *, code: str) -> GoogleUserProfile:
        """用授权码换取 Access Token 并拉取 Google 用户资料。"""
        if not self._client_id or not self._client_secret:
            raise ExternalServiceError("尚未配置 Google OAuth Client ID/Secret")

        async def _exchange() -> GoogleUserProfile:
            if self._http_client is not None:
                return await self._perform_requests(self._http_client, code)
            async with httpx.AsyncClient(timeout=10.0) as client:
                return await self._perform_requests(client, code)

        return await execute_with_resilience(
            _exchange,
            timeout_seconds=10.0,
            retry_policy=RetryPolicy(max_retries=2, base_delay_seconds=0.2),
            retry_exceptions=(httpx.TimeoutException, httpx.TransportError, OSError),
        )

    async def _perform_requests(self, client: httpx.AsyncClient, code: str) -> GoogleUserProfile:
        token_resp = await client.post(
            self.TOKEN_ENDPOINT,
            data={
                "code": code,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self._redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        token_resp.raise_for_status()
        access_token = token_resp.json().get("access_token")
        if not access_token:
            raise ExternalServiceError("Google OAuth 未返回 access_token")

        info_resp = await client.get(
            self.USERINFO_ENDPOINT,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        info_resp.raise_for_status()
        info = info_resp.json()
        return GoogleUserProfile(
            sub=str(info["sub"]),
            email=str(info["email"]).lower(),
            email_verified=bool(info.get("email_verified", False)),
            display_name=str(info.get("name") or info["email"].split("@")[0]),
            avatar_url=info.get("picture"),
        )
