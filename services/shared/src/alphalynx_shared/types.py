"""高精度 Decimal 数值处理与 UTC 时间规范工具。

工程铁律：
1. 所有涉及金额、价格、数量、手续费、保证金与风控阈值的计算均禁止使用 float。
2. 所有时间均以 timezone-aware UTC 存储与流转。
"""

from datetime import UTC, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")

# 默认资金/数量精度（18 位小数，匹配 Numeric(36, 18)）
DEFAULT_QUANTIZE_EXP = Decimal("0.000000000000000001")


class FloatForbiddenError(TypeError):
    """在高精度金融计算路径中传入 float 时抛出的异常。"""


def to_decimal(value: Decimal | int | str, *, allow_none: bool = False) -> Decimal:
    """将安全类型（Decimal / int / str）转换为高精度 Decimal，严禁直接传入 float。

    Args:
        value: 输入数值，只允许 Decimal、int 或十进制字符串。
        allow_none: 保留参数占位，内部显式禁止 None 以确保类型安全。

    Raises:
        FloatForbiddenError: 当传入 float 类型时立即抛出。
        ValueError: 当字符串无法解析或数值为 NaN / Infinity 时抛出。
    """
    _ = allow_none
    if isinstance(value, float):
        raise FloatForbiddenError("金融计算严禁使用 float，请传入 Decimal、int 或十进制字符串")
    if isinstance(value, bool):
        raise TypeError("不允许将 bool 隐式转换为 Decimal")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"无法将输入解析为有效 Decimal: {value!r}") from exc
    else:
        raise TypeError(f"不支持转换为 Decimal 的类型: {type(value).__name__}")

    if not result.is_finite():
        raise ValueError(f"Decimal 数值必须为有限实数，收到: {result!r}")
    return result


def quantize_decimal(
    value: Decimal | int | str,
    step: Decimal | str = DEFAULT_QUANTIZE_EXP,
    *,
    rounding: str = ROUND_DOWN,
) -> Decimal:
    """按指定精度步长对 Decimal 进行量化裁剪（默认向下取整以防止下单超额）。"""
    dec_value = to_decimal(value)
    dec_step = to_decimal(step)
    if dec_step <= ZERO:
        raise ValueError("量化步长 step 必须大于 0")
    return dec_value.quantize(dec_step, rounding=rounding)


def pct_to_ratio(pct: Decimal | int | str) -> Decimal:
    """将百分比数值（如 1.5 表示 1.5%）转换为小数比率（0.015）。"""
    return (to_decimal(pct) / HUNDRED).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


def utc_now() -> datetime:
    """返回当前 timezone-aware UTC 时间。"""
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    """校验并转换 datetime 为 timezone-aware UTC 时间。

    若传入 naive datetime（无时区信息），则直接拒绝以防止隐式本地时区污染。
    """
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("禁止使用无时区信息的 naive datetime，所有时间必须显式包含时区")
    return dt.astimezone(UTC)


def to_utc_ms(dt: datetime) -> int:
    """将 timezone-aware datetime 转换为 UTC 毫秒时间戳。"""
    utc_dt = ensure_utc(dt)
    return int(utc_dt.timestamp() * 1000)


def from_utc_ms(timestamp_ms: int) -> datetime:
    """将 UTC 毫秒时间戳转换为 timezone-aware UTC datetime。"""
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
