"""AES-256-GCM 信封加密实现与 API Key 安全指纹工具。"""

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, Field

from alphalynx_shared.crypto.kms import AES_256_KEY_BYTES, MasterKeyProvider
from alphalynx_shared.logging import REDACTED_PLACEHOLDER

GCM_NONCE_BYTES = 12


class EnvelopeDecryptionError(RuntimeError):
    """信封解密或完整性校验失败（绝不暴露密钥或密文细节）。"""


@dataclass(frozen=True, slots=True)
class ExchangeSecretPayload:
    """交易所 API 凭证内存载荷，禁止在日志或 repr 中打印明文。"""

    api_key: str
    api_secret: str
    passphrase: str | None = None

    def __repr__(self) -> str:
        return (
            "ExchangeSecretPayload("
            f"api_key={mask_api_key(self.api_key)!r}, "
            f"api_secret={REDACTED_PLACEHOLDER!r}, "
            f"passphrase={REDACTED_PLACEHOLDER if self.passphrase else None!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()


class EncryptedEnvelope(BaseModel):
    """持久化至数据库的信封加密数据结构（不含任何明文）。"""

    version: int = Field(default=1, ge=1)
    key_id: str = Field(min_length=1, max_length=64)
    dek_nonce_b64: str
    encrypted_dek_b64: str
    payload_nonce_b64: str
    ciphertext_b64: str


class EncryptedFieldBlob(BaseModel):
    """单字段 AES-256-GCM 密文块（由记录级随机 DEK 加密）。"""

    nonce_b64: str
    ciphertext_b64: str


class EncryptedAccountSecrets(BaseModel):
    """exchange_accounts 专用分字段信封加密结果：同一 DEK 加密三字段，DEK 由 KEK 加密。"""

    version: int = Field(default=1, ge=1)
    key_id: str = Field(min_length=1, max_length=64)
    dek_nonce_b64: str
    encrypted_dek_b64: str
    encrypted_key: EncryptedFieldBlob
    encrypted_secret: EncryptedFieldBlob
    encrypted_passphrase: EncryptedFieldBlob | None = None


def build_credential_aad(*, tenant_id: str, user_id: str, credential_id: str) -> bytes:
    """构造绑定租户、用户与凭证 ID 的关联认证数据（AAD），防止跨租户密文移植。"""
    return f"alphalynx:v1:{tenant_id}:{user_id}:{credential_id}".encode()


def mask_api_key(api_key: str) -> str:
    """生成用于前端展示与审计的脱敏 API Key（仅保留前 4 后 4 位）。"""
    stripped = api_key.strip()
    if len(stripped) <= 8:
        return "*" * max(4, len(stripped))
    return f"{stripped[:4]}****{stripped[-4:]}"


def compute_key_fingerprint(
    *,
    exchange: str,
    environment: str,
    api_key: str,
    pepper: str,
) -> str:
    """使用 HMAC-SHA256 计算不可逆 API Key 指纹，用于在不存明文的前提下查重。"""
    if not pepper.strip():
        raise ValueError("key_fingerprint_pepper 不能为空")
    message = f"{exchange.lower()}:{environment.lower()}:{api_key.strip()}".encode()
    return hmac.new(pepper.encode(), message, hashlib.sha256).hexdigest()


class EnvelopeCipher:
    """AES-256-GCM 双层信封加密器（DEK 加密业务数据，KEK 加密 DEK）。"""

    def __init__(self, key_provider: MasterKeyProvider) -> None:
        self._key_provider = key_provider

    async def encrypt_secret(
        self,
        payload: ExchangeSecretPayload,
        *,
        aad: bytes,
    ) -> EncryptedEnvelope:
        """生成独立随机 DEK 加密 API 凭证，并用主密钥（KEK）封装 DEK。"""
        key_id, kek_bytes = await self._key_provider.get_master_key()

        # 1. 为本条记录生成唯一 256-bit DEK
        dek_bytes = os.urandom(AES_256_KEY_BYTES)
        payload_nonce = os.urandom(GCM_NONCE_BYTES)
        dek_nonce = os.urandom(GCM_NONCE_BYTES)

        plaintext_bytes = json.dumps(
            {
                "api_key": payload.api_key,
                "api_secret": payload.api_secret,
                "passphrase": payload.passphrase,
            },
            separators=(",", ":"),
        ).encode("utf-8")

        # 2. 使用 DEK + AAD 加密业务载荷
        ciphertext = AESGCM(dek_bytes).encrypt(payload_nonce, plaintext_bytes, aad)
        # 3. 使用 KEK + AAD 加密 DEK
        encrypted_dek = AESGCM(kek_bytes).encrypt(dek_nonce, dek_bytes, aad)

        return EncryptedEnvelope(
            version=1,
            key_id=key_id,
            dek_nonce_b64=base64.b64encode(dek_nonce).decode("ascii"),
            encrypted_dek_b64=base64.b64encode(encrypted_dek).decode("ascii"),
            payload_nonce_b64=base64.b64encode(payload_nonce).decode("ascii"),
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
        )

    async def decrypt_secret(
        self,
        envelope: EncryptedEnvelope,
        *,
        aad: bytes,
    ) -> ExchangeSecretPayload:
        """校验 AAD 完整性并解密恢复 ExchangeSecretPayload。"""
        _, kek_bytes = await self._key_provider.get_master_key(envelope.key_id)

        try:
            dek_nonce = base64.b64decode(envelope.dek_nonce_b64, validate=True)
            encrypted_dek = base64.b64decode(envelope.encrypted_dek_b64, validate=True)
            payload_nonce = base64.b64decode(envelope.payload_nonce_b64, validate=True)
            ciphertext = base64.b64decode(envelope.ciphertext_b64, validate=True)

            dek_bytes = AESGCM(kek_bytes).decrypt(dek_nonce, encrypted_dek, aad)
            plaintext_bytes = AESGCM(dek_bytes).decrypt(payload_nonce, ciphertext, aad)
            data = json.loads(plaintext_bytes.decode("utf-8"))
        except InvalidTag as exc:
            raise EnvelopeDecryptionError("信封密文或 AAD 完整性校验失败") from exc
        except Exception as exc:
            raise EnvelopeDecryptionError(f"信封解密失败 ({type(exc).__name__})") from exc

        return ExchangeSecretPayload(
            api_key=str(data["api_key"]),
            api_secret=str(data["api_secret"]),
            passphrase=data.get("passphrase"),
        )

    async def encrypt_account_fields(
        self,
        payload: ExchangeSecretPayload,
        *,
        aad: bytes,
    ) -> EncryptedAccountSecrets:
        """为 exchange_accounts 生成随机 DEK 分别加密 key/secret/passphrase，再用 KEK 加密 DEK。"""
        key_id, kek_bytes = await self._key_provider.get_master_key()
        dek_bytes = os.urandom(AES_256_KEY_BYTES)
        dek_nonce = os.urandom(GCM_NONCE_BYTES)
        encrypted_dek = AESGCM(kek_bytes).encrypt(dek_nonce, dek_bytes, aad)

        def _enc_field(raw: str) -> EncryptedFieldBlob:
            nonce = os.urandom(GCM_NONCE_BYTES)
            ct = AESGCM(dek_bytes).encrypt(nonce, raw.encode(), aad)
            return EncryptedFieldBlob(
                nonce_b64=base64.b64encode(nonce).decode("ascii"),
                ciphertext_b64=base64.b64encode(ct).decode("ascii"),
            )

        return EncryptedAccountSecrets(
            version=1,
            key_id=key_id,
            dek_nonce_b64=base64.b64encode(dek_nonce).decode("ascii"),
            encrypted_dek_b64=base64.b64encode(encrypted_dek).decode("ascii"),
            encrypted_key=_enc_field(payload.api_key),
            encrypted_secret=_enc_field(payload.api_secret),
            encrypted_passphrase=(
                _enc_field(payload.passphrase) if payload.passphrase is not None else None
            ),
        )

    async def decrypt_account_fields(
        self,
        secrets: EncryptedAccountSecrets,
        *,
        aad: bytes,
    ) -> ExchangeSecretPayload:
        """解密 exchange_accounts 分字段密文（生产架构仅限 engine 服务调用）。"""
        _, kek_bytes = await self._key_provider.get_master_key(secrets.key_id)
        try:
            dek_nonce = base64.b64decode(secrets.dek_nonce_b64, validate=True)
            encrypted_dek = base64.b64decode(secrets.encrypted_dek_b64, validate=True)
            dek_bytes = AESGCM(kek_bytes).decrypt(dek_nonce, encrypted_dek, aad)

            def _dec_field(blob: EncryptedFieldBlob) -> str:
                nonce = base64.b64decode(blob.nonce_b64, validate=True)
                ct = base64.b64decode(blob.ciphertext_b64, validate=True)
                return AESGCM(dek_bytes).decrypt(nonce, ct, aad).decode("utf-8")

            api_key = _dec_field(secrets.encrypted_key)
            api_secret = _dec_field(secrets.encrypted_secret)
            passphrase = (
                _dec_field(secrets.encrypted_passphrase)
                if secrets.encrypted_passphrase is not None
                else None
            )
        except InvalidTag as exc:
            raise EnvelopeDecryptionError("账户凭证密文或 AAD 完整性校验失败") from exc
        except Exception as exc:
            raise EnvelopeDecryptionError(f"账户凭证解密失败 ({type(exc).__name__})") from exc

        return ExchangeSecretPayload(
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
        )

    async def rewrap_envelope_dek(
        self,
        envelope: EncryptedEnvelope,
        *,
        aad: bytes,
        target_key_id: str | None = None,
    ) -> EncryptedEnvelope:
        """主密钥轮换：用旧 KEK 解封 DEK，再用新 KEK 与新随机 Nonce 重加密 DEK（密文不变）。"""
        _, old_kek = await self._key_provider.get_master_key(envelope.key_id)
        new_key_id, new_kek = await self._key_provider.get_master_key(target_key_id)
        if new_key_id == envelope.key_id:
            return envelope
        try:
            dek_nonce = base64.b64decode(envelope.dek_nonce_b64, validate=True)
            encrypted_dek = base64.b64decode(envelope.encrypted_dek_b64, validate=True)
            dek_bytes = AESGCM(old_kek).decrypt(dek_nonce, encrypted_dek, aad)
        except InvalidTag as exc:
            raise EnvelopeDecryptionError("重加密 DEK 时旧主密钥或 AAD 校验失败") from exc
        except Exception as exc:
            raise EnvelopeDecryptionError(f"重加密 DEK 失败 ({type(exc).__name__})") from exc

        new_dek_nonce = os.urandom(GCM_NONCE_BYTES)
        new_encrypted_dek = AESGCM(new_kek).encrypt(new_dek_nonce, dek_bytes, aad)
        return EncryptedEnvelope(
            version=envelope.version,
            key_id=new_key_id,
            dek_nonce_b64=base64.b64encode(new_dek_nonce).decode("ascii"),
            encrypted_dek_b64=base64.b64encode(new_encrypted_dek).decode("ascii"),
            payload_nonce_b64=envelope.payload_nonce_b64,
            ciphertext_b64=envelope.ciphertext_b64,
        )

    async def rewrap_account_secrets_dek(
        self,
        secrets: EncryptedAccountSecrets,
        *,
        aad: bytes,
        target_key_id: str | None = None,
    ) -> EncryptedAccountSecrets:
        """exchange_accounts 专用主密钥轮换：仅重加密 DEK，不落盘不解密业务密文。"""
        _, old_kek = await self._key_provider.get_master_key(secrets.key_id)
        new_key_id, new_kek = await self._key_provider.get_master_key(target_key_id)
        if new_key_id == secrets.key_id:
            return secrets
        try:
            dek_nonce = base64.b64decode(secrets.dek_nonce_b64, validate=True)
            encrypted_dek = base64.b64decode(secrets.encrypted_dek_b64, validate=True)
            dek_bytes = AESGCM(old_kek).decrypt(dek_nonce, encrypted_dek, aad)
        except InvalidTag as exc:
            raise EnvelopeDecryptionError("账户 DEK 轮换校验失败") from exc
        except Exception as exc:
            raise EnvelopeDecryptionError(f"账户 DEK 轮换失败 ({type(exc).__name__})") from exc

        new_dek_nonce = os.urandom(GCM_NONCE_BYTES)
        new_encrypted_dek = AESGCM(new_kek).encrypt(new_dek_nonce, dek_bytes, aad)
        return EncryptedAccountSecrets(
            version=secrets.version,
            key_id=new_key_id,
            dek_nonce_b64=base64.b64encode(new_dek_nonce).decode("ascii"),
            encrypted_dek_b64=base64.b64encode(new_encrypted_dek).decode("ascii"),
            encrypted_key=secrets.encrypted_key,
            encrypted_secret=secrets.encrypted_secret,
            encrypted_passphrase=secrets.encrypted_passphrase,
        )
