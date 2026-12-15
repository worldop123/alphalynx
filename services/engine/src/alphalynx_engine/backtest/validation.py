"""防过拟合验证套件：样本内外切分、Walk-Forward 滚动前推、蒙特卡洛交易重排与稳健性评分。"""

import random
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import HUNDRED, ZERO

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine, BacktestResult
from alphalynx_engine.backtest.optimizer import OptunaBacktestOptimizer, ParamBound
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import FundingHistoryItem


@dataclass(frozen=True, slots=True)
class TrainTestSplitReport:
    """训练集 / 样本外测试集切分验证报告。"""

    train_ratio: Decimal
    train_bars_count: int
    test_bars_count: int
    selected_params: dict[str, Any]
    in_sample_return_pct: Decimal
    out_of_sample_return_pct: Decimal
    in_sample_sharpe: Decimal
    out_of_sample_sharpe: Decimal
    out_of_sample_drawdown_pct: Decimal
    return_retention_ratio: Decimal
    sharpe_retention_ratio: Decimal


@dataclass(frozen=True, slots=True)
class WalkForwardFoldResult:
    """Walk-Forward 单折样本外验证明细。"""

    fold_index: int
    train_bars: int
    test_bars: int
    params: dict[str, Any]
    oos_return_pct: Decimal
    oos_max_drawdown_pct: Decimal
    oos_sharpe_ratio: Decimal


@dataclass(frozen=True, slots=True)
class WalkForwardReport:
    """Walk-Forward 滚动前推验证汇总报告。"""

    folds: tuple[WalkForwardFoldResult, ...]
    avg_oos_return_pct: Decimal
    avg_oos_drawdown_pct: Decimal
    avg_oos_sharpe: Decimal
    positive_folds_ratio: Decimal


@dataclass(frozen=True, slots=True)
class MonteCarloReport:
    """蒙特卡洛交易重排序随机压力测试报告。"""

    simulations: int
    trades_sampled: int
    p5_return_pct: Decimal
    median_return_pct: Decimal
    p95_return_pct: Decimal
    p95_max_drawdown_pct: Decimal
    profit_probability_pct: Decimal
    ruin_probability_pct: Decimal


@dataclass(frozen=True, slots=True)
class RobustnessReport:
    """防过拟合综合稳健性评分报告（0-100 分）。"""

    robustness_score: Decimal
    verdict: str  # robust | moderate | overfit_warning
    train_test: TrainTestSplitReport | None = None
    walk_forward: WalkForwardReport | None = None
    monte_carlo: MonteCarloReport | None = None
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "robustness_score": format(self.robustness_score, "f"),
            "verdict": self.verdict,
            "warnings": list(self.warnings),
            "train_test": (
                {
                    "in_sample_return_pct": format(self.train_test.in_sample_return_pct, "f"),
                    "out_of_sample_return_pct": format(
                        self.train_test.out_of_sample_return_pct, "f"
                    ),
                    "out_of_sample_sharpe": format(self.train_test.out_of_sample_sharpe, "f"),
                    "return_retention_ratio": format(self.train_test.return_retention_ratio, "f"),
                }
                if self.train_test is not None
                else None
            ),
            "walk_forward": (
                {
                    "folds_count": len(self.walk_forward.folds),
                    "avg_oos_return_pct": format(self.walk_forward.avg_oos_return_pct, "f"),
                    "avg_oos_drawdown_pct": format(self.walk_forward.avg_oos_drawdown_pct, "f"),
                    "positive_folds_ratio": format(self.walk_forward.positive_folds_ratio, "f"),
                }
                if self.walk_forward is not None
                else None
            ),
            "monte_carlo": (
                {
                    "simulations": self.monte_carlo.simulations,
                    "p5_return_pct": format(self.monte_carlo.p5_return_pct, "f"),
                    "median_return_pct": format(self.monte_carlo.median_return_pct, "f"),
                    "p95_max_drawdown_pct": format(self.monte_carlo.p95_max_drawdown_pct, "f"),
                    "profit_probability_pct": format(self.monte_carlo.profit_probability_pct, "f"),
                }
                if self.monte_carlo is not None
                else None
            ),
        }


