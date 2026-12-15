"""AlphaLynx · 灵犀主密钥 (KEK) 平滑轮换脚本。

用法示例:
    ALPHALYNX_KMS_KEYRING_JSON='{"v1":"...old_b64...","v2":"...new_b64..."}' \\
    python scripts/rotate_master_key.py --target-key-id v2 --dry-run

原理:
1. 通过 MultiVersionMasterKeyProvider 加载包含旧/新 KEK 的密钥环。
2. 对每条加密记录（exchange_accounts / exchange_credentials / users.totp_secret_encrypted），
   使用原 key_id 对应的旧 KEK 及记录绑定的 AAD 解封 DEK，再用新 KEK 与新随机 GCM Nonce
   重加密 DEK 并更新 key_id，业务数据密文保持不变，整个过程不暴露或重加密明文业务数据。
"""

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from alphalynx_shared.config import get_settings
from alphalynx_shared.crypto.envelope import (
    EncryptedAccountSecrets,
    EncryptedEnvelope,
    EncryptedFieldBlob,
    EnvelopeCipher,
    build_credential_aad,
)
from alphalynx_shared.crypto.kms import (
    MasterKeyProvider,
    MultiVersionMasterKeyProvider,
    build_master_key_provider,
)
from alphalynx_shared.db.base import create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeAccount, ExchangeCredential, User
from alphalynx_shared.logging import configure_logging, get_logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)


async def rotate_all_deks(
    session: AsyncSession,
    cipher: EnvelopeCipher,
    *,
    target_key_id: str,
    dry_run: bool = False,
) -> dict[str, int]:
    """扫描并重加密全部受保护表中记录级 DEK 至目标主密钥版本。"""
    stats: dict[str, int] = {
        "exchange_accounts_rotated": 0,
        "exchange_accounts_skipped": 0,
        "exchange_credentials_rotated": 0,
        "exchange_credentials_skipped": 0,
        "users_totp_rotated": 0,
        "users_totp_skipped": 0,
    }

    # 1. exchange_accounts (分字段加密)
    accounts = (await session.scalars(select(ExchangeAccount))).all()
    for acc in accounts:
        if acc.key_id == target_key_id:
            stats["exchange_accounts_skipped"] += 1
            continue
        aad = build_credential_aad(
            tenant_id=str(acc.tenant_id),
            user_id=str(acc.user_id),
            credential_id=str(acc.id),
        )
        secrets = EncryptedAccountSecrets(
            version=1,
            key_id=acc.key_id,
            dek_nonce_b64=acc.dek_nonce_b64,
            encrypted_dek_b64=acc.encrypted_dek_b64,
            encrypted_key=EncryptedFieldBlob.model_validate(acc.encrypted_key),
            encrypted_secret=EncryptedFieldBlob.model_validate(acc.encrypted_secret),
            encrypted_passphrase=(
                EncryptedFieldBlob.model_validate(acc.encrypted_passphrase)
                if acc.encrypted_passphrase is not None
                else None
            ),
        )
        rotated = await cipher.rewrap_account_secrets_dek(
            secrets, aad=aad, target_key_id=target_key_id
        )
        if not dry_run:
            acc.key_id = rotated.key_id
            acc.dek_nonce_b64 = rotated.dek_nonce_b64
            acc.encrypted_dek_b64 = rotated.encrypted_dek_b64
        stats["exchange_accounts_rotated"] += 1

    # 2. exchange_credentials (整包信封加密)
    creds = (await session.scalars(select(ExchangeCredential))).all()
    for cred in creds:
        raw_env = dict(cred.encrypted_envelope or {})
        if not raw_env:
            stats["exchange_credentials_skipped"] += 1
            continue
        env_obj = EncryptedEnvelope.model_validate(raw_env)
        if env_obj.key_id == target_key_id:
            stats["exchange_credentials_skipped"] += 1
            continue
        aad = build_credential_aad(
            tenant_id=str(cred.tenant_id),
            user_id=str(cred.user_id),
            credential_id=str(cred.id),
        )
        rotated_env = await cipher.rewrap_envelope_dek(
            env_obj, aad=aad, target_key_id=target_key_id
        )
        if not dry_run:
            cred.encrypted_envelope = rotated_env.model_dump()
        stats["exchange_credentials_rotated"] += 1

    # 3. users.totp_secret_encrypted (2FA TOTP 密钥)
    users = (
        await session.scalars(select(User).where(User.totp_secret_encrypted.is_not(None)))
    ).all()
    for usr in users:
        raw_totp = usr.totp_secret_encrypted
        if not isinstance(raw_totp, dict) or not raw_totp:
            stats["users_totp_skipped"] += 1
            continue
        totp_env = EncryptedEnvelope.model_validate(raw_totp)
        if totp_env.key_id == target_key_id:
            stats["users_totp_skipped"] += 1
            continue
        aad = build_credential_aad(
            tenant_id=str(usr.tenant_id),
            user_id=str(usr.id),
            credential_id="totp-2fa",
        )
        rotated_totp = await cipher.rewrap_envelope_dek(
            totp_env, aad=aad, target_key_id=target_key_id
        )
        if not dry_run:
            usr.totp_secret_encrypted = rotated_totp.model_dump()
        stats["users_totp_rotated"] += 1

    if not dry_run:
        await session.flush()

    logger.info(
        "master_key_rotation_completed",
        target_key_id=target_key_id,
        dry_run=dry_run,
        **stats,
    )
    return stats


async def _async_main(argv: list[str] | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description="AlphaLynx 主密钥 (KEK) 轮换与 DEK 重加密工具")
    parser.add_argument("--target-key-id", required=True, help="目标活跃主密钥版本 ID（如 v2）")
    parser.add_argument("--dry-run", action="store_true", help="仅预检可解密与计数，不写回数据库")
    parser.add_argument("--database-url", default=None, help="覆盖数据库管理员连接串")
    parser.add_argument("--keyring-json", default=None, help="JSON 格式密钥环 {key_id: b64_key}")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(service_name="alphalynx-kms-rotate", log_level=settings.log_level)

    keyring_raw = args.keyring_json or os.environ.get("ALPHALYNX_KMS_KEYRING_JSON", "")
    provider: MasterKeyProvider
    if keyring_raw.strip():
        provider = MultiVersionMasterKeyProvider.from_json(
            keyring_raw, current_key_id=args.target_key_id
        )
    else:
        provider = build_master_key_provider(settings)

    cipher = EnvelopeCipher(provider)
    db_url = args.database_url or settings.database_admin_url
    engine = create_async_db_engine(db_url)
    sf = create_session_factory(engine)
    try:
        async with sf() as session, session.begin():
            stats = await rotate_all_deks(
                session,
                cipher,
                target_key_id=args.target_key_id,
                dry_run=bool(args.dry_run),
            )
        return stats
    finally:
        await engine.dispose()


if __name__ == "__main__":
    result = asyncio.run(_async_main(sys.argv[1:]))
    print(json.dumps(result, ensure_ascii=False, indent=2))
