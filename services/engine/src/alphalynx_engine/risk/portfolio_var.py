"""跨账户 / 资金仓 / 策略的实时组合级风控：敞口、集中度、相关性矩阵、VaR/CVaR 与联动降仓。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import HUNDRED, ONE, ZERO, utc_now


@dataclass(frozen=True, slots=True)
class PortfolioPositionInput:
    """单笔汇总持仓输入（可跨账户、跨资金仓、跨策略）。"""

    account_id: str
    exchange: str
    symbol: str
    signed_quantity: Decimal  # >0 多头，<0 空头
    mark_price: Decimal
    vault_id: str | None = None
    strategy_key: str | None = None
    leverage: Decimal = ONE
    liquidation_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class PortfolioRiskThresholds:
    """组合级联动降仓风控阈值。"""

    max_var_99_pct_of_equity: Decimal = Decimal("15")
    max_symbol_concentration_pct: Decimal = Decimal("45")
    max_avg_correlation: Decimal = Decimal("0.80")
    max_portfolio_leverage: Decimal = Decimal("5")


@dataclass(frozen=True, slots=True)
class PortfolioRiskReport:
    """全平台个人组合风险敞口、相关性与 VaR / CVaR 诊断报告（全 Decimal）。"""

    total_equity_usdt: Decimal
    gross_exposure_usdt: Decimal
    net_exposure_usdt: Decimal
    portfolio_leverage: Decimal
    symbol_concentration_pct: dict[str, Decimal]
    max_symbol_concentration_pct: Decimal
    exchange_exposure_usdt: dict[str, Decimal]
    correlation_matrix: dict[str, dict[str, Decimal]]
    avg_pairwise_correlation: Decimal
    var_95_usdt: Decimal
    var_99_usdt: Decimal
    cvar_95_usdt: Decimal
    cvar_99_usdt: Decimal
    var_99_pct_of_equity: Decimal
    worst_historical_loss_usdt: Decimal
    deleverage_triggered: bool
    recommended_scale_factor: Decimal  # (0, 1]，触发降仓时 < 1
    alerts: list[str] = field(default_factory=list)
    computed_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_equity_usdt": format(self.total_equity_usdt, "f"),
            "gross_exposure_usdt": format(self.gross_exposure_usdt, "f"),
            "net_exposure_usdt": format(self.net_exposure_usdt, "f"),
            "portfolio_leverage": format(self.portfolio_leverage, "f"),
            "symbol_concentration_pct": {
                k: format(v, "f") for k, v in self.symbol_concentration_pct.items()
            },
            "max_symbol_concentration_pct": format(self.max_symbol_concentration_pct, "f"),
            "exchange_exposure_usdt": {
                k: format(v, "f") for k, v in self.exchange_exposure_usdt.items()
            },
            "correlation_matrix": {
                s1: {s2: format(c, "f") for s2, c in row.items()}
                for s1, row in self.correlation_matrix.items()
            },
            "avg_pairwise_correlation": format(self.avg_pairwise_correlation, "f"),
            "var_95_usdt": format(self.var_95_usdt, "f"),
            "var_99_usdt": format(self.var_99_usdt, "f"),
            "cvar_95_usdt": format(self.cvar_95_usdt, "f"),
            "cvar_99_usdt": format(self.cvar_99_usdt, "f"),
            "var_99_pct_of_equity": format(self.var_99_pct_of_equity, "f"),
            "worst_historical_loss_usdt": format(self.worst_historical_loss_usdt, "f"),
            "deleverage_triggered": self.deleverage_triggered,
            "recommended_scale_factor": format(self.recommended_scale_factor, "f"),
            "alerts": list(self.alerts),
            "computed_at": self.computed_at.isoformat(),
        }


def _compute_pearson_corr(xs: list[Decimal], ys: list[Decimal]) -> Decimal:
    n = min(len(xs), len(ys))
    if n < 2:
        return ZERO
    x_s = xs[-n:]
    y_s = ys[-n:]
    n_dec = Decimal(n)
    mx = sum(x_s, ZERO) / n_dec
    my = sum(y_s, ZERO) / n_dec
    cov = sum(((x - mx) * (y - my) for x, y in zip(x_s, y_s, strict=True)), ZERO)
    vx = sum(((x - mx) ** 2 for x in x_s), ZERO)
    vy = sum(((y - my) ** 2 for y in y_s), ZERO)
    denom = (vx * vy).sqrt() if vx > ZERO and vy > ZERO else ZERO
    if denom <= ZERO:
        return ZERO
    corr = cov / denom
    return max(-ONE, min(ONE, corr)).quantize(Decimal("0.0001"))


class PortfolioVarEngine:
    """历史模拟法组合 VaR / CVaR、跨所集中度与相关性矩阵联动降仓引擎。"""

    def evaluate(
        self,
        *,
        total_equity_usdt: Decimal,
        positions: list[PortfolioPositionInput],
        historical_returns_by_symbol: dict[str, list[Decimal]],
        thresholds: PortfolioRiskThresholds | None = None,
    ) -> PortfolioRiskReport:
        cfg = thresholds or PortfolioRiskThresholds()
        gross = ZERO
        net = ZERO
        sym_abs_notionals: dict[str, Decimal] = {}
        sym_signed_notionals: dict[str, Decimal] = {}
        ex_abs_notionals: dict[str, Decimal] = {}

        for p in positions:
            signed_notional = p.signed_quantity * p.mark_price
            abs_notional = abs(signed_notional)
            gross += abs_notional
            net += signed_notional
            sym_abs_notionals[p.symbol] = sym_abs_notionals.get(p.symbol, ZERO) + abs_notional
            sym_signed_notionals[p.symbol] = (
                sym_signed_notionals.get(p.symbol, ZERO) + signed_notional
            )
            ex_key = p.exchange.lower()
            ex_abs_notionals[ex_key] = ex_abs_notionals.get(ex_key, ZERO) + abs_notional

        port_lev = (
            (gross / total_equity_usdt).quantize(Decimal("0.0001"))
            if total_equity_usdt > ZERO
            else ZERO
        )

        conc_pct: dict[str, Decimal] = {}
        if gross > ZERO:
            for sym, val in sym_abs_notionals.items():
                conc_pct[sym] = ((val / gross) * HUNDRED).quantize(Decimal("0.01"))
        max_conc = max(conc_pct.values(), default=ZERO)

        # 相关性矩阵计算
        active_syms = sorted(sym_abs_notionals.keys())
        corr_matrix: dict[str, dict[str, Decimal]] = {}
        off_diag: list[Decimal] = []
        for s1 in active_syms:
            corr_matrix[s1] = {}
            r1 = historical_returns_by_symbol.get(s1, [])
            for s2 in active_syms:
                if s1 == s2:
                    corr_matrix[s1][s2] = ONE
                else:
                    c = _compute_pearson_corr(r1, historical_returns_by_symbol.get(s2, []))
                    corr_matrix[s1][s2] = c
                    if s1 < s2:
                        off_diag.append(abs(c))

        avg_corr = (
            (sum(off_diag, ZERO) / Decimal(len(off_diag))).quantize(Decimal("0.0001"))
            if off_diag
            else ZERO
        )

        # 历史模拟组合盈亏分布（用于计算 VaR 95%/99% 与 CVaR）
        min_len = min(
            (len(historical_returns_by_symbol.get(s, [])) for s in active_syms),
            default=0,
        )
        losses: list[Decimal] = []
        if min_len > 0 and active_syms:
            for t in range(-min_len, 0):
                pnl_t = ZERO
                for sym in active_syms:
                    rets = historical_returns_by_symbol[sym]
                    pnl_t += sym_signed_notionals[sym] * rets[t]
                loss_t = max(ZERO, -pnl_t)
                losses.append(loss_t)
        elif gross > ZERO:
            # 无历史序列时采用保守 15% 极端波动兜底估计
            losses = [gross * Decimal("0.05"), gross * Decimal("0.10"), gross * Decimal("0.15")]

        if losses:
            sorted_losses = sorted(losses)
            n = len(sorted_losses)
            idx_95 = min(n - 1, max(0, int((Decimal("0.95") * Decimal(n - 1)).to_integral_value())))
            idx_99 = min(n - 1, max(0, int((Decimal("0.99") * Decimal(n - 1)).to_integral_value())))
            var_95 = sorted_losses[idx_95].quantize(Decimal("0.01"))
            var_99 = sorted_losses[idx_99].quantize(Decimal("0.01"))
            tail_95 = sorted_losses[idx_95:]
            tail_99 = sorted_losses[idx_99:]
            cvar_95 = (sum(tail_95, ZERO) / Decimal(len(tail_95))).quantize(Decimal("0.01"))
            cvar_99 = (sum(tail_99, ZERO) / Decimal(len(tail_99))).quantize(Decimal("0.01"))
            worst_loss = sorted_losses[-1].quantize(Decimal("0.01"))
        else:
            var_95 = var_99 = cvar_95 = cvar_99 = worst_loss = ZERO

        var99_eq_pct = (
            ((var_99 / total_equity_usdt) * HUNDRED).quantize(Decimal("0.01"))
            if total_equity_usdt > ZERO
            else ZERO
        )

        # 联动降仓决策
        alerts: list[str] = []
        scale = ONE
        if var99_eq_pct >= cfg.max_var_99_pct_of_equity and var99_eq_pct > ZERO:
            alerts.append(
                f"组合 99% VaR 占净权益比 {var99_eq_pct}% "
                f"超过上限 {cfg.max_var_99_pct_of_equity}%，建议联动降仓"
            )
            scale = min(
                scale, (cfg.max_var_99_pct_of_equity / var99_eq_pct).quantize(Decimal("0.01"))
            )
        if max_conc >= cfg.max_symbol_concentration_pct:
            alerts.append(
                f"单一币种敞口集中度 {max_conc}% 超限（上限 {cfg.max_symbol_concentration_pct}%）"
            )
            scale = min(scale, Decimal("0.70"))
        if avg_corr >= cfg.max_avg_correlation and len(active_syms) >= 2:
            alerts.append(
                f"多币组合平均相关性高达 {avg_corr}"
                f"（≥{cfg.max_avg_correlation}），分散度不足触发降权"
            )
            scale = min(scale, Decimal("0.75"))
        if port_lev > cfg.max_portfolio_leverage:
            alerts.append(
                f"组合总有效杠杆 {port_lev}x 超过全局风控阈值 {cfg.max_portfolio_leverage}x"
            )
            scale = min(scale, (cfg.max_portfolio_leverage / port_lev).quantize(Decimal("0.01")))

        deleverage = bool(alerts)
        scale = max(Decimal("0.10"), min(ONE, scale)).quantize(Decimal("0.01"))

        return PortfolioRiskReport(
            total_equity_usdt=total_equity_usdt.quantize(Decimal("0.01")),
            gross_exposure_usdt=gross.quantize(Decimal("0.01")),
            net_exposure_usdt=net.quantize(Decimal("0.01")),
            portfolio_leverage=port_lev,
            symbol_concentration_pct=conc_pct,
            max_symbol_concentration_pct=max_conc,
            exchange_exposure_usdt={
                k: v.quantize(Decimal("0.01")) for k, v in ex_abs_notionals.items()
            },
            correlation_matrix=corr_matrix,
            avg_pairwise_correlation=avg_corr,
            var_95_usdt=var_95,
            var_99_usdt=var_99,
            cvar_95_usdt=cvar_95,
            cvar_99_usdt=cvar_99,
            var_99_pct_of_equity=var99_eq_pct,
            worst_historical_loss_usdt=worst_loss,
            deleverage_triggered=deleverage,
            recommended_scale_factor=scale if deleverage else ONE,
            alerts=alerts,
        )
