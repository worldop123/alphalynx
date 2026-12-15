"""黑天鹅历史情景与自定义宏观冲击压力测试报告引擎（基于 DataHub 5 大黑天鹅场景包）。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import HUNDRED, ONE, ZERO, utc_now

from alphalynx_engine.risk.portfolio_var import PortfolioPositionInput


@dataclass(frozen=True, slots=True)
class StressScenarioSpec:
    """压力测试冲击情景定义（支持内置历史黑天鹅及用户自定义冲击参数）。"""

    code: str
    title: str
    btc_shock_pct: Decimal
    eth_shock_pct: Decimal
    altcoin_beta: Decimal = Decimal("1.35")
    funding_rate_shock: Decimal = Decimal("-0.0020")
    delisted_symbols: tuple[str, ...] = ()
    summary_zh: str = ""


@dataclass(frozen=True, slots=True)
class StrategyStressBreakdown:
    """单策略 / 单持仓在极端冲击下的预估亏损与强平风险评估。"""

    account_id: str
    strategy_key: str
    symbol: str
    exchange: str
    notional_usdt: Decimal
    applied_shock_pct: Decimal
    estimated_price_pnl_usdt: Decimal
    estimated_funding_cost_usdt: Decimal
    total_estimated_pnl_usdt: Decimal
    would_liquidate: bool
    delisted_wipeout: bool


@dataclass(frozen=True, slots=True)
class StressTestReport:
    """组合黑天鹅/自定义冲击全量压力测试结果。"""

    scenario_code: str
    scenario_title: str
    initial_equity_usdt: Decimal
    estimated_total_pnl_usdt: Decimal
    post_shock_equity_usdt: Decimal
    estimated_drawdown_pct: Decimal
    liquidated_positions_count: int
    survived: bool
    breakdowns: list[StrategyStressBreakdown] = field(default_factory=list)
    recommendations_zh: list[str] = field(default_factory=list)
    evaluated_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_code": self.scenario_code,
            "scenario_title": self.scenario_title,
            "initial_equity_usdt": format(self.initial_equity_usdt, "f"),
            "estimated_total_pnl_usdt": format(self.estimated_total_pnl_usdt, "f"),
            "post_shock_equity_usdt": format(self.post_shock_equity_usdt, "f"),
            "estimated_drawdown_pct": format(self.estimated_drawdown_pct, "f"),
            "liquidated_positions_count": self.liquidated_positions_count,
            "survived": self.survived,
            "breakdowns": [
                {
                    "account_id": b.account_id,
                    "strategy_key": b.strategy_key,
                    "symbol": b.symbol,
                    "exchange": b.exchange,
                    "notional_usdt": format(b.notional_usdt, "f"),
                    "applied_shock_pct": format(b.applied_shock_pct, "f"),
                    "estimated_price_pnl_usdt": format(b.estimated_price_pnl_usdt, "f"),
                    "estimated_funding_cost_usdt": format(b.estimated_funding_cost_usdt, "f"),
                    "total_estimated_pnl_usdt": format(b.total_estimated_pnl_usdt, "f"),
                    "would_liquidate": b.would_liquidate,
                    "delisted_wipeout": b.delisted_wipeout,
                }
                for b in self.breakdowns
            ],
            "recommendations_zh": list(self.recommendations_zh),
            "evaluated_at": self.evaluated_at.isoformat(),
        }


def list_builtin_stress_scenarios() -> list[StressScenarioSpec]:
    """从 DataHub 5 大黑天鹅历史包构建标准化压力测试场景列表。"""
    from alphalynx_engine.datahub.seed_pack import BLACK_SWAN_PACKS

    specs: list[StressScenarioSpec] = []
    for pack in BLACK_SWAN_PACKS:
        specs.append(
            StressScenarioSpec(
                code=str(pack["code"]),
                title=str(pack["title"]),
                btc_shock_pct=Decimal(str(pack["btc_shock_pct"])),
                eth_shock_pct=Decimal(str(pack["eth_shock_pct"])),
                altcoin_beta=Decimal("1.40"),
                funding_rate_shock=Decimal(str(pack["funding_rate_shock"])),
                delisted_symbols=tuple(str(s) for s in (pack.get("delisted_symbols") or [])),
                summary_zh=str(pack.get("summary_zh") or ""),
            )
        )
    return specs


class BlackSwanStressTester:
    """结合真实持仓与运行中机器人模拟 5 大黑天鹅与自定义市场冲击的压力测试引擎。"""

    def run_scenario(
        self,
        *,
        total_equity_usdt: Decimal,
        positions: list[PortfolioPositionInput],
        scenario: StressScenarioSpec,
    ) -> StressTestReport:
        breakdowns: list[StrategyStressBreakdown] = []
        total_pnl = ZERO
        liq_count = 0
        delisted_set = {s.upper() for s in scenario.delisted_symbols}

        for pos in positions:
            base = pos.symbol.split("/")[0].upper()
            is_delisted = pos.symbol.upper() in delisted_set or f"{base}/USDT" in delisted_set
            if is_delisted:
                shock_pct = Decimal("-99.0")
            elif base == "BTC":
                shock_pct = scenario.btc_shock_pct
            elif base == "ETH":
                shock_pct = scenario.eth_shock_pct
            else:
                shock_pct = (scenario.btc_shock_pct * scenario.altcoin_beta).quantize(
                    Decimal("0.01")
                )

            shocked_px = max(ZERO, pos.mark_price * (ONE + shock_pct / HUNDRED))
            price_pnl = ((shocked_px - pos.mark_price) * pos.signed_quantity).quantize(
                Decimal("0.01")
            )
            notional = (abs(pos.signed_quantity) * pos.mark_price).quantize(Decimal("0.01"))
            # 多头在正费率、空头在极负费率（如 -0.35%）时承担额外资金费率冲击支出（连计 3 期）
            funding_cost = ZERO
            if pos.signed_quantity < ZERO and scenario.funding_rate_shock < ZERO:
                funding_cost = -(
                    notional * abs(scenario.funding_rate_shock) * Decimal("3")
                ).quantize(Decimal("0.01"))
            elif pos.signed_quantity > ZERO and scenario.funding_rate_shock > ZERO:
                funding_cost = -(notional * scenario.funding_rate_shock * Decimal("3")).quantize(
                    Decimal("0.01")
                )

            pos_total_pnl = (price_pnl + funding_cost).quantize(Decimal("0.01"))
            total_pnl += pos_total_pnl

            would_liq = False
            if pos.leverage > ONE and pos.liquidation_price is not None:
                if (pos.signed_quantity > ZERO and shocked_px <= pos.liquidation_price) or (
                    pos.signed_quantity < ZERO and shocked_px >= pos.liquidation_price
                ):
                    would_liq = True
            elif pos.leverage > ONE:
                alloc_margin = notional / pos.leverage
                if pos_total_pnl <= -alloc_margin * Decimal("0.90"):
                    would_liq = True

            if would_liq:
                liq_count += 1

            breakdowns.append(
                StrategyStressBreakdown(
                    account_id=pos.account_id,
                    strategy_key=pos.strategy_key or "manual_or_unassigned",
                    symbol=pos.symbol,
                    exchange=pos.exchange,
                    notional_usdt=notional,
                    applied_shock_pct=shock_pct,
                    estimated_price_pnl_usdt=price_pnl,
                    estimated_funding_cost_usdt=funding_cost,
                    total_estimated_pnl_usdt=pos_total_pnl,
                    would_liquidate=would_liq,
                    delisted_wipeout=is_delisted,
                )
            )

        post_equity = max(ZERO, (total_equity_usdt + total_pnl).quantize(Decimal("0.01")))
        dd_pct = (
            ((max(ZERO, total_equity_usdt - post_equity) / total_equity_usdt) * HUNDRED).quantize(
                Decimal("0.01")
            )
            if total_equity_usdt > ZERO
            else ZERO
        )
        survived = post_equity > ZERO and liq_count == 0

        recs: list[str] = []
        if liq_count > 0:
            recs.append(
                f"警告：在该情景下有 {liq_count} 个仓位触发强平阈值，"
                "建议立即降低对应合约杠杆或追加安全垫。"
            )
        if dd_pct >= Decimal("25"):
            recs.append(
                f"预估组合回撤达 {dd_pct}% ，"
                "强烈建议通过「杠铃策略」将至少 50% 以上主资金锁定于 L0/L1 低波方案。"
            )
        if not recs:
            recs.append(
                "当前持仓结构在该极端黑天鹅测试中强平风险较低，仍建议保留硬止损并开启 Lynx Guard。"
            )

        return StressTestReport(
            scenario_code=scenario.code,
            scenario_title=scenario.title,
            initial_equity_usdt=total_equity_usdt.quantize(Decimal("0.01")),
            estimated_total_pnl_usdt=total_pnl.quantize(Decimal("0.01")),
            post_shock_equity_usdt=post_equity,
            estimated_drawdown_pct=dd_pct,
            liquidated_positions_count=liq_count,
            survived=survived,
            breakdowns=breakdowns,
            recommendations_zh=recs,
        )

    def run_all_builtin(
        self,
        *,
        total_equity_usdt: Decimal,
        positions: list[PortfolioPositionInput],
    ) -> list[StressTestReport]:
        return [
            self.run_scenario(
                total_equity_usdt=total_equity_usdt,
                positions=positions,
                scenario=spec,
            )
            for spec in list_builtin_stress_scenarios()
        ]
