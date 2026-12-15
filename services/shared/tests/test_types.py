"""tests/test_types.py — Decimal 精度与 UTC 时间工具测试。"""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from alphalynx_shared.types import (
    FloatForbiddenError,
    ensure_utc,
    from_utc_ms,
    pct_to_ratio,
    quantize_decimal,
    to_decimal,
    to_utc_ms,
    utc_now,
)


def test_to_decimal_accepts_safe_types() -> None:
    assert to_decimal("123.4567890123456789") == Decimal("123.4567890123456789")
    assert to_decimal(42) == Decimal("42")
    assert to_decimal(Decimal("0.0001")) == Decimal("0.0001")


def test_to_decimal_rejects_float_and_bool() -> None:
    with pytest.raises(FloatForbiddenError):
        to_decimal(1.23)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        to_decimal(True)


def test_to_decimal_rejects_non_finite() -> None:
    with pytest.raises(ValueError):
        to_decimal("NaN")
    with pytest.raises(ValueError):
        to_decimal("Infinity")


def test_quantize_decimal_rounds_down() -> None:
    assert quantize_decimal("1.23999", Decimal("0.01")) == Decimal("1.23")
    assert pct_to_ratio("1.5") == Decimal("0.01500000")


def test_utc_helpers_enforce_timezone_aware() -> None:
    now = utc_now()
    assert now.tzinfo == UTC

    naive = datetime(2026, 12, 13, 12, 0, 0)
    with pytest.raises(ValueError):
        ensure_utc(naive)

    shanghai = timezone(timedelta(hours=8))
    dt_shanghai = datetime(2026, 12, 13, 20, 0, 0, tzinfo=shanghai)
    converted = ensure_utc(dt_shanghai)
    assert converted.tzinfo == UTC
    assert converted.hour == 12

    ms = to_utc_ms(converted)
    assert from_utc_ms(ms) == converted
