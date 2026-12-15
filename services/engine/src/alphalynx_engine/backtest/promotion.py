"""回测套餐配额校验与机器人上线门槛（回测 -> 模拟盘 -> 实盘）决策器。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import TradingMode
from alphalynx_shared.types import ZERO


@dataclass(frozen=True, slots=True)
class BacktestPlanLimits:
    """用户套餐对应的回测并发数与历史时间范围限制。"""

    plan_tier: str
    max_concurrent_jobs: int
    max_lookback_days: int


PLAN_QUOTA_PRESETS: dict[str, BacktestPlanLimits] = {
    "free": BacktestPlanLimits(plan_tier="free", max_concurrent_jobs=1, max_lookback_days=30),
    "basic": BacktestPlanLimits(plan_tier="basic", max_concurrent_jobs=2, max_lookback_days=90),
    "pro": BacktestPlanLimits(plan_tier="pro", max_concurrent_jobs=3, max_lookback_days=180),
    "enterprise": BacktestPlanLimits(
        plan_tier="enterprise", max_concurrent_jobs=10, max_lookback_days=1095
    ),
    "vip": BacktestPlanLimits(plan_tier="vip", max_concurrent_jobs=10, max_lookback_days=1095),
}


def get_backtest_plan_limits(plan_tier: str) -> BacktestPlanLimits:
    """读取用户套餐回测并发与时间跨度配额（未知套餐安全降级为 free）。"""
    return PLAN_QUOTA_PRESETS.get(plan_tier.strip().lower(), PLAN_QUOTA_PRESETS["free"])


@dataclass(frozen=True, slots=True)
class QuotaCheckResult:
    """回测任务提交前的配额检查结论。"""

    allowed: bool
    plan_tier: str
    reason: str = ""
    limits: BacktestPlanLimits = field(default_factory=lambda: PLAN_QUOTA_PRESETS["free"])


def check_backtest_quota(
    *,
    plan_tier: str,
    active_jobs_count: int,
    start_at: datetime,
    end_at: datetime,
) -> QuotaCheckResult:
    """校验用户当前并发回测任务数及回测区间天数是否符合套餐限额。"""
    limits = get_backtest_plan_limits(plan_tier)
    if active_jobs_count >= limits.max_concurrent_jobs:
        return QuotaCheckResult(
            allowed=False,
            plan_tier=limits.plan_tier,
            reason=(
                f"当前套餐 ({limits.plan_tier}) 最多允许 {limits.max_concurrent_jobs} 个"
                f"并发回测任务（当前进行中: {active_jobs_count} 个）"
            ),
            limits=limits,
        )

    span_days = (end_at - start_at).total_seconds() / 86_400.0
    if span_days > limits.max_lookback_days:
        return QuotaCheckResult(
            allowed=False,
            plan_tier=limits.plan_tier,
            reason=(
                f"当前套餐 ({limits.plan_tier}) 最大支持回测区间 {limits.max_lookback_days} 天，"
                f"请求区间为 {span_days:.1f} 天"
            ),
            limits=limits,
        )
    return QuotaCheckResult(allowed=True, plan_tier=limits.plan_tier, limits=limits)


@dataclass(frozen=True, slots=True)
class PromotionThresholds:
    """机器人晋级上线门槛阈值配置。"""

    min_backtest_trades: int = 5
    min_backtest_return_pct: Decimal = ZERO
    max_backtest_drawdown_pct: Decimal = Decimal("25")
    min_backtest_sharpe: Decimal = Decimal("0.5")
    min_backtest_win_rate_pct: Decimal = Decimal("35")
    min_robustness_score: Decimal = Decimal("40")
    min_paper_days: int = 7
    min_paper_trades: int = 1
    max_paper_drawdown_pct: Decimal = Decimal("25")


@dataclass(frozen=True, slots=True)
class PromotionGateResult:
    """晋级校验结果（含未达标详情与激进/自定义模式跳过权限标记）。"""

    passed: bool
    target_stage: str  # paper | live
    bypassed: bool = False
    can_bypass_with_risk_ack: bool = False
    unmet_reasons: tuple[str, ...] = ()
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "target_stage": self.target_stage,
            "bypassed": self.bypassed,
            "can_bypass_with_risk_ack": self.can_bypass_with_risk_ack,
            "unmet_reasons": list(self.unmet_reasons),
            "summary": self.summary,
        }


_BYPASS_ALLOWED_MODES: frozenset[str] = frozenset(
    {TradingMode.AGGRESSIVE.value, TradingMode.CUSTOM.value}
)


class PromotionGateEvaluator:
    """校验机器人从回测进入模拟盘、从模拟盘进入实盘是否满足安全上线门槛。"""

    def __init__(self, thresholds: PromotionThresholds | None = None) -> None:
        self._thresholds = thresholds or PromotionThresholds()

    def evaluate_backtest_to_paper(
        self,
        *,
        trading_mode: str,
        backtest_metrics: dict[str, Any] | None,
        robustness_score: Decimal | None = None,
        skip_with_risk_ack: bool = False,
    ) -> PromotionGateResult:
        """检查回测绩效是否达标进入模拟盘；激进/自定义模式支持用户确认风险后跳过。"""
        th = self._thresholds
        can_bypass = trading_mode.lower() in _BYPASS_ALLOWED_MODES
        unmet: list[str] = []

        if not backtest_metrics:
            unmet.append("尚未完成任何回测任务，缺少回测绩效报告")
        else:
            trades_cnt = int(backtest_metrics.get("total_trades", 0))
            ret_pct = Decimal(str(backtest_metrics.get("total_return_pct", "0")))
            dd_pct = Decimal(str(backtest_metrics.get("max_drawdown_pct", "100")))
            sharpe = Decimal(str(backtest_metrics.get("sharpe_ratio", "0")))
            win_rate = Decimal(str(backtest_metrics.get("win_rate_pct", "0")))

            if trades_cnt < th.min_backtest_trades:
                unmet.append(f"回测交易次数 {trades_cnt} 低于门槛 {th.min_backtest_trades} 次")
            if ret_pct <= th.min_backtest_return_pct:
                unmet.append(
                    f"回测总收益 {ret_pct:.2f}% 未大于门槛 {th.min_backtest_return_pct:.2f}%"
                )
            if dd_pct > th.max_backtest_drawdown_pct:
                unmet.append(
                    f"回测最大回撤 {dd_pct:.2f}% 超过上限 {th.max_backtest_drawdown_pct:.2f}%"
                )
            if sharpe < th.min_backtest_sharpe:
                unmet.append(f"回测夏普比率 {sharpe:.2f} 低于门槛 {th.min_backtest_sharpe:.2f}")
            if win_rate < th.min_backtest_win_rate_pct:
                unmet.append(
                    f"回测胜率 {win_rate:.2f}% 低于门槛 {th.min_backtest_win_rate_pct:.2f}%"
                )
            if robustness_score is not None and robustness_score < th.min_robustness_score:
                unmet.append(
                    f"防过拟合稳健性评分 {robustness_score:.1f} 低于门槛 "
                    f"{th.min_robustness_score:.1f}"
                )

        return self._finalize(
            target_stage="paper",
            unmet=unmet,
            can_bypass=can_bypass,
            skip_with_risk_ack=skip_with_risk_ack,
        )

    def evaluate_paper_to_live(
        self,
        *,
        trading_mode: str,
        paper_running_days: Decimal,
        paper_trades_count: int = 1,
        paper_max_drawdown_pct: Decimal = ZERO,
        skip_with_risk_ack: bool = False,
    ) -> PromotionGateResult:
        """检查模拟盘运行天数与表现是否达标进入实盘；激进/自定义支持确认风险后跳过。"""
        th = self._thresholds
        can_bypass = trading_mode.lower() in _BYPASS_ALLOWED_MODES
        unmet: list[str] = []

        if paper_running_days < Decimal(th.min_paper_days):
            unmet.append(
                f"模拟盘已运行 {paper_running_days:.1f} 天，未满要求天数 {th.min_paper_days} 天"
            )
        if paper_trades_count < th.min_paper_trades:
            unmet.append(f"模拟盘有效成交数 {paper_trades_count} 低于要求 {th.min_paper_trades} 笔")
        if paper_max_drawdown_pct > th.max_paper_drawdown_pct:
            unmet.append(
                f"模拟盘最大回撤 {paper_max_drawdown_pct:.2f}% 超过上线上限 "
                f"{th.max_paper_drawdown_pct:.2f}%"
            )

        return self._finalize(
            target_stage="live",
            unmet=unmet,
            can_bypass=can_bypass,
            skip_with_risk_ack=skip_with_risk_ack,
        )

    @staticmethod
    def _finalize(
        *,
        target_stage: str,
        unmet: list[str],
        can_bypass: bool,
        skip_with_risk_ack: bool,
    ) -> PromotionGateResult:
        if not unmet:
            return PromotionGateResult(
                passed=True,
                target_stage=target_stage,
                bypassed=False,
                can_bypass_with_risk_ack=can_bypass,
                summary=f"满足上线 {target_stage} 全部纪律门槛",
            )
        if can_bypass and skip_with_risk_ack:
            return PromotionGateResult(
                passed=True,
                target_stage=target_stage,
                bypassed=True,
                can_bypass_with_risk_ack=True,
                unmet_reasons=tuple(unmet),
                summary=f"用户已确认风险并跳过 {target_stage} 上线门槛（破格放行）",
            )
        hint = (
            "（当前为激进/自定义模式，勾选确认高风险后可跳过门槛）"
            if can_bypass
            else "（当前交易模式不允许跳过上线门槛）"
        )
        return PromotionGateResult(
            passed=False,
            target_stage=target_stage,
            bypassed=False,
            can_bypass_with_risk_ack=can_bypass,
            unmet_reasons=tuple(unmet),
            summary=f"未达到上线 {target_stage} 门槛{hint}：" + "；".join(unmet),
        )
