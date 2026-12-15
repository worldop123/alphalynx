"""AES-256-GCM 信封加密与主密钥（KMS / Vault）管理模块。"""

from alphalynx_shared.crypto.envelope import (
    EncryptedAccountSecrets,
    EncryptedEnvelope,
    EncryptedFieldBlob,
    EnvelopeCipher,
    ExchangeSecretPayload,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import (
    EnvMasterKeyProvider,
    LocalFileMasterKeyProvider,
    MasterKeyProvider,
    VaultMasterKeyProvider,
    build_master_key_provider,
)

__all__ = [
    "EncryptedAccountSecrets",
    "EncryptedEnvelope",
    "EncryptedFieldBlob",
    "EnvMasterKeyProvider",
    "EnvelopeCipher",
    "ExchangeSecretPayload",
    "LocalFileMasterKeyProvider",
    "MasterKeyProvider",
    "VaultMasterKeyProvider",
    "build_master_key_provider",
    "compute_key_fingerprint",
    "mask_api_key",
]
