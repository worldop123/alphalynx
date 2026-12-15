"""Generate a clean .env template with random cryptographic keys for local Docker Compose setup."""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def generate_env(output_path: Path | None = None) -> Path:
    target = output_path or (ROOT / ".env")
    example = ROOT / ".env.example"
    content = example.read_text(encoding="utf-8") if example.exists() else ""

    master_key_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    pepper = secrets.token_hex(32)
    jwt_secret = secrets.token_urlsafe(48)
    hmac_secret = secrets.token_urlsafe(32)
    cent_api_key = secrets.token_hex(24)

    replacements = {
        "ALPHALYNX_KMS_MASTER_KEY_B64=": f"ALPHALYNX_KMS_MASTER_KEY_B64={master_key_b64}",
        "ALPHALYNX_KEY_FINGERPRINT_PEPPER=": f"ALPHALYNX_KEY_FINGERPRINT_PEPPER={pepper}",
        "ALPHALYNX_JWT_SECRET_KEY=": f"ALPHALYNX_JWT_SECRET_KEY={jwt_secret}",
        "ALPHALYNX_CENTRIFUGO_TOKEN_HMAC_SECRET=": f"ALPHALYNX_CENTRIFUGO_TOKEN_HMAC_SECRET={hmac_secret}",
        "ALPHALYNX_CENTRIFUGO_API_KEY=": f"ALPHALYNX_CENTRIFUGO_API_KEY={cent_api_key}",
    }

    lines = []
    for line in content.splitlines():
        replaced = False
        for prefix, new_line in replacements.items():
            if line.startswith(prefix) and len(line) == len(prefix):
                lines.append(new_line)
                replaced = True
                break
        if not replaced:
            lines.append(line)

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    out = generate_env()
    print(f"Generated sanitized configuration at {out}")
