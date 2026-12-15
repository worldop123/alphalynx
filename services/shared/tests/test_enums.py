"""tests/test_enums.py — 交易模式与风控参数规范校验测试。"""

from decimal import Decimal

import pytest
from alphalynx_shared.config import Settings
from alphalynx_shared.enums import TRADING_MODE_PRESETS, TradingMode


def test_trading_mode_presets_match_spec() -> None:
    assert TRADING_MODE_PRESETS[TradingMode.CONSERVATIVE].max_leverage == Decimal("1")
    assert TRADING_MODE_PRESETS[TradingMode.CONSERVATIVE].risk_per_trade_pct == Decimal("1")
    assert TRADING_MODE_PRESETS[TradingMode.CONSERVATIVE].daily_loss_limit_pct == Decimal("2")
    assert TRADING_MODE_PRESETS[TradingMode.CONSERVATIVE].max_drawdown_limit_pct == Decimal("8")

    assert TRADING_MODE_PRESETS[TradingMode.STEADY].max_leverage == Decimal("3")
    assert TRADING_MODE_PRESETS[TradingMode.STEADY].risk_per_trade_pct == Decimal("1.5")
    assert TRADING_MODE_PRESETS[TradingMode.STEADY].daily_loss_limit_pct == Decimal("3")
    assert TRADING_MODE_PRESETS[TradingMode.STEADY].max_drawdown_limit_pct == Decimal("12")

    assert TRADING_MODE_PRESETS[TradingMode.BALANCED].max_leverage == Decimal("5")
    assert TRADING_MODE_PRESETS[TradingMode.BALANCED].risk_per_trade_pct == Decimal("2")
    assert TRADING_MODE_PRESETS[TradingMode.BALANCED].daily_loss_limit_pct == Decimal("5")
    assert TRADING_MODE_PRESETS[TradingMode.BALANCED].max_drawdown_limit_pct == Decimal("18")

    assert TRADING_MODE_PRESETS[TradingMode.AGGRESSIVE].max_leverage == Decimal("10")
    assert TRADING_MODE_PRESETS[TradingMode.AGGRESSIVE].risk_per_trade_pct == Decimal("3")
    assert TRADING_MODE_PRESETS[TradingMode.AGGRESSIVE].daily_loss_limit_pct == Decimal("8")
    assert TRADING_MODE_PRESETS[TradingMode.AGGRESSIVE].max_drawdown_limit_pct == Decimal("25")

    extreme = TRADING_MODE_PRESETS[TradingMode.EXTREME]
    assert extreme.max_leverage == Decimal("20")
    assert extreme.risk_per_trade_pct == Decimal("5")
    assert extreme.daily_loss_limit_pct == Decimal("15")
    assert extreme.max_drawdown_limit_pct == Decimal("40")
    assert extreme.enabled_by_default is False
    assert extreme.max_equity_usdt == Decimal("200")
    assert extreme.requires_risk_disclosure is True

    for spec in TRADING_MODE_PRESETS.values():
        assert spec.circuit_breakers_mandatory is True


def test_production_forbids_local_key_file() -> None:
    with pytest.raises(ValueError, match="local_file"):
        Settings(env="production", kms_provider="local_file")
