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
from collections.abc import Sequence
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
    evaluate_moe_on_datasets,
    get_default_moe_model_path,
    load_moe_runtime_if_exists,
    train_moe_quant_model,
)
from alphalynx_engine.quant.teacher_distill import (
    DEFAULT_PLAYBOOK_PATH,
    distill_quant_playbook,
)

logger = get_logger(__name__)

DEFAULT_REPORT_PATH = Path("deploy/local_runtime/models/auto_trainer_report.json")
DEMO_ARENA_REPORT_PATH = Path("deploy/local_runtime/models/demo_arena_7d.json")


@dataclass(frozen=True, slots=True)
class AntiLossGatePolicy:
    """防亏损模型晋级闸门阈值。"""

    min_net_return_pct: float = 0.0
    min_sharpe: float = 0.80
    max_drawdown_pct: float = 15.0
    min_confident_accuracy: float = 0.52
    min_profit_factor: float = 1.05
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
    timeframe: str = "1h"
    market_type: str = "linear_perp"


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
    distilled_playbook: dict[str, Any] = field(default_factory=dict)
    live_ready: bool = False
    live_certification_reason: str = ""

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
            "distilled_playbook": dict(self.distilled_playbook),
            "live_ready": self.live_ready,
            "live_certification_reason": self.live_certification_reason,
        }


_OKX_TF_MAP: dict[str, str] = {
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "4h": "4H",
}


