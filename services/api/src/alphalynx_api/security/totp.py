"""TOTP 2FA 双因素认证与一次性恢复码管理。"""

import secrets

import pyotp
from alphalynx_shared.crypto.envelope import (
    EncryptedEnvelope,
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)

from alphalynx_api.security.passwords import hash_one_time_code, verify_one_time_code


def build_totp_aad(*, tenant_id: str, user_id: str) -> bytes:
    """构造 TOTP 密钥信封绑定的 AAD。"""
    return build_credential_aad(
        tenant_id=tenant_id,
        user_id=user_id,
        credential_id="totp-2fa",
    )


def generate_totp_secret() -> str:
    """生成 Base32 编码的 TOTP 密钥。"""
    return pyotp.random_base32()


def build_totp_uri(*, secret: str, email: str, issuer: str = "AlphaLynx") -> str:
    """生成标准 otpauth:// 二维码绑定 URI。"""
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=issuer)


def verify_totp_code(*, secret: str, code: str) -> bool:
    """校验 6 位动态口令（允许前后 1 个时间窗口容差）。"""
    cleaned = code.strip().replace(" ", "")
    if not cleaned.isdigit():
        return False
    return pyotp.TOTP(secret).verify(cleaned, valid_window=1)


def generate_recovery_codes(*, count: int = 8, pepper: str) -> tuple[list[str], list[str]]:
    """生成一次性恢复码及对应哈希列表（明文仅在绑定时返回一次）。"""
    plain_codes: list[str] = []
    hashed_codes: list[str] = []
    for _ in range(count):
        part1 = secrets.token_hex(2).upper()
        part2 = secrets.token_hex(2).upper()
        code = f"{part1}-{part2}"
        plain_codes.append(code)
        hashed_codes.append(hash_one_time_code(code, pepper=pepper))
    return plain_codes, hashed_codes


def consume_recovery_code(
    raw_code: str,
    hashed_codes: list[str],
    *,
    pepper: str,
) -> tuple[bool, list[str]]:
    """校验并作废用过的一次性恢复码，返回 (是否命中, 剩余哈希列表)。"""
    normalized = raw_code.strip().upper()
    for idx, expected_hash in enumerate(hashed_codes):
        if verify_one_time_code(normalized, expected_hash, pepper=pepper):
            remaining = [*hashed_codes[:idx], *hashed_codes[idx + 1 :]]
            return True, remaining
    return False, hashed_codes


async def encrypt_totp_secret(
    cipher: EnvelopeCipher,
    *,
    secret: str,
    tenant_id: str,
    user_id: str,
) -> EncryptedEnvelope:
    """使用平台 AES-256-GCM 信封加密存储用户 TOTP 密钥。"""
    aad = build_totp_aad(tenant_id=tenant_id, user_id=user_id)
    payload = ExchangeSecretPayload(api_key="totp", api_secret=secret)
    return await cipher.encrypt_secret(payload, aad=aad)


async def decrypt_totp_secret(
    cipher: EnvelopeCipher,
    *,
    envelope: EncryptedEnvelope,
    tenant_id: str,
    user_id: str,
) -> str:
    """解密用户 TOTP 密钥。"""
    aad = build_totp_aad(tenant_id=tenant_id, user_id=user_id)
    payload = await cipher.decrypt_secret(envelope, aad=aad)
    return payload.api_secret
