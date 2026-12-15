"""仅限 engine 交易引擎服务使用的交易所凭证信封解密器。"""

from typing import TYPE_CHECKING

from alphalynx_shared.crypto.envelope import (
    EncryptedAccountSecrets,
    EncryptedFieldBlob,
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.exceptions import AuthorizationError

if TYPE_CHECKING:
    from alphalynx_shared.db.models import ExchangeAccount


_ALLOWED_DECRYPT_SERVICES = frozenset({"engine", "alphalynx-engine"})


class EngineAccountDecryptor:
    """受严格服务边界约束的账户凭证解密器（api 服务禁止调用）。"""

    def __init__(
        self,
        cipher: EnvelopeCipher,
        *,
        service_name: str = "engine",
    ) -> None:
        if service_name.strip().lower() not in _ALLOWED_DECRYPT_SERVICES:
            raise AuthorizationError(
                f"安全策略禁止 {service_name} 服务解密交易所凭证，仅允许 engine 服务解密"
            )
        self._cipher = cipher
        self._service_name = service_name

    async def decrypt_account(self, account: "ExchangeAccount") -> ExchangeSecretPayload:
        """从 ExchangeAccount ORM 记录中解密 API Key / Secret / Passphrase。"""
        encrypted_passphrase = (
            EncryptedFieldBlob(
                nonce_b64=str(account.encrypted_passphrase["nonce_b64"]),
                ciphertext_b64=str(account.encrypted_passphrase["ciphertext_b64"]),
            )
            if account.encrypted_passphrase is not None
            else None
        )
        secrets = EncryptedAccountSecrets(
            version=1,
            key_id=account.key_id,
            dek_nonce_b64=account.dek_nonce_b64,
            encrypted_dek_b64=account.encrypted_dek_b64,
            encrypted_key=EncryptedFieldBlob(
                nonce_b64=str(account.encrypted_key["nonce_b64"]),
                ciphertext_b64=str(account.encrypted_key["ciphertext_b64"]),
            ),
            encrypted_secret=EncryptedFieldBlob(
                nonce_b64=str(account.encrypted_secret["nonce_b64"]),
                ciphertext_b64=str(account.encrypted_secret["ciphertext_b64"]),
            ),
            encrypted_passphrase=encrypted_passphrase,
        )
        aad = build_credential_aad(
            tenant_id=str(account.tenant_id),
            user_id=str(account.user_id),
            credential_id=str(account.id),
        )
        return await self._cipher.decrypt_account_fields(secrets, aad=aad)