async def _fetch_okx_rows(
    client: httpx.AsyncClient,
    okx_inst: str,
    *,
    bar: str = "1H",
    target_bars: int = 360,
) -> tuple[list[list[Any]], float]:
    """从 OKX 公共行情抓取多页指定周期历史 K 线（支持全区域直连）及当前资金费率。"""
    collected: dict[int, list[Any]] = {}
    after_ts: str | None = None
    for page in range(11):
        endpoint = (
            "https://www.okx.com/api/v5/market/candles"
            if page == 0
            else "https://www.okx.com/api/v5/market/history-candles"
        )
        params: dict[str, Any] = {"instId": okx_inst, "bar": bar, "limit": 300 if page == 0 else 100}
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
        ("LTC/USDT:USDT", "LTCUSDT"),
        ("XRP/USDT:USDT", "XRPUSDT"),
        ("DOGE/USDT:USDT", "DOGEUSDT"),
        ("AVAX/USDT:USDT", "AVAXUSDT"),
        ("SUI/USDT:USDT", "SUIUSDT"),
        ("LINK/USDT:USDT", "LINKUSDT"),
        ("ADA/USDT:USDT", "ADAUSDT"),
        ("DOT/USDT:USDT", "DOTUSDT"),
    ),
    timeframes: tuple[str, ...] = ("15m", "30m", "1h", "4h"),
    limit: int = 1000,
) -> dict[str, dict[str, Any]]:
    """拉取多币种、多周期（15m/30m/1h/4h）真实 K 线 + 资金费率（OKX 全局直连优先，Binance 备用）。"""
    datasets: dict[str, dict[str, Any]] = {}
    async with httpx.AsyncClient(timeout=12.0) as client:
        for sym, bn_sym in symbols:
            okx_inst = bn_sym.replace("USDT", "-USDT-SWAP")
            for tf in timeframes:
                okx_bar = _OKX_TF_MAP.get(tf, tf)
                ds_key = sym if tf == "1h" else f"{sym}@{tf}"
                try:
                    okx_rows, okx_fr = await _fetch_okx_rows(
                        client, okx_inst, bar=okx_bar, target_bars=limit
                    )
                    if len(okx_rows) >= 180:
                        datasets[ds_key] = {
                            "symbol": sym,
                            "timeframe": tf,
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
                            params={"symbol": bn_sym, "interval": tf, "limit": limit},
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
                    if not isinstance(rows, list) or len(rows) < 180:
                        continue
                    fr_val = 0.0001
                    if not isinstance(r_fr, Exception) and r_fr.status_code == 200 and r_fr.json():
                        fr_val = float(r_fr.json()[-1].get("fundingRate", 0.0001))
                    datasets[ds_key] = {
                        "symbol": sym,
                        "timeframe": tf,
                        "ts_ms": [int(x[0]) for x in rows],
                        "opens": [float(x[1]) for x in rows],
                        "highs": [float(x[2]) for x in rows],
                        "lows": [float(x[3]) for x in rows],
                        "closes": [float(x[4]) for x in rows],
                        "volumes": [float(x[5]) for x in rows],
                        "funding_rates": [fr_val] * len(rows),
                    }
                except Exception as exc:
                    logger.warning(
                        "auto_trainer_fetch_symbol_failed",
                        symbol=sym,
                        timeframe=tf,
                        error=str(exc),
                    )
    return datasets


def _datasets_to_bars(sym: str, data: dict[str, Any], *, timeframe: str = "1h") -> list[NormalizedKline]:
    ts_ms_list = data.get("ts_ms")
    opens = data["opens"]
    highs = data["highs"]
    lows = data["lows"]
    closes = data["closes"]
    volumes = data["volumes"]
    step_sec = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}.get(timeframe, 3600)
    base_dt = datetime.now(UTC) - timedelta(seconds=step_sec * len(closes))
    bars: list[NormalizedKline] = []
    for i in range(len(closes)):
        open_ms = (
            int(ts_ms_list[i])
            if isinstance(ts_ms_list, list) and i < len(ts_ms_list)
            else int((base_dt + timedelta(seconds=step_sec * i)).timestamp() * 1000)
        )
        bars.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol=sym,
                timeframe=timeframe,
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
    """对多策略 × 多交易模式 × 多方向 × 多周期运行小资金高回报模拟盘对比回测。"""
    if not datasets:
        return []
    base_keys = [k for k in datasets if "@" not in k]
    primary_sym = base_keys[0] if base_keys else next(iter(datasets.keys())).split("@", 1)[0]
    bars_by_tf: dict[str, list[NormalizedKline]] = {}
    for tf in ("15m", "30m", "1h", "4h"):
        cand_key = primary_sym if tf == "1h" else f"{primary_sym}@{tf}"
        ds = datasets.get(cand_key) or datasets.get(primary_sym)
        if ds is not None:
            b = _datasets_to_bars(primary_sym, ds, timeframe=tf)
            if len(b) >= 80:
                bars_by_tf[tf] = b
    if not bars_by_tf:
        return []

    engine = BacktestEngine()
    combos: tuple[tuple[str, TradingMode, MarketType, str, Decimal, dict[str, Any]], ...] = (
        ("ai_autopilot_trader", TradingMode.AI_MANAGED, MarketType.LINEAR_PERP, "1h", Decimal("3"), {"allow_short": True}),
        ("ai_autopilot_trader", TradingMode.AGGRESSIVE, MarketType.LINEAR_PERP, "15m", Decimal("4"), {"allow_short": True}),
        ("ai_autopilot_trader", TradingMode.AI_MANAGED, MarketType.LINEAR_PERP, "4h", Decimal("3"), {"allow_short": True}),
        ("ai_autopilot_trader", TradingMode.STEADY, MarketType.SPOT, "1h", Decimal("1"), {"allow_short": False}),
        ("lightweight_quant_alpha", TradingMode.BALANCED, MarketType.LINEAR_PERP, "30m", Decimal("3"), {"allow_short": True}),
        ("lightweight_quant_alpha", TradingMode.AGGRESSIVE, MarketType.LINEAR_PERP, "1h", Decimal("4"), {"allow_short": True}),
        ("lightweight_quant_alpha", TradingMode.BALANCED, MarketType.SPOT, "15m", Decimal("1"), {"allow_short": False}),
        ("ai_regime_switcher", TradingMode.AI_MANAGED, MarketType.LINEAR_PERP, "1h", Decimal("3"), {}),
        ("trend_following", TradingMode.BALANCED, MarketType.LINEAR_PERP, "1h", Decimal("3"), {"allow_short": True}),
        ("trend_following", TradingMode.BALANCED, MarketType.LINEAR_PERP, "4h", Decimal("3"), {"allow_short": True}),
        ("ema_trend", TradingMode.STEADY, MarketType.LINEAR_PERP, "15m", Decimal("2"), {}),
        ("momentum_breakout", TradingMode.AGGRESSIVE, MarketType.LINEAR_PERP, "15m", Decimal("3"), {}),
        ("mean_reversion", TradingMode.STEADY, MarketType.LINEAR_PERP, "15m", Decimal("2"), {}),
        ("rsi_reversion", TradingMode.BALANCED, MarketType.LINEAR_PERP, "15m", Decimal("2"), {}),
        ("spot_grid", TradingMode.STEADY, MarketType.SPOT, "15m", Decimal("1"), {"grid_count": 8, "grid_range_pct": "8", "order_usdt": "25"}),
        ("smart_dca", TradingMode.STEADY, MarketType.SPOT, "1h", Decimal("1"), {"interval_hours": 4, "amount_per_order_usdt": "25"}),
    )
    rows: list[DemoBenchmarkRow] = []
    for strat_code, mode, mtype, tf, lev, params in combos:
        bars = bars_by_tf.get(tf) or next(iter(bars_by_tf.values()))
        try:
            res = await engine.run(
                BacktestConfig(
                    strategy_code=strat_code,
                    strategy_params=params,
                    exchange=ExchangeId.OKX,
                    market_type=mtype,
                    symbol=primary_sym,
                    timeframe=tf,
                    initial_capital_usdt=Decimal("500"),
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
                    timeframe=tf,
                    market_type=mtype.value,
                )
            )
        except Exception as exc:
            logger.warning(
                "demo_benchmark_combo_skipped",
                strategy=strat_code,
                mode=mode.value,
                timeframe=tf,
                error=str(exc),
            )
    rows.sort(key=lambda r: (r.sharpe_ratio, r.total_return_pct), reverse=True)
    return rows