def _percentile(sorted_vals: list[Decimal], pct: float) -> Decimal:
    if not sorted_vals:
        return ZERO
    idx = min(len(sorted_vals) - 1, max(0, int((len(sorted_vals) - 1) * pct)))
    return sorted_vals[idx]


def monte_carlo_trade_shuffle(
    *,
    trade_pnls_usdt: list[Decimal],
    initial_capital_usdt: Decimal,
    simulations: int = 300,
    seed: int = 42,
    ruin_drawdown_pct: Decimal = Decimal("50"),
) -> MonteCarloReport:
    """蒙特卡洛交易重排序：打乱闭环交易序列，统计尾部回撤分位数与盈利概率。"""
    if simulations < 1:
        raise ValueError("蒙特卡洛模拟次数 simulations 必须 >= 1")
    if initial_capital_usdt <= ZERO:
        raise ValueError("initial_capital_usdt 必须大于 0")
    if not trade_pnls_usdt:
        return MonteCarloReport(
            simulations=simulations,
            trades_sampled=0,
            p5_return_pct=ZERO,
            median_return_pct=ZERO,
            p95_return_pct=ZERO,
            p95_max_drawdown_pct=ZERO,
            profit_probability_pct=ZERO,
            ruin_probability_pct=ZERO,
        )

    rng = random.Random(seed)  # noqa: S311
    rets: list[Decimal] = []
    dds: list[Decimal] = []
    profitable_runs = 0
    ruin_runs = 0

    for _ in range(simulations):
        shuffled = list(trade_pnls_usdt)
        rng.shuffle(shuffled)
        eq = initial_capital_usdt
        peak = initial_capital_usdt
        max_dd = ZERO
        for pnl in shuffled:
            eq += pnl
            if eq > peak:
                peak = eq
            if peak > ZERO and eq < peak:
                dd = ((peak - eq) / peak) * HUNDRED
                if dd > max_dd:
                    max_dd = dd
        ret_pct = ((eq - initial_capital_usdt) / initial_capital_usdt) * HUNDRED
        rets.append(ret_pct)
        dds.append(max_dd)
        if ret_pct > ZERO:
            profitable_runs += 1
        if eq <= ZERO or max_dd >= ruin_drawdown_pct:
            ruin_runs += 1

    rets_sorted = sorted(rets)
    dds_sorted = sorted(dds)
    return MonteCarloReport(
        simulations=simulations,
        trades_sampled=len(trade_pnls_usdt),
        p5_return_pct=_percentile(rets_sorted, 0.05),
        median_return_pct=_percentile(rets_sorted, 0.50),
        p95_return_pct=_percentile(rets_sorted, 0.95),
        p95_max_drawdown_pct=_percentile(dds_sorted, 0.95),
        profit_probability_pct=(Decimal(profitable_runs) / Decimal(simulations)) * HUNDRED,
        ruin_probability_pct=(Decimal(ruin_runs) / Decimal(simulations)) * HUNDRED,
    )


