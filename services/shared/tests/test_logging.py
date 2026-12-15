"""tests/test_logging.py — 结构化 JSON 日志与敏感信息零明文脱敏测试。"""

import io
import json

from alphalynx_shared.logging import (
    REDACTED_PLACEHOLDER,
    bind_log_context,
    configure_logging,
    get_logger,
)


def test_structured_json_logging_includes_trace_and_redacts_secrets() -> None:
    buffer = io.StringIO()
    configure_logging(service_name="test-service", log_level="INFO", stream=buffer)
    logger = get_logger("tests.logging")

    secret_key = "ak_live_super_secret_123456"
    secret_val = "sk_live_never_appear_987654"
    passphrase_val = "my_pass_phrase_000"

    with bind_log_context(trace_id="trace-123", user_id="user-456", bot_id="bot-789"):
        logger.info(
            "bind_exchange_attempt",
            api_key=secret_key,
            nested={"api_secret": secret_val, "passphrase": passphrase_val, "safe": "okx"},
            message=f"error connecting with api_key={secret_key} Bearer abc.def.ghi",
        )

    raw_output = buffer.getvalue().strip()
    assert secret_key not in raw_output
    assert secret_val not in raw_output
    assert passphrase_val not in raw_output
    assert "abc.def.ghi" not in raw_output

    parsed = json.loads(raw_output)
    assert parsed["service"] == "test-service"
    assert parsed["trace_id"] == "trace-123"
    assert parsed["user_id"] == "user-456"
    assert parsed["bot_id"] == "bot-789"
    assert parsed["api_key"] == REDACTED_PLACEHOLDER
    assert parsed["nested"]["api_secret"] == REDACTED_PLACEHOLDER
    assert parsed["nested"]["passphrase"] == REDACTED_PLACEHOLDER
    assert parsed["nested"]["safe"] == "okx"
