"""Authenticated async HTTP client for the AlphaLynx REST API."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True, slots=True)
class AlphaLynxMcpConfig:
    api_url: str
    email: str = ""
    password: str = ""
    totp_code: str = ""
    access_token: str = ""
    timeout_seconds: float = 30.0

    @classmethod
    def from_env(cls) -> "AlphaLynxMcpConfig":
        return cls(
            api_url=os.getenv("ALPHALYNX_API_URL", "https://alphalynx-api.aigoogle.xyz").rstrip("/"),
            email=os.getenv("ALPHALYNX_EMAIL", "").strip(),
            password=os.getenv("ALPHALYNX_PASSWORD", ""),
            totp_code=os.getenv("ALPHALYNX_TOTP_CODE", "").strip(),
            access_token=os.getenv("ALPHALYNX_API_TOKEN", "").strip(),
            timeout_seconds=float(os.getenv("ALPHALYNX_TIMEOUT_SECONDS", "30")),
        )


class AlphaLynxApiError(RuntimeError):
    """Raised when the AlphaLynx API returns an HTTP or envelope error."""


class AlphaLynxHttpClient:
    """Thread/async-safe AlphaLynx API client with transparent login and token refresh."""

    def __init__(
        self,
        config: AlphaLynxMcpConfig | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or AlphaLynxMcpConfig.from_env()
        self._client = http_client
        self._access_token = self.config.access_token
        self._refresh_token = ""
        self._auth_lock = asyncio.Lock()

    def _ensure_http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.config.api_url,
                timeout=self.config.timeout_seconds,
                follow_redirects=True,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def login(self) -> str:
        if not self.config.email or not self.config.password:
            if self._access_token:
                return self._access_token
            raise AlphaLynxApiError(
                "Missing credentials: set ALPHALYNX_API_TOKEN or ALPHALYNX_EMAIL + ALPHALYNX_PASSWORD."
            )
        cli = self._ensure_http()
        payload: dict[str, Any] = {
            "email": self.config.email,
            "password": self.config.password,
        }
        if self.config.totp_code:
            payload["totp_code"] = self.config.totp_code
        resp = await cli.post("/api/v1/auth/login", json=payload)
        body = resp.json()
        if resp.status_code >= 400 or body.get("code") != 0:
            raise AlphaLynxApiError(body.get("message") or f"Login failed: HTTP {resp.status_code}")
        data = body.get("data") or {}
        self._access_token = str(data.get("access_token") or "")
        self._refresh_token = str(data.get("refresh_token") or "")
        if not self._access_token:
            raise AlphaLynxApiError("Login response missing access_token")
        return self._access_token

    async def _refresh_or_relogin(self) -> str:
        async with self._auth_lock:
            cli = self._ensure_http()
            if self._refresh_token:
                try:
                    resp = await cli.post(
                        "/api/v1/auth/refresh",
                        json={"refresh_token": self._refresh_token},
                    )
                    if resp.status_code == 200:
                        body = resp.json()
                        if body.get("code") == 0:
                            data = body.get("data") or {}
                            tok = str(data.get("access_token") or "")
                            if tok:
                                self._access_token = tok
                                if data.get("refresh_token"):
                                    self._refresh_token = str(data["refresh_token"])
                                return tok
                except Exception:
                    pass
            return await self.login()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth_required: bool = True,
        timeout: float | None = None,
    ) -> Any:
        cli = self._ensure_http()
        if auth_required and not self._access_token:
            async with self._auth_lock:
                if not self._access_token:
                    await self.login()

        for attempt in range(2):
            headers: dict[str, str] = {"Accept": "application/json"}
            if auth_required and self._access_token:
                headers["Authorization"] = f"Bearer {self._access_token}"
            resp = await cli.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
                timeout=timeout or self.config.timeout_seconds,
            )
            if resp.status_code == 401 and auth_required and attempt == 0:
                await self._refresh_or_relogin()
                continue
            try:
                body = resp.json()
            except Exception as exc:
                raise AlphaLynxApiError(
                    f"{method} {path} returned non-JSON HTTP {resp.status_code}"
                ) from exc
            if resp.status_code >= 400 or body.get("code") != 0:
                msg = body.get("message") or f"HTTP {resp.status_code}"
                raise AlphaLynxApiError(f"{method} {path} failed: {msg}")
            return body.get("data")
        raise AlphaLynxApiError(f"{method} {path} failed after retry")