def build_demo_arena_leaderboard(
    bots: Sequence[Any],
    fills: Sequence[Any],
    *,
    window_days: int = 7,
) -> dict[str, Any]:
    """汇总 7 天欧易模拟盘全策略实盘赛马榜，筛选小投入大回报最优赚钱机器人与组合。"""
    now = utc_now()
    cutoff = now - timedelta(days=window_days)

    fills_by_bot: dict[str, list[Any]] = {}
    for f in fills:
        ex_at = getattr(f, "executed_at", None) or getattr(f, "created_at", None)
        if ex_at is not None:
            if ex_at.tzinfo is None:
                ex_at = ex_at.replace(tzinfo=UTC)
            if ex_at < cutoff:
                continue
        fills_by_bot.setdefault(str(getattr(f, "bot_id")), []).append(f)

    rankings: list[dict[str, Any]] = []
    strategy_buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    active_cnt = 0

    for b in bots:
        if getattr(b, "exchange", "") != "okx" or getattr(b, "environment", "") != "demo":
            continue
        status_val = str(getattr(b, "status", ""))
        if status_val in {"running", "paper"}:
            active_cnt += 1

        bid = str(getattr(b, "id"))
        alloc = float(getattr(b, "allocated_equity_usdt", 0) or 0)
        realized = float(getattr(b, "realized_pnl_usdt", 0) or 0)
        unrealized = float(getattr(b, "unrealized_pnl_usdt", 0) or 0)
        fees = abs(float(getattr(b, "total_fees_usdt", 0) or 0))
        funding = float(getattr(b, "total_funding_usdt", 0) or 0)
        mdd = abs(float(getattr(b, "max_drawdown_pct", 0) or 0))
        net_pnl = realized + unrealized - fees + funding
        roi_pct = (net_pnl / alloc * 100.0) if alloc > 0 else 0.0

        bot_fills = fills_by_bot.get(bid, [])
        closing_pnls = [
            float(getattr(f, "realized_pnl", 0) or 0)
            for f in bot_fills
            if float(getattr(f, "realized_pnl", 0) or 0) != 0.0
        ]
        wins = sum(1 for p in closing_pnls if p > 0)
        win_rate = (wins / len(closing_pnls) * 100.0) if closing_pnls else 0.0

        params = dict(getattr(b, "strategy_params", None) or {})
        tf = str(params.get("timeframe") or "1h")
        direction = (
            "spot_long"
            if getattr(b, "market_type", "") == "spot"
            else (
                str(params.get("direction"))
                if params.get("direction")
                else ("long_short" if params.get("allow_short", True) else "long_only")
            )
        )
        small_cap_bonus = 1.15 if 0 < alloc <= 100 else (1.0 if alloc <= 250 else 0.85)
        score = (roi_pct - 0.35 * mdd) * small_cap_bonus + min(len(bot_fills), 20) * 0.05

        row = {
            "bot_id": bid,
            "name": str(getattr(b, "name", "")),
            "status": status_val,
            "market_type": str(getattr(b, "market_type", "")),
            "direction": direction,
            "symbol": str(getattr(b, "symbol", "")),
            "strategy_code": str(getattr(b, "strategy_code", "")),
            "trading_mode": str(getattr(b, "trading_mode", "")),
            "timeframe": tf,
            "allocated_equity_usdt": round(alloc, 2),
            "net_pnl_usdt": round(net_pnl, 4),
            "realized_pnl_usdt": round(realized, 4),
            "unrealized_pnl_usdt": round(unrealized, 4),
            "total_fees_usdt": round(fees, 4),
            "roi_pct": round(roi_pct, 3),
            "max_drawdown_pct": round(mdd, 3),
            "trades_7d": len(bot_fills),
            "win_rate_pct": round(win_rate, 2),
            "arena_score": round(score, 3),
        }
        rankings.append(row)

        bk_key = (row["strategy_code"], row["timeframe"], row["market_type"])
        agg = strategy_buckets.setdefault(
            bk_key,
            {
                "strategy_code": row["strategy_code"],
                "timeframe": row["timeframe"],
                "market_type": row["market_type"],
                "bots": 0,
                "trades_7d": 0,
                "total_alloc": 0.0,
                "total_net_pnl": 0.0,
            },
        )
        agg["bots"] += 1
        agg["trades_7d"] += row["trades_7d"]
        agg["total_alloc"] += alloc
        agg["total_net_pnl"] += net_pnl

    rankings.sort(key=lambda r: (r["trades_7d"] > 0, r["arena_score"], r["roi_pct"]), reverse=True)
    summary_list: list[dict[str, Any]] = []
    for agg in strategy_buckets.values():
        ta = agg["total_alloc"]
        agg_roi = (agg["total_net_pnl"] / ta * 100.0) if ta > 0 else 0.0
        summary_list.append(
            {
                **agg,
                "total_alloc": round(ta, 2),
                "total_net_pnl": round(agg["total_net_pnl"], 4),
                "combined_roi_pct": round(agg_roi, 3),
            }
        )
    summary_list.sort(key=lambda x: (x["combined_roi_pct"], x["trades_7d"]), reverse=True)

    return {
        "window_days": window_days,
        "updated_at": now.isoformat(),
        "total_demo_bots": len(rankings),
        "active_demo_bots": active_cnt,
        "winner_bot": rankings[0] if rankings else None,
        "best_small_cap_combo": summary_list[0] if summary_list else None,
        "rankings": rankings,
        "strategy_summary": summary_list,
    }