async def train_test_split_validate(
    *,
    engine: BacktestEngine,
    base_config: BacktestConfig,
    bars: list[NormalizedKline],
    train_ratio: Decimal = Decimal("0.7"),
    optimize_on_train: bool = False,
    n_trials: int = 6,
    param_bounds: list[ParamBound] | None = None,
    fine_bars: list[NormalizedKline] | None = None,
    funding_history: list[FundingHistoryItem] | None = None,
) -> TrainTestSplitReport:
    """按时间序列前后切分训练集与样本外测试集，检验参数是否严重过拟合。"""
    if len(bars) < 10:
        raise ValueError("样本内外切分至少需要 10 根 K 线")
    split_idx = max(5, min(len(bars) - 5, int(Decimal(len(bars)) * train_ratio)))
    train_bars = bars[:split_idx]
    test_bars = bars[split_idx:]

    selected_params = dict(base_config.strategy_params)
    if optimize_on_train:
        opt = OptunaBacktestOptimizer(engine=engine)
        opt_res = await opt.optimize(
            base_config=base_config,
            bars=train_bars,
            n_trials=n_trials,
            param_bounds=param_bounds,
        )
        selected_params = opt_res.best_params

    cfg = replace(base_config, strategy_params=selected_params)
    train_res = await engine.run(
        cfg, train_bars, fine_bars=fine_bars, funding_history=funding_history
    )
    test_res = await engine.run(
        cfg, test_bars, fine_bars=fine_bars, funding_history=funding_history
    )

    ret_retention = (
        test_res.metrics.total_return_pct / train_res.metrics.total_return_pct
        if train_res.metrics.total_return_pct > ZERO
        else (Decimal("1") if test_res.metrics.total_return_pct >= ZERO else ZERO)
    )
    sharpe_retention = (
        test_res.metrics.sharpe_ratio / train_res.metrics.sharpe_ratio
        if train_res.metrics.sharpe_ratio > ZERO
        else (Decimal("1") if test_res.metrics.sharpe_ratio >= ZERO else ZERO)
    )
    return TrainTestSplitReport(
        train_ratio=train_ratio,
        train_bars_count=len(train_bars),
        test_bars_count=len(test_bars),
        selected_params=selected_params,
        in_sample_return_pct=train_res.metrics.total_return_pct,
        out_of_sample_return_pct=test_res.metrics.total_return_pct,
        in_sample_sharpe=train_res.metrics.sharpe_ratio,
        out_of_sample_sharpe=test_res.metrics.sharpe_ratio,
        out_of_sample_drawdown_pct=test_res.metrics.max_drawdown_pct,
        return_retention_ratio=ret_retention,
        sharpe_retention_ratio=sharpe_retention,
    )


async def walk_forward_analyze(
    *,
    engine: BacktestEngine,
    base_config: BacktestConfig,
    bars: list[NormalizedKline],
    n_splits: int = 3,
    optimize_each_fold: bool = False,
    n_trials: int = 4,
    param_bounds: list[ParamBound] | None = None,
) -> WalkForwardReport:
    """Walk-Forward 滚动前推多折验证，评估参数跨市场阶段的样本外稳定性。"""
    if n_splits < 2:
        raise ValueError("Walk-Forward 折数 n_splits 必须 >= 2")
    total = len(bars)
    step = total // (n_splits + 1)
    if step < 4:
        raise ValueError("K 线数量不足以切分 Walk-Forward 多折窗口")

    folds: list[WalkForwardFoldResult] = []
    opt = OptunaBacktestOptimizer(engine=engine)
    for k in range(n_splits):
        train_end = step * (k + 1)
        test_end = total if k == n_splits - 1 else step * (k + 2)
        train_slice = bars[:train_end]
        test_slice = bars[train_end:test_end]
        if len(test_slice) < 2:
            continue

        fold_params = dict(base_config.strategy_params)
        if optimize_each_fold:
            opt_res = await opt.optimize(
                base_config=base_config,
                bars=train_slice,
                n_trials=n_trials,
                param_bounds=param_bounds,
            )
            fold_params = opt_res.best_params

        cfg = replace(base_config, strategy_params=fold_params)
        oos_res = await engine.run(cfg, test_slice)
        folds.append(
            WalkForwardFoldResult(
                fold_index=k + 1,
                train_bars=len(train_slice),
                test_bars=len(test_slice),
                params=fold_params,
                oos_return_pct=oos_res.metrics.total_return_pct,
                oos_max_drawdown_pct=oos_res.metrics.max_drawdown_pct,
                oos_sharpe_ratio=oos_res.metrics.sharpe_ratio,
            )
        )

    if not folds:
        raise ValueError("Walk-Forward 未产生有效样本外折叠区间")

    n_f = Decimal(len(folds))
    avg_ret = sum((f.oos_return_pct for f in folds), ZERO) / n_f
    avg_dd = sum((f.oos_max_drawdown_pct for f in folds), ZERO) / n_f
    avg_sharpe = sum((f.oos_sharpe_ratio for f in folds), ZERO) / n_f
    pos_ratio = Decimal(sum(1 for f in folds if f.oos_return_pct >= ZERO)) / n_f
    return WalkForwardReport(
        folds=tuple(folds),
        avg_oos_return_pct=avg_ret,
        avg_oos_drawdown_pct=avg_dd,
        avg_oos_sharpe=avg_sharpe,
        positive_folds_ratio=pos_ratio,
    )


