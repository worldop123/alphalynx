"""智能自适应 K 线周期决策模块（Smart Adaptive Timeframe Resolver）。

根据策略类型（高频网格/均值回归/趋势/AI MoE/宏观定投）、交易模式与实时 1h 波动率/趋势结构，
动态选择最匹配的 K 线周期，抑制高波动期小周期毛刺误触与低波期大周期踏空。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

SUPPORTED_TIMEFRAMES: frozenset[str] = frozenset(
    {"smart", "auto", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
)

_HIGH_FREQ_STRATEGIES: frozenset[str] = frozenset(
    {
        "spot_grid",
        "futures_grid",
        "grid_neutral",
        "market_making",
        "weekend_low_vol_grid",
        "mean_reversion",
        "rsi_reversion",
        "liquidation_reversal",
        "smart_liquidation_hunter",
        "pairs_trading",
        "funding_arbitrage",
        "basis_arbitrage",
        "cross_exchange_arbitrage",
        "cross_exchange_funding",
        "cross_exchange_spread_v2",
        "triangular_arb_scanner",
    }
)

_MACRO_STRATEGIES: frozenset[str] = frozenset(
    {
        "smart_dca",
        "rebalance",
        "earn_sweeper",
        "basis_rollover",
        "option_wheel",
        "covered_call",
        "cash_secured_put",
        "option_iron_condor",
        "option_volatility_arb",
        "short_strangle_hedged",
        "dual_investment_picker",
    }
)


def _compute_1h_regime_metrics(bars_1h: Sequence[Any] | None) -> tuple[float, float, float]:
    """提取纯因果 1h ATR%、短长波动扩张比与趋势净方向比。"""
    if not bars_1h or len(bars_1h) < 16:
        return 0.008, 1.0, 0.5
    closes = [float(getattr(b, "close", 0) or 0) for b in bars_1h]
    highs = [float(getattr(b, "high", 0) or 0) for b in bars_1h]
    lows = [float(getattr(b, "low", 0) or 0) for b in bars_1h]
    if any(c <= 0 for c in closes):
        return 0.008, 1.0, 0.5

    trs: list[float] = []
    rets: list[float] = []
    for i in range(1, len(closes)):
        c_prev = closes[i - 1]
        tr = max(highs[i] - lows[i], abs(highs[i] - c_prev), abs(lows[i] - c_prev))
        trs.append(tr / c_prev)
        rets.append((closes[i] / c_prev) - 1.0)

    atr_pct = sum(trs[-14:]) / min(14, len(trs))
    recent_std = _std(rets[-6:]) if len(rets) >= 6 else 0.005
    base_std = max(_std(rets[-24:]), 0.0015) if len(rets) >= 12 else 0.005
    vol_expansion = recent_std / base_std

    # 20 根内净位移效率：越大越顺畅趋势，越小越双向锯齿震荡
    win = closes[-20:] if len(closes) >= 20 else closes
    net_move = abs(win[-1] - win[0])
    path_sum = sum(abs(win[i] - win[i - 1]) for i in range(1, len(win)))
    efficiency = (net_move / path_sum) if path_sum > 1e-12 else 0.5
    return atr_pct, vol_expansion, efficiency


def _std(vals: Sequence[float]) -> float:
    n = len(vals)
    if n < 2:
        return 0.0
    m = sum(vals) / n
    var = sum((v - m) ** 2 for v in vals) / (n - 1)
    return math.sqrt(max(0.0, var))


def resolve_smart_timeframe(
    strategy_code: str,
    bars_1h: Sequence[Any] | None = None,
    *,
    trading_mode: str = "steady",
) -> tuple[str, str]:
    """智能周期路由器：基于策略流派、交易模式与实时 1h 波动/震荡度返回 (resolved_tf, reason)。"""
    code = (strategy_code or "").strip().lower()
    mode = (trading_mode or "steady").strip().lower()
    atr_pct, vol_exp, efficiency = _compute_1h_regime_metrics(bars_1h)

    if code in _MACRO_STRATEGIES:
        if code == "smart_dca":
            return "4h" if atr_pct < 0.015 else "1h", f"宏观定投自适应(1h波幅={atr_pct*100:.2f}%)"
        return "4h" if atr_pct < 0.012 else "1h", f"配置/期权稳态周期(1h波幅={atr_pct*100:.2f}%)"

    if code in _HIGH_FREQ_STRATEGIES:
        if atr_pct >= 0.018 or vol_exp >= 1.55:
            return "30m", f"高波动防毛刺放大至 30m(ATR%={atr_pct*100:.2f}%, 扩张={vol_exp:.2f}x)"
        return "15m", f"震荡/套利高频捕捉 15m(ATR%={atr_pct*100:.2f}%)"

    # AI / MoE / 趋势动量流派
    if atr_pct >= 0.022 or (vol_exp >= 1.45 and efficiency < 0.25):
        return "4h", f"剧烈震荡降噪升级 4h(ATR%={atr_pct*100:.2f}%, 效率={efficiency:.2f})"
    if mode in {"aggressive", "extreme", "ai_managed"} and (efficiency >= 0.25 or atr_pct <= 0.018):
        return "15m", f"智能自适应敏捷周期 15m(ATR%={atr_pct*100:.2f}%, 效率={efficiency:.2f})"
    return "1h", f"趋势/AI 主周期 1h(ATR%={atr_pct*100:.2f}%, 效率={efficiency:.2f})"


def resolve_configured_timeframe(
    raw_timeframe: Any,
    strategy_code: str,
    bars_1h: Sequence[Any] | None = None,
    *,
    trading_mode: str = "steady",
) -> tuple[str, str, bool]:
    """解析策略配置中的 timeframe，返回 (effective_tf, reason, is_smart)。"""
    raw = str(raw_timeframe or "smart").strip().lower()
    if raw in {"", "smart", "auto"}:
        tf, reason = resolve_smart_timeframe(strategy_code, bars_1h, trading_mode=trading_mode)
        return tf, reason, True
    if raw in SUPPORTED_TIMEFRAMES:
        return raw, f"固定配置周期 {raw}", False
    return "1h", f"未知周期 {raw} 回退 1h", False
