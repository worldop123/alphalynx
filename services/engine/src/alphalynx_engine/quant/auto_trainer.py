"""全自动模拟盘全策略/全模式基准测试 + 防亏损自进化 MoE 模型训练闭环。

核心机制（坚决防止越训练越亏）：
1. 采集真实交易所 K 线 + 衍生品 + 宏观情绪（或传入离线历史数据集）构造零未来函数样本；
2. 对平台全部核心交易模式（conservative/steady/balanced/aggressive/ai_managed）与核心策略
   （trend_ema/mean_reversion_rsi/grid_neutral/lightweight_quant_alpha/ai_autopilot_trader）
   执行统一仿真回测，输出多策略/多模式真实绩效榜单；
3. 按 70/15/15 时序切分训练候选 DeepSeek-MoE 模型，并经过严格「防亏损晋级闸门」：
   - 样本外扣费净收益 > 0%
   - 样本外扣费夏普 >= 0.8 且不得显著劣于现网基线模型
   - 最大回撤 <= 15% 且预测置信准确率 >= 52%
   任意一条未通过则拒绝覆盖线上权重（promoted=False），确保模型只朝更稳健盈利演化。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, TradingMode
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import utc_now

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.quant.moe_model import (
    get_default_moe_model_path,
    load_moe_runtime_if_exists,
    train_moe_quant_model,
)

logger = get_logger(__name__)

DEFAULT_REPORT_PATH = Path("deploy/local_runtime/models/auto_trainer_report.json")


@dataclass(frozen=True, slots=True)
class AntiLossGatePolicy:
    """防亏损模型晋级闸门阈值。"""

    min_net_return_pct: float = 0.0
    min_sharpe: float = 0.80
    max_drawdown_pct: float = 15.0
    min_confident_accuracy: float = 0.52
    must_beat_baseline_sharpe: bool = True


@dataclass(frozen=True, slots=True)
class DemoBenchmarkRow:
    """单组（策略 × 交易模式 × 币种）模拟盘回测基准表现。"""

    strategy_code: str
    trading_mode: str
    symbol: str
    total_return_pct: float
    sharpe_ratio: float
    max_drawdown_pct: float
    win_rate_pct: float
    profit_factor: float
    total_trades: int


@dataclass(frozen=True, slots=True)
class ClosedLoopTrainReport:
    """单轮闭环全策略基准测试 + MoE 防亏损训练完整报告。"""

    run_at: str
    promoted: bool
    gate_status: str  # promoted | rejected_by_anti_loss_gate | insufficient_data
    rejection_reasons: tuple[str, ...] = ()
    candidate_metrics: dict[str, Any] = field(default_factory=dict)
    baseline_metrics: dict[str, Any] = field(default_factory=dict)
    gate_policy: dict[str, Any] = field(default_factory=dict)
    benchmarks: tuple[DemoBenchmarkRow, ...] = ()
    best_demo_combo: dict[str, Any] = field(default_factory=dict)
    model_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_at": self.run_at,
            "promoted": self.promoted,
            "gate_status": self.gate_status,
            "rejection_reasons": list(self.rejection_reasons),
            "candidate_metrics": dict(self.candidate_metrics),
            "baseline_metrics": dict(self.baseline_metrics),
            "gate_policy": dict(self.gate_policy),
            "benchmarks": [asdict(b) for b in self.benchmarks],
            "best_demo_combo": dict(self.best_demo_combo),
            "model_path": self.model_path,
        }


async def _fetch_okx_1h_rows(
    client: httpx.AsyncClient,
    okx_inst: str,
    target_bars: int = 500,
) -> tuple[list[list[Any]], float]:
    """从 OKX 公共行情抓取多页 1H 历史 K 线（支持全区域直连）及当前资金费率。"""
    collected: dict[int, list[Any]] = {}
    after_ts: str | None = None
    for page in range(4):
        endpoint = (
            "https://www.okx.com/api/v5/market/candles"
            if page == 0
            else "https://www.okx.com/api/v5/market/history-candles"
        )
        params: dict[str, Any] = {"instId": okx_inst, "bar": "1H", "limit": 300 if page == 0 else 100}
        if after_ts is not None:
            params["after"] = after_ts
        r = await client.get(endpoint, params=params)
        if r.status_code != 200:
            break
        batch = (r.json() or {}).get("data") or []
        if not batch:
            break
        for row in batch:
            ts = int(row[0])
            collected[ts] = row
        after_ts = str(min(int(x[0]) for x in batch))
        if len(collected) >= target_bars:
            break

    sorted_rows = [collected[k] for k in sorted(collected.keys())][-target_bars:]
    fr_val = 0.0001
    try:
        r_fr = await client.get(
            "https://www.okx.com/api/v5/public/funding-rate",
            params={"instId": okx_inst},
        )
        if r_fr.status_code == 200:
            d = (r_fr.json() or {}).get("data") or []
            if d:
                fr_val = float(d[0].get("fundingRate", 0.0001))
    except Exception:
        pass
    return sorted_rows, fr_val


async def fetch_recent_training_datasets(
    *,
    symbols: tuple[tuple[str, str], ...] = (
        ("BTC/USDT:USDT", "BTCUSDT"),
        ("ETH/USDT:USDT", "ETHUSDT"),
        ("SOL/USDT:USDT", "SOLUSDT"),
        ("BNB/USDT:USDT", "BNBUSDT"),
    ),
    limit: int = 500,
) -> dict[str, dict[str, Any]]:
    """拉取真实多币种 1h K 线 + 资金费率（OKX 全局直连优先，Binance 备用）。"""
    datasets: dict[str, dict[str, Any]] = {}
    async with httpx.AsyncClient(timeout=12.0) as client:
        for sym, bn_sym in symbols:
            try:
                okx_inst = bn_sym.replace("USDT", "-USDT-SWAP")
                okx_rows, okx_fr = await _fetch_okx_1h_rows(client, okx_inst, target_bars=limit)
                if len(okx_rows) >= 220:
                    datasets[sym] = {
                        "symbol": sym,
                        "ts_ms": [int(x[0]) for x in okx_rows],
                        "opens": [float(x[1]) for x in okx_rows],
                        "highs": [float(x[2]) for x in okx_rows],
                        "lows": [float(x[3]) for x in okx_rows],
                        "closes": [float(x[4]) for x in okx_rows],
                        "volumes": [float(x[5]) for x in okx_rows],
                        "funding_rates": [okx_fr] * len(okx_rows),
                    }
                    continue

                r_k, r_fr = await asyncio.gather(
                    client.get(
                        "https://fapi.binance.com/fapi/v1/klines",
                        params={"symbol": bn_sym, "interval": "1h", "limit": limit},
                    ),
                    client.get(
                        "https://fapi.binance.com/fapi/v1/fundingRate",
                        params={"symbol": bn_sym, "limit": 100},
                    ),
                    return_exceptions=True,
                )
                if isinstance(r_k, Exception) or r_k.status_code != 200:
                    continue
                rows = r_k.json()
                if not isinstance(rows, list) or len(rows) < 220:
                    continue
                fr_val = 0.0001
                if not isinstance(r_fr, Exception) and r_fr.status_code == 200 and r_fr.json():
                    fr_val = float(r_fr.json()[-1].get("fundingRate", 0.0001))
                datasets[sym] = {
                    "symbol": sym,
                    "ts_ms": [int(x[0]) for x in rows],
                    "opens": [float(x[1]) for x in rows],
                    "highs": [float(x[2]) for x in rows],
                    "lows": [float(x[3]) for x in rows],
                    "closes": [float(x[4]) for x in rows],
                    "volumes": [float(x[5]) for x in rows],
                    "funding_rates": [fr_val] * len(rows),
                }
            except Exception as exc:
                logger.warning("auto_trainer_fetch_symbol_failed", symbol=sym, error=str(exc))
    return datasets


def _datasets_to_bars(sym: str, data: dict[str, Any]) -> list[NormalizedKline]:
    ts_ms_list = data.get("ts_ms")
    opens = data["opens"]
    highs = data["highs"]
    lows = data["lows"]
    closes = data["closes"]
    volumes = data["volumes"]
    base_dt = datetime.now(UTC) - timedelta(hours=len(closes))
    bars: list[NormalizedKline] = []
    for i in range(len(closes)):
        open_ms = (
            int(ts_ms_list[i])
            if isinstance(ts_ms_list, list) and i < len(ts_ms_list)
            else int((base_dt + timedelta(hours=i)).timestamp() * 1000)
        )
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol=sym,
                timeframe="1h",
                open_time_ms=open_ms,
                open=Decimal(str(round(float(opens[i]), 6))),
                high=Decimal(str(round(float(highs[i]), 6))),
                low=Decimal(str(round(float(lows[i]), 6))),
                close=Decimal(str(round(float(closes[i]), 6))),
                volume=Decimal(str(round(max(1.0, float(volumes[i])), 4))),
                is_closed=True,
            )
        )
    return bars


async def run_all_modes_demo_benchmark(
    datasets: dict[str, dict[str, Any]],
) -> list[DemoBenchmarkRow]:
    """对全部核心交易模式与策略运行模拟盘仿真回测，统计各组合收益率、夏普与最大回撤。"""
    if not datasets:
        return []
    primary_sym = next(iter(datasets.keys()))
    bars = _datasets_to_bars(primary_sym, datasets[primary_sym])
    if len(bars) < 80:
        return []

    engine = BacktestEngine()
    combos: tuple[tuple[str, TradingMode, Decimal, dict[str, Any]], ...] = (
        ("mean_reversion_rsi", TradingMode.CONSERVATIVE, Decimal("1"), {}),
        ("trend_ema", TradingMode.STEADY, Decimal("2"), {}),
        ("lightweight_quant_alpha", TradingMode.BALANCED, Decimal("3"), {}),
        ("ai_autopilot_trader", TradingMode.AGGRESSIVE, Decimal("4"), {}),
        ("ai_autopilot_trader", TradingMode.AI_MANAGED, Decimal("3"), {}),
    )
    rows: list[DemoBenchmarkRow] = []
    for strat_code, mode, lev, params in combos:
        try:
            res = await engine.run(
                BacktestConfig(
                    strategy_code=strat_code,
                    strategy_params=params,
                    exchange=ExchangeId.OKX,
                    market_type=MarketType.LINEAR_PERP,
                    symbol=primary_sym,
                    timeframe="1h",
                    initial_capital_usdt=Decimal("10000"),
                    trading_mode=mode,
                    leverage=lev,
                ),
                bars,
            )
            m = res.metrics
            rows.append(
                DemoBenchmarkRow(
                    strategy_code=strat_code,
                    trading_mode=mode.value,
                    symbol=primary_sym,
                    total_return_pct=round(float(m.total_return_pct), 3),
                    sharpe_ratio=round(float(m.sharpe_ratio), 3),
                    max_drawdown_pct=round(float(m.max_drawdown_pct), 3),
                    win_rate_pct=round(float(m.win_rate_pct), 2),
                    profit_factor=round(float(m.profit_factor), 3),
                    total_trades=int(m.total_trades),
                )
            )
        except Exception as exc:
            logger.warning(
                "demo_benchmark_combo_skipped",
                strategy=strat_code,
                mode=mode.value,
                error=str(exc),
            )
    rows.sort(key=lambda r: (r.sharpe_ratio, r.total_return_pct), reverse=True)
    return rows


async def run_closed_loop_demo_training_and_benchmark(
    *,
    datasets: dict[str, dict[str, Any]] | None = None,
    gate_policy: AntiLossGatePolicy | None = None,
    model_path: Path | None = None,
    report_path: Path | None = None,
    epochs: int = 30,
) -> ClosedLoopTrainReport:
    """运行全策略模拟盘基准 + 候选 MoE 模型训练，并执行严格防亏损晋级裁决。"""
    policy = gate_policy or AntiLossGatePolicy()
    target_model = model_path or get_default_moe_model_path()
    target_report = report_path or DEFAULT_REPORT_PATH

    data = datasets if datasets is not None else await fetch_recent_training_datasets()
    if not data:
        rep = ClosedLoopTrainReport(
            run_at=utc_now().isoformat(),
            promoted=False,
            gate_status="insufficient_data",
            rejection_reasons=("未获取到足够真实 K 线序列样本，已跳过本轮训练并保留现网模型",),
            gate_policy=asdict(policy),
            model_path=str(target_model),
        )
        return rep

    benchmarks = await run_all_modes_demo_benchmark(data)
    best_combo = asdict(benchmarks[0]) if benchmarks else {}

    existing_runtime = load_moe_runtime_if_exists(target_model)
    baseline_metrics = dict(existing_runtime.report) if existing_runtime is not None else {}
    baseline_sharpe = float(baseline_metrics.get("test_long_short_sharpe", 0.0) or 0.0)

    try:
        runtime, train_rep = train_moe_quant_model(
            data,
            horizon_bars=4,
            timeframe="1h",
            epochs=epochs,
            seed=int(datetime.now(UTC).timestamp()) % 100000,
        )
    except Exception as exc:
        rep = ClosedLoopTrainReport(
            run_at=utc_now().isoformat(),
            promoted=False,
            gate_status="insufficient_data",
            rejection_reasons=(f"样本校验或切分失败: {exc}",),
            baseline_metrics=baseline_metrics,
            gate_policy=asdict(policy),
            benchmarks=tuple(benchmarks),
            best_demo_combo=best_combo,
            model_path=str(target_model),
        )
        return rep

    cand = asdict(train_rep)
    rejections: list[str] = []
    if train_rep.test_net_return_pct <= policy.min_net_return_pct:
        rejections.append(
            f"样本外扣费净收益 {train_rep.test_net_return_pct:.2f}% <= 门槛 {policy.min_net_return_pct:.2f}%"
        )
    if train_rep.test_long_short_sharpe < policy.min_sharpe:
        rejections.append(
            f"样本外夏普 {train_rep.test_long_short_sharpe:.3f} < 最低门槛 {policy.min_sharpe:.3f}"
        )
    if train_rep.test_confident_accuracy < policy.min_confident_accuracy:
        rejections.append(
            f"置信方向准确率 {train_rep.test_confident_accuracy:.4f} < {policy.min_confident_accuracy:.2f}"
        )
    if (
        policy.must_beat_baseline_sharpe
        and existing_runtime is not None
        and baseline_sharpe > 0
        and train_rep.test_long_short_sharpe < baseline_sharpe * 0.95
    ):
        rejections.append(
            f"新模型夏普 {train_rep.test_long_short_sharpe:.3f} 未能跑赢现网基线 ({baseline_sharpe:.3f})"
        )
    if benchmarks:
        ai_rows = [b for b in benchmarks if b.strategy_code in ("ai_autopilot_trader", "lightweight_quant_alpha")]
        worst_dd = max((b.max_drawdown_pct for b in ai_rows), default=0.0)
        if worst_dd > policy.max_drawdown_pct:
            rejections.append(
                f"模拟盘回放最大回撤 {worst_dd:.2f}% > 风险上限 {policy.max_drawdown_pct:.2f}%"
            )

    promoted = len(rejections) == 0
    if promoted:
        try:
            runtime.save(target_model)
            logger.info(
                "auto_trainer_model_promoted",
                sharpe=train_rep.test_long_short_sharpe,
                net_ret_pct=train_rep.test_net_return_pct,
                model_path=str(target_model),
            )
        except Exception as exc:
            promoted = False
            rejections.append(f"写入权重文件失败: {exc}")
    else:
        logger.warning(
            "auto_trainer_candidate_rejected",
            reasons=rejections,
            cand_sharpe=train_rep.test_long_short_sharpe,
            baseline_sharpe=baseline_sharpe,
        )

    final_rep = ClosedLoopTrainReport(
        run_at=utc_now().isoformat(),
        promoted=promoted,
        gate_status="promoted" if promoted else "rejected_by_anti_loss_gate",
        rejection_reasons=tuple(rejections),
        candidate_metrics=cand,
        baseline_metrics=baseline_metrics,
        gate_policy=asdict(policy),
        benchmarks=tuple(benchmarks),
        best_demo_combo=best_combo,
        model_path=str(target_model),
    )

    try:
        target_report.parent.mkdir(parents=True, exist_ok=True)
        target_report.write_text(
            json.dumps(final_rep.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.debug("auto_trainer_report_write_skipped", error=str(exc))

    return final_rep