async def evaluate_robustness(
    *,
    engine: BacktestEngine,
    base_config: BacktestConfig,
    bars: list[NormalizedKline],
    full_result: BacktestResult | None = None,
    optimize_in_split: bool = False,
    n_splits: int = 3,
    monte_carlo_simulations: int = 300,
    seed: int = 42,
) -> RobustnessReport:
    """整合 Train/Test + Walk-Forward + 蒙特卡洛输出综合稳健性评分 (0-100)。"""
    res = full_result or await engine.run(base_config, bars)
    tt = await train_test_split_validate(
        engine=engine,
        base_config=base_config,
        bars=bars,
        optimize_on_train=optimize_in_split,
    )
    wf = await walk_forward_analyze(
        engine=engine,
        base_config=base_config,
        bars=bars,
        n_splits=n_splits,
    )
    trade_pnls = [t.net_pnl_usdt for t in res.trades]
    mc = monte_carlo_trade_shuffle(
        trade_pnls_usdt=trade_pnls,
        initial_capital_usdt=res.initial_capital_usdt,
        simulations=monte_carlo_simulations,
        seed=seed,
    )

    warnings: list[str] = []
    # 评分构成（总分 100）：
    # 1. 样本外夏普与收益留存（最高 35 分）
    ret_clamped = max(ZERO, min(Decimal("1"), tt.return_retention_ratio))
    sharpe_clamped = max(ZERO, min(Decimal("1"), tt.sharpe_retention_ratio))
    tt_score = (ret_clamped * Decimal("20")) + (sharpe_clamped * Decimal("15"))
    if tt.out_of_sample_return_pct < ZERO:
        warnings.append("样本外测试集出现负收益，存在过拟合风险")

    # 2. Walk-Forward 样本外胜出折比例与夏普（最高 35 分）
    wf_score = (wf.positive_folds_ratio * Decimal("25")) + (
        max(ZERO, min(Decimal("2"), wf.avg_oos_sharpe)) * Decimal("5")
    )
    if wf.positive_folds_ratio < Decimal("0.5"):
        warnings.append("Walk-Forward 样本外正收益折数不足 50%")

    # 3. 蒙特卡洛随机重排抗压能力（最高 30 分）
    mc_profit_part = (mc.profit_probability_pct / HUNDRED) * Decimal("20")
    mc_dd_penalty = max(ZERO, Decimal("10") - (mc.p95_max_drawdown_pct / Decimal("4")))
    mc_score = mc_profit_part + mc_dd_penalty
    if mc.ruin_probability_pct > Decimal("10"):
        warnings.append("蒙特卡洛路径重排显示爆仓/深度回撤风险较高")

    total_score = max(ZERO, min(HUNDRED, tt_score + wf_score + mc_score)).quantize(Decimal("0.01"))
    if total_score >= Decimal("70"):
        verdict = "robust"
    elif total_score >= Decimal("45"):
        verdict = "moderate"
    else:
        verdict = "overfit_warning"

    return RobustnessReport(
        robustness_score=total_score,
        verdict=verdict,
        train_test=tt,
        walk_forward=wf,
        monte_carlo=mc,
        warnings=tuple(warnings),
    )
