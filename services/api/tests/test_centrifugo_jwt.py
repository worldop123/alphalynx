"""tests/test_centrifugo_jwt.py — Centrifugo JWT 签发与校验测试。"""

import uuid

from alphalynx_api.auth import verify_hs256_jwt
from alphalynx_shared.centrifugo import CentrifugoTokenService


def test_centrifugo_connection_and_subscription_tokens() -> None:
    secret = "test_centrifugo_hmac_secret_32_bytes_long"
    svc = CentrifugoTokenService(secret, ttl_seconds=600)
    uid = str(uuid.uuid4())
    tid = str(uuid.uuid4())

    conn_token = svc.issue_connection_token(user_id=uid, tenant_id=tid)
    decoded_conn = verify_hs256_jwt(conn_token, secret)
    assert decoded_conn["sub"] == uid
    assert decoded_conn["info"] == {"tenant_id": tid}

    sub_token = svc.issue_subscription_token(user_id=uid, channel=f"user:{uid}")
    decoded_sub = verify_hs256_jwt(sub_token, secret)
    assert decoded_sub["sub"] == uid
    assert decoded_sub["channel"] == f"user:{uid}"
