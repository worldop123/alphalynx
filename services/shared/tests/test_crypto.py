"""tests/test_crypto.py — AES-256-GCM 信封加密与 KMS 提供方测试。"""

import base64
import os
from pathlib import Path

import httpx
import pytest
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    EnvelopeDecryptionError,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import (
    EnvMasterKeyProvider,
    LocalFileMasterKeyProvider,
    MasterKeyError,
    VaultMasterKeyProvider,
)


def _random_b64_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


async def test_envelope_encrypt_decrypt_roundtrip() -> None:
    provider = EnvMasterKeyProvider(_random_b64_key(), key_id="v1")
    cipher = EnvelopeCipher(provider)
    aad = build_credential_aad(
        tenant_id="t-1",
        user_id="u-1",
        credential_id="c-1",
    )
    payload = ExchangeSecretPayload(
        api_key="okx_live_key_abcdef1234",
        api_secret="super_secret_value_xyz",
        passphrase="my_passphrase",
    )

    # 验证内存对象 repr/str 不包含明文 Secret
    assert "super_secret_value_xyz" not in repr(payload)
    assert "my_passphrase" not in str(payload)

    envelope = await cipher.encrypt_secret(payload, aad=aad)
    serialized = envelope.model_dump_json()
    assert "super_secret_value_xyz" not in serialized
    assert "okx_live_key_abcdef1234" not in serialized
    assert "my_passphrase" not in serialized

    decrypted = await cipher.decrypt_secret(envelope, aad=aad)
    assert decrypted == payload


async def test_envelope_rejects_wrong_aad_and_wrong_kek() -> None:
    provider1 = EnvMasterKeyProvider(_random_b64_key(), key_id="v1")
    provider2 = EnvMasterKeyProvider(_random_b64_key(), key_id="v1")
    cipher1 = EnvelopeCipher(provider1)
    cipher2 = EnvelopeCipher(provider2)

    aad1 = build_credential_aad(tenant_id="t-1", user_id="u-1", credential_id="c-1")
    aad_other_tenant = build_credential_aad(tenant_id="t-2", user_id="u-1", credential_id="c-1")

    envelope = await cipher1.encrypt_secret(
        ExchangeSecretPayload(api_key="k12345678", api_secret="s12345678"),
        aad=aad1,
    )

    with pytest.raises(EnvelopeDecryptionError):
        await cipher1.decrypt_secret(envelope, aad=aad_other_tenant)

    with pytest.raises(EnvelopeDecryptionError):
        await cipher2.decrypt_secret(envelope, aad=aad1)


async def test_local_file_master_key_provider(tmp_path: Path) -> None:
    key_file = tmp_path / "secrets" / "dev_master.key"
    provider = LocalFileMasterKeyProvider(key_file, key_id="dev-v1", auto_create=True)
    key_id, key1 = await provider.get_master_key()
    assert key_id == "dev-v1"
    assert len(key1) == 32
    assert key_file.exists()

    # 第二次读取应返回同一把密钥
    _, key2 = await provider.get_master_key()
    assert key1 == key2


async def test_vault_master_key_provider_with_mock_transport() -> None:
    key_b64 = _random_b64_key()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Vault-Token"] == "vault-token-123"
        assert request.url.path == "/v1/secret/data/alphalynx/master_key"
        return httpx.Response(200, json={"data": {"data": {"v1": key_b64}}})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = VaultMasterKeyProvider(
            vault_addr="https://vault.internal:8200",
            vault_token="vault-token-123",
            key_path="secret/data/alphalynx/master_key",
            key_id="v1",
            http_client=client,
        )
        key_id, key_bytes = await provider.get_master_key()
        assert key_id == "v1"
        assert key_bytes == base64.b64decode(key_b64)


def test_invalid_master_key_rejected() -> None:
    with pytest.raises(MasterKeyError):
        EnvMasterKeyProvider(base64.b64encode(b"short").decode("ascii"))


def test_mask_and_fingerprint() -> None:
    assert mask_api_key("1234567890abcdef") == "1234****cdef"
    assert mask_api_key("short") == "*****"

    fp1 = compute_key_fingerprint(
        exchange="okx", environment="live", api_key="abc123", pepper="pepper-secret"
    )
    fp2 = compute_key_fingerprint(
        exchange="OKX", environment="LIVE", api_key="abc123", pepper="pepper-secret"
    )
    fp3 = compute_key_fingerprint(
        exchange="binance", environment="live", api_key="abc123", pepper="pepper-secret"
    )
    assert fp1 == fp2
    assert fp1 != fp3
