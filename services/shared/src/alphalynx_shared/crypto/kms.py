"""主密钥（KEK）提供方抽象：支持环境变量 KMS、开发环境本地密钥文件与 HashiCorp Vault。"""

import base64
import json
import os
from abc import ABC, abstractmethod
from pathlib import Path

import httpx

from alphalynx_shared.config import Settings
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)

AES_256_KEY_BYTES = 32


class MasterKeyError(RuntimeError):
    """主密钥加载、解析或校验失败异常（绝不携带密钥原文）。"""


def _decode_master_key(raw_b64: str) -> bytes:
    """将 Base64 字符串解码并校验为 32 字节（256-bit）主密钥。"""
    cleaned = raw_b64.strip()
    if not cleaned:
        raise MasterKeyError("主密钥配置为空")
    try:
        key_bytes = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise MasterKeyError("主密钥 Base64 格式无效") from exc
    if len(key_bytes) != AES_256_KEY_BYTES:
        raise MasterKeyError(
            f"主密钥长度必须为 {AES_256_KEY_BYTES} 字节（256-bit），当前为 {len(key_bytes)} 字节"
        )
    return key_bytes


class MasterKeyProvider(ABC):
    """主密钥（KEK）提供方抽象基类。"""

    @abstractmethod
    async def get_master_key(self, key_id: str | None = None) -> tuple[str, bytes]:
        """返回 (key_id, 32字节主密钥)。"""


class MultiVersionMasterKeyProvider(MasterKeyProvider):
    """多版本主密钥（KEK）密钥环：支持平滑轮换期间同时解密旧版与加密新版 DEK。"""

    def __init__(self, *, current_key_id: str, keys_b64: dict[str, str]) -> None:
        if not current_key_id.strip():
            raise MasterKeyError("current_key_id 不能为空")
        if current_key_id not in keys_b64:
            raise MasterKeyError(f"密钥环中缺少当前活跃版本: {current_key_id}")
        self._current_key_id = current_key_id
        self._keys: dict[str, bytes] = {
            kid: _decode_master_key(raw) for kid, raw in keys_b64.items()
        }

    @classmethod
    def from_json(cls, raw_json: str, *, current_key_id: str) -> "MultiVersionMasterKeyProvider":
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise MasterKeyError("KMS 密钥环 JSON 格式无效") from exc
        if not isinstance(parsed, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()
        ):
            raise MasterKeyError("KMS 密钥环必须为 {key_id: base64_key} 字符串字典")
        return cls(current_key_id=current_key_id, keys_b64=parsed)

    async def get_master_key(self, key_id: str | None = None) -> tuple[str, bytes]:
        target_id = key_id or self._current_key_id
        key_bytes = self._keys.get(target_id)
        if key_bytes is None:
            raise MasterKeyError(f"密钥环中未找到版本: {target_id}")
        return target_id, key_bytes


class EnvMasterKeyProvider(MasterKeyProvider):
    """从环境变量注入读取 Base64 主密钥（适用于容器 KMS / 云密钥注入）。"""

    def __init__(self, master_key_b64: str, *, key_id: str = "v1") -> None:
        self._key_id = key_id
        self._key_bytes = _decode_master_key(master_key_b64)

    async def get_master_key(self, key_id: str | None = None) -> tuple[str, bytes]:
        if key_id is not None and key_id != self._key_id:
            raise MasterKeyError(f"未找到指定版本的主密钥: {key_id}")
        return self._key_id, self._key_bytes