async def run_closed_loop_demo_training_and_benchmark(
    *,
    datasets: dict[str, dict[str, Any]] | None = None,
    gate_policy: AntiLossGatePolicy | None = None,
    model_path: Path | None = None,
    report_path: Path | None = None,
    playbook_path: Path | None = None,
    epochs: int = 30,
    demo_arena: dict[str, Any] | None = None,
    llm_client: Any | None = None,
    enable_llm_distill: bool = False,
    force_distill: bool = False,
) -> ClosedLoopTrainReport:
    """运行全策略模拟盘基准 + 低频老师蒸馏 + 候选 MoE 模型同窗口公平防亏损晋级裁决。"""
    policy = gate_policy or AntiLossGatePolicy()
    target_model = model_path or get_default_moe_model_path()
    target_report = report_path or DEFAULT_REPORT_PATH
    target_playbook = playbook_path or DEFAULT_PLAYBOOK_PATH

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

    playbook = await distill_quant_playbook(
        arena_leaderboard=demo_arena,
        benchmarks=[asdict(b) for b in benchmarks],
        llm_client=llm_client,
        enable_llm=enable_llm_distill,
        force_refresh=force_distill,
        playbook_path=target_playbook,
    )

    # 使用同周期对齐的 1h 主执行训练集（12币 × 1000根 = 10,800+ 样本），避免混入 4h 长周期反转导致梯度冲突
    train_data = {k: v for k, v in data.items() if "@" not in k} or data
    existing_runtime = load_moe_runtime_if_exists(target_model)
    baseline_metrics = dict(existing_runtime.report) if existing_runtime is not None else {}
    baseline_sharpe = 0.0
    if existing_runtime is not None:
        try:
            same_split_base = evaluate_moe_on_datasets(
                existing_runtime, train_data, horizon_bars=4, timeframe="1h"
            )
            baseline_metrics = {
                **baseline_metrics,
                "historical_saved_sharpe": baseline_metrics.get("test_long_short_sharpe"),
                **same_split_base,
                "evaluated_on": "current_walkforward_test_split",
            }
            baseline_sharpe = float(same_split_base.get("test_long_short_sharpe", 0.0) or 0.0)
        except Exception:
            baseline_sharpe = float(baseline_metrics.get("test_long_short_sharpe", 0.0) or 0.0)

    distilled_guards = {
        "recommended_min_entry_prob": playbook.recommended_min_entry_prob,
        "recommended_min_signal_score": playbook.recommended_min_signal_score,
        "recommended_min_expected_edge_bps": playbook.recommended_min_expected_edge_bps,
        "recommended_min_hold_bars": playbook.recommended_min_hold_bars,
        "distill_source": playbook.source,
    }

    try:
        runtime, train_rep = await asyncio.to_thread(
            train_moe_quant_model,
            train_data,
            horizon_bars=4,
            timeframe="1h",
            epochs=epochs,
            seed=int(datetime.now(UTC).timestamp()) % 100000,
            teacher_prior_gates=playbook.prior_vector(),
            deepseek_quant_audit=playbook.reasoning_summary_zh,
            distilled_guards=distilled_guards,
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
            distilled_playbook=playbook.to_dict(),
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
    if train_rep.test_profit_factor < policy.min_profit_factor:
        rejections.append(
            f"样本外盈亏比 {train_rep.test_profit_factor:.3f} < 最低门槛 {policy.min_profit_factor:.2f}"
        )
    if train_rep.test_max_drawdown_pct > policy.max_drawdown_pct:
        rejections.append(
            f"样本外模型回撤 {train_rep.test_max_drawdown_pct:.2f}% > 上限 {policy.max_drawdown_pct:.2f}%"
        )
    baseline_net = float(baseline_metrics.get("test_net_return_pct", 0.0) or 0.0)
    baseline_pf = float(baseline_metrics.get("test_profit_factor", 1.0) or 1.0)
    if (
        policy.must_beat_baseline_sharpe
        and existing_runtime is not None
        and baseline_sharpe > 0
        and baseline_net > 0
        and baseline_pf >= policy.min_profit_factor
        and train_rep.test_long_short_sharpe < baseline_sharpe * 0.95
    ):
        rejections.append(
            f"新模型夏普 {train_rep.test_long_short_sharpe:.3f} 未能跑赢同窗口现网基线 ({baseline_sharpe:.3f})"
        )
    if benchmarks:
        ai_rows = [b for b in benchmarks if b.strategy_code in ("ai_autopilot_trader", "lightweight_quant_alpha")]
        worst_dd = max((b.max_drawdown_pct for b in ai_rows), default=0.0)
        if worst_dd > policy.max_drawdown_pct:
            rejections.append(
                f"模拟盘回放最大回撤 {worst_dd:.2f}% > 风险上限 {policy.max_drawdown_pct:.2f}%"
            )

    promoted = len(rejections) == 0
    # 实盘准入严苛认证：样本量、样本外准确率/夏普与模拟盘AI实盘净盈利均达标才允许独立实盘
    demo_ai_rows = [
        r
        for r in ((demo_arena or {}).get("rankings") or [])
        if str(r.get("strategy_code", "")) in ("ai_autopilot_trader", "lightweight_quant_alpha")
    ]
    demo_ai_net = sum(float(r.get("net_pnl_usdt", 0.0) or 0.0) for r in demo_ai_rows)
    live_ready = (
        promoted
        and train_rep.total_samples >= 8000
        and train_rep.test_samples >= 1000
        and train_rep.test_confident_accuracy >= 0.65
        and train_rep.test_long_short_sharpe >= 2.5
        and len(demo_ai_rows) > 0
        and demo_ai_net > 0.0
    )
    if live_ready:
        live_cert_reason = "已通过大样本与模拟盘正向收益双重认证，可独立用于实盘"
    else:
        live_cert_reason = (
            f"自研模型尚在模拟盘训练验证期（总样本 {train_rep.total_samples}/8000、"
            f"测试样本 {train_rep.test_samples}/1000、模拟盘AI净收益 {demo_ai_net:+.2f}U），"
            "实盘阶段仅作特征辅助，主决策由 DeepSeek 守护"
        )
    cand["live_ready"] = live_ready
    cand["live_certification_reason"] = live_cert_reason
    if isinstance(runtime.report, dict):
        runtime.report["live_ready"] = live_ready
        runtime.report["live_certification_reason"] = live_cert_reason

    if promoted:
        try:
            runtime.save(target_model)
            logger.info(
                "auto_trainer_model_promoted",
                sharpe=train_rep.test_long_short_sharpe,
                net_ret_pct=train_rep.test_net_return_pct,
                distill_source=playbook.source,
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
        distilled_playbook=playbook.to_dict(),
        live_ready=live_ready,
        live_certification_reason=live_cert_reason,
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
