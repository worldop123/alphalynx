"""JWT Access(15m)/Refresh(30d) 签发、黑名单与邮箱验证码存储。"""

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from alphalynx_shared.centrifugo import sign_hs256_jwt
from alphalynx_shared.exceptions import AuthenticationError
from redis.asyncio import Redis

from alphalynx_api.auth import verify_hs256_jwt
from alphalynx_api.security.passwords import hash_one_time_code, verify_one_time_code


class KeyValueExStore(Protocol):
    """支持过期时间的键值存储抽象（Redis 或测试用内存存储）。"""

    async def set_ex(self, key: str, value: str, ttl_seconds: int) -> None: ...
    async def get(self, key: str) -> str | None: ...
    async def delete(self, key: str) -> None: ...


class RedisKeyValueStore:
    """基于 Redis 的带 TTL 存储实现。"""

    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client

    async def set_ex(self, key: str, value: str, ttl_seconds: int) -> None:
        await self._redis.set(key, value, ex=max(1, ttl_seconds))

    async def get(self, key: str) -> str | None:
        val = await self._redis.get(key)
        if val is None:
            return None
        return val.decode() if isinstance(val, bytes) else str(val)

    async def delete(self, key: str) -> None:
        await self._redis.delete(key)


class InMemoryKeyValueStore:
    """线程/协程安全的内存 TTL 存储（供单元测试与无 Redis 本地开发使用）。"""

    def __init__(self) -> None:
        self._data: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    async def set_ex(self, key: str, value: str, ttl_seconds: int) -> None:
        async with self._lock:
            self._data[key] = (value, time.monotonic() + max(1, ttl_seconds))

    async def get(self, key: str) -> str | None:
        async with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            val, exp_at = entry
            if time.monotonic() > exp_at:
                self._data.pop(key, None)
                return None
            return val

    async def delete(self, key: str) -> None:
        async with self._lock:
            self._data.pop(key, None)


@dataclass(frozen=True, slots=True)
class TokenPair:
    """双令牌返回结构：Access 15 分钟 + Refresh 30 天。"""

    access_token: str
    refresh_token: str
    access_expires_in_seconds: int
    refresh_expires_in_seconds: int
    refresh_jti: str
    family_id: str


class JwtTokenManager:
    """JWT 访问与刷新令牌管理器（支持黑名单与家族轮换）。"""

    def __init__(
        self,
        *,
        secret_key: str,
        access_expire_minutes: int = 15,
        refresh_expire_days: int = 30,
        blacklist_store: KeyValueExStore | None = None,
    ) -> None:
        self._secret = secret_key
        self._access_ttl = access_expire_minutes * 60
        self._refresh_ttl = refresh_expire_days * 86400
        self._blacklist: KeyValueExStore = blacklist_store or InMemoryKeyValueStore()

    def issue_token_pair(
        self,
        *,
        user_id: uuid.UUID,
        tenant_id: uuid.UUID,
        roles: list[str],
        permissions: list[str],
        device_id: uuid.UUID | None = None,
        family_id: str | None = None,
    ) -> TokenPair:
        now = int(time.time())
        access_jti = uuid.uuid4().hex
        refresh_jti = uuid.uuid4().hex
        fam = family_id or uuid.uuid4().hex

        access_payload: dict[str, Any] = {
            "sub": str(user_id),
            "tenant_id": str(tenant_id),
            "roles": roles,
            "permissions": permissions,
            "token_type": "access",
            "jti": access_jti,
            "iat": now,
            "exp": now + self._access_ttl,
        }
        refresh_payload: dict[str, Any] = {
            "sub": str(user_id),
            "tenant_id": str(tenant_id),
            "device_id": str(device_id) if device_id else None,
            "token_type": "refresh",
            "jti": refresh_jti,
            "family_id": fam,
            "iat": now,
            "exp": now + self._refresh_ttl,
        }
        return TokenPair(
            access_token=sign_hs256_jwt(access_payload, self._secret),
            refresh_token=sign_hs256_jwt(refresh_payload, self._secret),
            access_expires_in_seconds=self._access_ttl,
            refresh_expires_in_seconds=self._refresh_ttl,
            refresh_jti=refresh_jti,
            family_id=fam,
        )

    async def blacklist_jti(self, jti: str, *, ttl_seconds: int) -> None:
        await self._blacklist.set_ex(f"jwt:blacklist:{jti}", "1", ttl_seconds)

    async def is_blacklisted(self, jti: str) -> bool:
        return (await self._blacklist.get(f"jwt:blacklist:{jti}")) is not None

    async def decode_and_verify(self, token: str, *, expected_type: str) -> dict[str, object]:
        payload = verify_hs256_jwt(token, self._secret)
        if payload.get("token_type") != expected_type:
            raise AuthenticationError("令牌类型不匹配")
        jti = str(payload.get("jti", ""))
        if not jti:
            raise AuthenticationError("令牌缺少 jti")
        if await self.is_blacklisted(jti):
            raise AuthenticationError("令牌已被吊销")
        return payload


class EmailVerificationService:
    """邮箱验证码签发与校验服务（防重放、限时消费）。"""

    def __init__(self, *, store: KeyValueExStore, pepper: str) -> None:
        self._store = store
        self._pepper = pepper

    async def store_code(
        self, *, purpose: str, email: str, code: str, ttl_seconds: int = 600
    ) -> None:
        key = f"auth:email_otp:{purpose}:{email.lower().strip()}"
        digest = hash_one_time_code(code, pepper=self._pepper)
        await self._store.set_ex(key, digest, ttl_seconds)

    async def verify_and_consume(self, *, purpose: str, email: str, code: str) -> bool:
        key = f"auth:email_otp:{purpose}:{email.lower().strip()}"
        stored = await self._store.get(key)
        if stored is None:
            return False
        if not verify_one_time_code(code, stored, pepper=self._pepper):
            return False
        await self._store.delete(key)
        return True