class LocalFileMasterKeyProvider(MasterKeyProvider):
    """本地文件主密钥提供方（仅限非生产环境开发与本地测试）。"""

    def __init__(
        self,
        key_path: Path,
        *,
        key_id: str = "v1",
        auto_create: bool = True,
    ) -> None:
        self._key_path = key_path
        self._key_id = key_id
        self._auto_create = auto_create

    async def get_master_key(self, key_id: str | None = None) -> tuple[str, bytes]:
        if key_id is not None and key_id != self._key_id:
            raise MasterKeyError(f"未找到指定版本的本地主密钥: {key_id}")

        if not self._key_path.exists():
            if not self._auto_create:
                raise MasterKeyError(f"本地主密钥文件不存在: {self._key_path}")
            self._key_path.parent.mkdir(parents=True, exist_ok=True)
            generated = os.urandom(AES_256_KEY_BYTES)
            encoded = base64.b64encode(generated).decode("ascii")
            self._key_path.write_text(encoded, encoding="utf-8")
            return self._key_id, generated

        content = self._key_path.read_text(encoding="utf-8")
        return self._key_id, _decode_master_key(content)


class VaultMasterKeyProvider(MasterKeyProvider):
    """HashiCorp Vault KV v2 主密钥提供方（内置超时、指数退避重试与熔断）。"""

    def __init__(
        self,
        *,
        vault_addr: str,
        vault_token: str,
        key_path: str,
        key_id: str = "v1",
        timeout_seconds: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not vault_token.strip():
            raise MasterKeyError("Vault Token 不能为空")
        self._vault_addr = vault_addr.rstrip("/")
        self._vault_token = vault_token
        self._key_path = key_path.lstrip("/")
        self._key_id = key_id
        self._timeout_seconds = timeout_seconds
        self._external_client = http_client
        self._breaker = AsyncCircuitBreaker(
            "hashicorp-vault-kms",
            failure_threshold=5,
            recovery_timeout_seconds=30.0,
        )
        self._retry_policy = RetryPolicy(max_retries=2, base_delay_seconds=0.2)

    async def get_master_key(self, key_id: str | None = None) -> tuple[str, bytes]:
        target_key_id = key_id or self._key_id
        url = f"{self._vault_addr}/v1/{self._key_path}"
        headers = {"X-Vault-Token": self._vault_token}

        async def _fetch() -> httpx.Response:
            if self._external_client is not None:
                resp = await self._external_client.get(url, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=self._timeout_seconds, trust_env=False) as client:
                    resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            return resp

        try:
            response = await execute_with_resilience(
                _fetch,
                timeout_seconds=self._timeout_seconds,
                retry_policy=self._retry_policy,
                circuit_breaker=self._breaker,
                retry_exceptions=(httpx.TimeoutException, httpx.TransportError, OSError),
            )
            payload = response.json()
            # 兼容 KV v2 (data.data.<key_id>) 与 KV v1 (data.<key_id>)
            data_node = payload.get("data", {})
            inner = data_node.get("data", data_node)
            raw_b64 = inner.get(target_key_id) or inner.get("master_key_b64")
            if not isinstance(raw_b64, str):
                raise MasterKeyError(f"Vault 响应中缺少主密钥字段: {target_key_id}")
            return target_key_id, _decode_master_key(raw_b64)
        except MasterKeyError:
            raise
        except Exception as exc:
            raise MasterKeyError(f"从 Vault 获取主密钥失败 ({type(exc).__name__})") from exc


def build_master_key_provider(settings: Settings) -> MasterKeyProvider:
    """根据全局配置构造对应的主密钥提供方（支持多版本密钥环轮换）。"""
    keyring_raw = settings.kms_keyring_json.get_secret_value().strip()
    if keyring_raw:
        return MultiVersionMasterKeyProvider.from_json(
            keyring_raw, current_key_id=settings.kms_key_id
        )
    if settings.kms_provider == "env":
        return EnvMasterKeyProvider(
            settings.kms_master_key_b64.get_secret_value(),
            key_id=settings.kms_key_id,
        )
    if settings.kms_provider == "vault":
        return VaultMasterKeyProvider(
            vault_addr=settings.vault_addr,
            vault_token=settings.vault_token.get_secret_value(),
            key_path=settings.vault_key_path,
            key_id=settings.kms_key_id,
        )
    if settings.env == "production":
        raise MasterKeyError("生产环境严禁回退到本地文件主密钥")
    return LocalFileMasterKeyProvider(
        settings.kms_local_key_path,
        key_id=settings.kms_key_id,
        auto_create=True,
    )
