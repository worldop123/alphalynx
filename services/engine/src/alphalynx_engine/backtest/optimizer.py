"""基于 Optuna 的策略单目标与多目标超参数寻优器（收益 / 回撤 / 夏普 + 参数约束）。"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

import optuna

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine, BacktestResult
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import FundingHistoryItem

optuna.logging.set_verbosity(optuna.logging.WARNING)

ParamConstraintFn = Callable[[dict[str, Any]], bool]


@dataclass(frozen=True, slots=True)
class ParamBound:
    """策略超参数搜索空间与范围约束定义。"""

    name: str
    kind: str  # int | decimal | categorical
    low: int | Decimal | None = None
    high: int | Decimal | None = None
    step: int | Decimal | None = None
    choices: tuple[Any, ...] = ()

    def suggest(self, trial: optuna.Trial) -> Any:
        if self.kind == "int":
            if self.low is None or self.high is None:
                raise ValueError(f"int 参数 {self.name} 必须指定 low/high")
            step_val = int(self.step) if self.step is not None else 1
            return trial.suggest_int(self.name, int(self.low), int(self.high), step=step_val)
        if self.kind == "decimal":
            if self.low is None or self.high is None:
                raise ValueError(f"decimal 参数 {self.name} 必须指定 low/high")
            step_f = float(self.step) if self.step is not None else None
            val = trial.suggest_float(self.name, float(self.low), float(self.high), step=step_f)
            return str(Decimal(str(round(val, 6))))
        if self.kind == "categorical":
            if not self.choices:
                raise ValueError(f"categorical 参数 {self.name} 必须指定 choices")
            return trial.suggest_categorical(self.name, list(self.choices))
        raise ValueError(f"不支持的参数范围类型: {self.kind}")


@dataclass(frozen=True, slots=True)
class OptimizationResult:
    """Optuna 单目标寻优结果。"""

    best_params: dict[str, Any]
    best_score: Decimal
    best_backtest: BacktestResult
    trials_count: int


@dataclass(frozen=True, slots=True)
class MultiObjectiveTrialResult:
    """多目标寻优单个试验（或 Pareto 最优前沿成员）记录。"""

    trial_number: int
    params: dict[str, Any]
    total_return_pct: Decimal
    max_drawdown_pct: Decimal
    sharpe_ratio: Decimal
    backtest: BacktestResult


@dataclass(frozen=True, slots=True)
class MultiObjectiveOptimizationResult:
    """Optuna 多目标寻优结果（收益最大化、回撤最小化、夏普最大化 + Pareto 前沿）。"""

    pareto_front: tuple[MultiObjectiveTrialResult, ...]
    recommended: MultiObjectiveTrialResult
    all_trials: tuple[MultiObjectiveTrialResult, ...]
    trials_count: int


def default_param_bounds(strategy_code: str) -> list[ParamBound]:
    """为常见内置 P4 / 兼容策略提供默认参数搜索范围。"""
    if strategy_code in {"ema_trend", "trend_ema"}:
        return [
            ParamBound(name="fast_period", kind="int", low=3, high=12),
            ParamBound(name="slow_period", kind="int", low=14, high=36),
        ]
    if strategy_code in {"rsi_reversion", "mean_reversion_rsi"}:
        return [
            ParamBound(name="oversold", kind="int", low=20, high=40),
            ParamBound(name="overbought", kind="int", low=60, high=82),
        ]
    return [ParamBound(name="grid_count", kind="int", low=4, high=20)]


class OptunaBacktestOptimizer:
    """使用 Optuna 进行策略参数单目标 / 多目标优化（收益、回撤、夏普）。"""

    def __init__(self, *, engine: BacktestEngine | None = None) -> None:
        self._engine = engine or BacktestEngine()

    async def optimize(
        self,
        *,
        base_config: BacktestConfig,
        bars: list[NormalizedKline],
        n_trials: int = 10,
        param_bounds: list[ParamBound] | None = None,
        constraint_fn: ParamConstraintFn | None = None,
    ) -> OptimizationResult:
        """单目标快速寻优（收益扣除回撤惩罚）。"""
        if n_trials < 1:
            raise ValueError("n_trials 必须 >= 1")

        best_result: BacktestResult | None = None
        best_params: dict[str, Any] = dict(base_config.strategy_params)
        best_score: Decimal | None = None

        study = optuna.create_study(
            direction="maximize",
            sampler=optuna.samplers.TPESampler(seed=42),
        )

        for _ in range(n_trials):
            trial = study.ask()
            params = self._suggest_with_constraints(
                base_config.strategy_code,
                trial,
                base_config,
                param_bounds=param_bounds,
                constraint_fn=constraint_fn,
            )
            cfg = replace(base_config, strategy_params=params)
            res = await self._engine.run(cfg, bars)
            score_dec = res.total_return_pct - (Decimal("0.5") * res.max_drawdown_pct)
            study.tell(trial, float(score_dec))
            if best_score is None or score_dec > best_score:
                best_score = score_dec
                best_result = res
                best_params = params

        assert best_result is not None and best_score is not None
        return OptimizationResult(
            best_params=best_params,
            best_score=best_score,
            best_backtest=best_result,
            trials_count=n_trials,
        )

    async def optimize_multi_objective(
        self,
        *,
        base_config: BacktestConfig,
        bars: list[NormalizedKline],
        n_trials: int = 12,
        param_bounds: list[ParamBound] | None = None,
        constraint_fn: ParamConstraintFn | None = None,
        fine_bars: list[NormalizedKline] | None = None,
        funding_history: list[FundingHistoryItem] | None = None,
    ) -> MultiObjectiveOptimizationResult:
        """多目标 Optuna 优化（最大化总收益%、最小化最大回撤%、最大化夏普比率）。"""
        if n_trials < 1:
            raise ValueError("n_trials 必须 >= 1")

        study = optuna.create_study(
            directions=["maximize", "minimize", "maximize"],
            sampler=optuna.samplers.NSGAIISampler(seed=42),
        )
        trial_records: dict[int, MultiObjectiveTrialResult] = {}

        for _ in range(n_trials):
            trial = study.ask()
            params = self._suggest_with_constraints(
                base_config.strategy_code,
                trial,
                base_config,
                param_bounds=param_bounds,
                constraint_fn=constraint_fn,
            )
            if constraint_fn is not None and not constraint_fn(params):
                # 约束违例时给出劣质目标并继续下一组采样
                cfg = replace(base_config, strategy_params=dict(base_config.strategy_params))
                res = await self._engine.run(
                    cfg, bars, fine_bars=fine_bars, funding_history=funding_history
                )
                study.tell(trial, [-999.0, 100.0, -10.0])
                trial_records[trial.number] = MultiObjectiveTrialResult(
                    trial_number=trial.number,
                    params=params,
                    total_return_pct=Decimal("-999"),
                    max_drawdown_pct=Decimal("100"),
                    sharpe_ratio=Decimal("-10"),
                    backtest=res,
                )
                continue

            cfg = replace(base_config, strategy_params=params)
            res = await self._engine.run(
                cfg, bars, fine_bars=fine_bars, funding_history=funding_history
            )
            ret = res.metrics.total_return_pct
            dd = res.metrics.max_drawdown_pct
            sharpe = res.metrics.sharpe_ratio
            study.tell(trial, [float(ret), float(dd), float(sharpe)])
            trial_records[trial.number] = MultiObjectiveTrialResult(
                trial_number=trial.number,
                params=params,
                total_return_pct=ret,
                max_drawdown_pct=dd,
                sharpe_ratio=sharpe,
                backtest=res,
            )

        pareto_items = tuple(
            trial_records[bt.number] for bt in study.best_trials if bt.number in trial_records
        )
        all_items = tuple(trial_records.values())
        candidates = pareto_items or all_items
        # 从 Pareto 前沿筛选风险收益最均衡的推荐方案（夏普 + 收益 - 0.5*回撤）
        recommended = max(
            candidates,
            key=lambda item: (
                item.sharpe_ratio * Decimal("2")
                + item.total_return_pct
                - Decimal("0.5") * item.max_drawdown_pct
            ),
        )
        return MultiObjectiveOptimizationResult(
            pareto_front=pareto_items,
            recommended=recommended,
            all_trials=all_items,
            trials_count=n_trials,
        )

    @staticmethod
    def _suggest_with_constraints(
        strategy_code: str,
        trial: optuna.Trial,
        base_config: BacktestConfig,
        *,
        param_bounds: list[ParamBound] | None,
        constraint_fn: ParamConstraintFn | None,
    ) -> dict[str, Any]:
        params = dict(base_config.strategy_params)
        bounds = param_bounds if param_bounds is not None else default_param_bounds(strategy_code)
        for bound in bounds:
            params[bound.name] = bound.suggest(trial)

        # 内置常见均线/RSI 参数关系约束修正
        if (
            constraint_fn is None
            and "fast_period" in params
            and "slow_period" in params
            and int(params["fast_period"]) >= int(params["slow_period"])
        ):
            params["slow_period"] = int(params["fast_period"]) + 3
        if (
            constraint_fn is None
            and "oversold" in params
            and "overbought" in params
            and Decimal(str(params["oversold"])) >= Decimal(str(params["overbought"]))
        ):
            params["overbought"] = str(Decimal(str(params["oversold"])) + Decimal("20"))
        return params
