"""Push local master_key.b64 into local HashiCorp Vault KV v2 on startup."""

import os
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
VAULT_ADDR = os.getenv("ALPHALYNX_VAULT_ADDR", "http://127.0.0.1:8200").rstrip("/")
VAULT_TOKEN = (ROOT / "deploy" / "secrets" / "vault_token.txt").read_text(encoding="utf-8").strip()
MASTER_KEY_B64 = (ROOT / "deploy" / "secrets" / "master_key.b64").read_text(encoding="utf-8").strip()


def main() -> None:
    url = f"{VAULT_ADDR}/v1/secret/data/alphalynx/master_key"
    headers = {"X-Vault-Token": VAULT_TOKEN}
    for _ in range(30):
        try:
            r = httpx.post(
                url,
                headers=headers,
                json={"data": {"v1": MASTER_KEY_B64, "master_key_b64": MASTER_KEY_B64}},
                trust_env=False,
                timeout=3.0,
            )
            if r.status_code in (200, 204):
                print("Vault master_key initialized at secret/data/alphalynx/master_key")
                return
        except Exception:
            pass
        time.sleep(1.0)
    raise RuntimeError("Failed to initialize Vault master_key")


if __name__ == "__main__":
    main()
