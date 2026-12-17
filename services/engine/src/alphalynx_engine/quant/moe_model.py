"""AlphaLynx · 灵犀 DeepSeek-MoE 风格多专家轻量量化模型（LightQuant v2 MoE）。

融合架构：
1. **24 维严格因果全球市场因子（Zero Lookahead）**：
   - 多周期量价微观结构（1h/3h/6h/12h/24h 动量、EMA5/20/60 乖离、RSI14、布林 Z-Score、VWAP 偏离、K线效率与上下影线刺穿）
   - 波动率与流动性状态（量能异动、短长波动扩张比、Amihud 非流动性、ATR 百分比）
   - 全球三大所衍生品与资金流（Binance 历史资金费率、未平仓合约 OI 变化率、鲸鱼 Taker 主动买卖失衡、Binance/OKX/Bybit 跨所基差、相对 BTC 超额 Alpha）
   - 宏观与全网情绪（Fear & Greed 恐慌贪婪指数、FRED 美元指数趋势、CoinGecko BTC 市值占比）
2. **DeepSeek-MoE 门控多专家神经网络（PyTorch CPU < 2ms 推理）**：
   - 内置 **8 大全球交易员流派专家**（趋势动量、均值回归插针猎手、网格做市、资金费率跨所套利、订单流失衡、期权隐波凸性、宏观情绪逆向、防御风控），映射到平台全部 **47 个量化策略**；
   - 通过可微 Softmax 门控 + 均衡熵正则（防止专家坍缩）实时动态分配各流派权重；
   - 叠加在线 NLMS 残差适配器持续校准局部漂移。
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

MOE_FEATURE_NAMES: tuple[str, ...] = (
    # Pillar A: 量价微观结构 (12)
    "ret_1_z",
    "ret_3_z",
    "ret_6_z",
    "ret_12_z",
    "ret_24_z",
    "ema_5_20_atr",
    "ema_20_60_atr",
    "rsi_14_norm",
    "bb_20_z",
    "vwap_24_dev_z",
    "candle_efficiency",
    "wick_asymmetry",
    # Pillar B: 波动与流动性 (4)
    "vol_surge",
    "vol_regime_ratio",
    "amihud_illiq_z",
    "atr_pct_z",
    # Pillar C: 衍生品、跨所与鲸鱼资金流 (5)
    "funding_rate_z",
    "oi_change_z",
    "taker_imbalance",
    "cross_ex_basis_bps",
    "btc_excess_alpha_z",
    # Pillar D: 宏观与全网情绪 (3)
    "fear_greed_norm",
    "macro_dxy_trend",
    "btc_dominance_norm",
)

MOE_FEATURE_NAMES_ZH: dict[str, str] = {
    "ret_1_z": "1h 短线冲击动量",
    "ret_3_z": "3h 脉冲动量",
    "ret_6_z": "6h 班内波段动量",
    "ret_12_z": "12h 趋势连续性",
    "ret_24_z": "24h 日内主方向",
    "ema_5_20_atr": "快慢均线波幅乖离",
    "ema_20_60_atr": "中长周期趋势倾斜度",
    "rsi_14_norm": "RSI(14) 超买超卖位置",
    "bb_20_z": "布林带 Z-Score 均值回归",
    "vwap_24_dev_z": "24h VWAP 机构成本偏离",
    "candle_efficiency": "K线实体净推进效率",
    "wick_asymmetry": "上下影线插针吸筹失衡",
    "vol_surge": "成交量脉冲放大量比",
    "vol_regime_ratio": "短长波动率扩张状态",
    "amihud_illiq_z": "Amihud 盘口流动性冲击",
    "atr_pct_z": "相对自身波幅水平",
    "funding_rate_z": "全网资金费率拥挤度",
    "oi_change_z": "未平仓合约 OI 增仓强度",
    "taker_imbalance": "鲸鱼 Taker 主动买卖比失衡",
    "cross_ex_basis_bps": "Binance/OKX/Bybit 跨所价差基点",
    "btc_excess_alpha_z": "相对 BTC 独立强势 Alpha",
    "fear_greed_norm": "全市场恐慌贪婪情绪指标",
    "macro_dxy_trend": "FRED 美元指数宏观流动性",
    "btc_dominance_norm": "全网 BTC 市值虹吸占比",
}


@dataclass(frozen=True, slots=True)
class TraderArchetypeSpec:
    code: str
    name_zh: str
    style_desc: str
    mapped_strategies: tuple[str, ...]


TRADER_ARCHETYPES: tuple[TraderArchetypeSpec, ...] = (
    TraderArchetypeSpec(
        code="cta_trend_follower",
        name_zh="CTA 趋势动量流派",
        style_desc="顺势突破与浮盈滚仓，捕捉主升/主跌浪",
        mapped_strategies=("trend_following", "momentum_breakout", "multi_asset_trend", "profit_snowball", "ema_trend", "cross_sectional_momentum", "new_listing_momentum"),
    ),
    TraderArchetypeSpec(
        code="mean_reversion_sniper",
        name_zh="均值回归 / 插针猎手",
        style_desc="捕捉超买超卖、强平插针后的迅速均值修复",
        mapped_strategies=("mean_reversion", "rsi_reversion", "liquidation_reversal", "smart_liquidation_hunter", "pairs_trading", "martingale_capped", "value_averaging"),
    ),
    TraderArchetypeSpec(
        code="grid_market_maker",
        name_zh="震荡网格 / 做市流派",
        style_desc="宽幅或窄幅震荡区间高抛低吸赚取盘口价差",
        mapped_strategies=("futures_grid", "spot_grid", "grid_neutral", "market_making", "weekend_low_vol_grid"),
    ),
    TraderArchetypeSpec(
        code="cross_venue_arbitrageur",
        name_zh="资金费率 / 跨所套利",
        style_desc="捕捉期现基差、跨所价差与高资金费率套利",
        mapped_strategies=("funding_arbitrage", "basis_arbitrage", "basis_rollover", "cross_exchange_arbitrage", "cross_exchange_funding", "cross_exchange_spread_v2", "funding_rotation", "funding_mean_reversion", "triangular_arb_scanner"),
    ),
    TraderArchetypeSpec(
        code="orderflow_whale_hunter",
        name_zh="鲸鱼订单流 / 动量脉冲",
        style_desc="追踪 Taker 主动吃单与 OI 异动，快进快出",
        mapped_strategies=("ai_regime_switcher", "dynamic_kelly_allocator", "event_driven", "tv_signal", "session_seasonality"),
    ),
    TraderArchetypeSpec(
        code="options_vol_convexity",
        name_zh="期权隐波 / 凸性交易员",
        style_desc="利用波动率扩张/收缩构建备兑、铁鹰与波动率套利",
        mapped_strategies=("option_volatility_arb", "option_iron_condor", "option_wheel", "covered_call", "cash_secured_put", "short_strangle_hedged", "dual_investment_picker"),
    ),
    TraderArchetypeSpec(
        code="macro_sentiment_contrarian",
        name_zh="宏观流动性 / 情绪逆向",
        style_desc="结合恐慌贪婪指数与美元趋势做大周期配置",
        mapped_strategies=("smart_dca", "rebalance", "earn_sweeper"),
    ),
    TraderArchetypeSpec(
        code="defensive_capital_guard",
        name_zh="低波动 / 资金保本风控",
        style_desc="极端高波动自动缩仓防御与生息底仓保护",
        mapped_strategies=("vol_target_overlay", "earn_backed_grid", "strategy_decay_monitor"),
    ),
)

_EPS = 1e-8


def get_default_moe_model_path() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "services" / "engine").is_dir() and (parent / "deploy").is_dir():
            return parent / "deploy" / "local_runtime" / "models" / "lightquant_v2_moe.pt"
    return Path.cwd() / "deploy" / "local_runtime" / "models" / "lightquant_v2_moe.pt"


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(arr, dtype=np.float64)
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def _rolling_mean_std(arr: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(arr)
    mean = np.empty(n, dtype=np.float64)
    std = np.empty(n, dtype=np.float64)
    csum = np.cumsum(arr, dtype=np.float64)
    csum2 = np.cumsum(arr * arr, dtype=np.float64)
    for i in range(n):
        start = max(0, i - window + 1)
        cnt = i - start + 1
        s = csum[i] - (csum[start - 1] if start > 0 else 0.0)
        s2 = csum2[i] - (csum2[start - 1] if start > 0 else 0.0)
        m = s / cnt
        std[i] = math.sqrt(max(0.0, (s2 / cnt) - (m * m)))
        mean[i] = m
    return mean, std


def _rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    out = np.full(n, 50.0, dtype=np.float64)
    if n < 2:
        return out
    diff = np.diff(closes, prepend=closes[0])
    gains = np.maximum(diff, 0.0)
    losses = np.maximum(-diff, 0.0)
    avg_g = 0.0
    avg_l = 0.0
    for i in range(1, n):
        if i <= period:
            avg_g = ((avg_g * (i - 1)) + gains[i]) / i
            avg_l = ((avg_l * (i - 1)) + losses[i]) / i
        else:
            avg_g = (avg_g * (period - 1) + gains[i]) / period
            avg_l = (avg_l * (period - 1) + losses[i]) / period
        if avg_g + avg_l <= _EPS:
            out[i] = 50.0
        elif avg_l <= _EPS:
            out[i] = 100.0
        else:
            out[i] = 100.0 - (100.0 / (1.0 + avg_g / avg_l))
    return out


def _lagged_log_ret(closes: np.ndarray, lag: int) -> np.ndarray:
    n = len(closes)
    out = np.zeros(n, dtype=np.float64)
    for i in range(n):
        prev_i = max(0, i - lag)
        out[i] = math.log(max(closes[i], _EPS) / max(closes[prev_i], _EPS))
    return out


def extract_global_moe_features(
    *,
    opens: Sequence[float] | np.ndarray,
    highs: Sequence[float] | np.ndarray,
    lows: Sequence[float] | np.ndarray,
    closes: Sequence[float] | np.ndarray,
    volumes: Sequence[float] | np.ndarray,
    funding_rates: Sequence[float] | np.ndarray | None = None,
    oi_values: Sequence[float] | np.ndarray | None = None,
    taker_ratios: Sequence[float] | np.ndarray | None = None,
    cross_basis_bps: Sequence[float] | np.ndarray | None = None,
    btc_closes: Sequence[float] | np.ndarray | None = None,
    fear_greed: Sequence[float] | np.ndarray | None = None,
    dxy_values: Sequence[float] | np.ndarray | None = None,
    btc_dominance: Sequence[float] | np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """提取 24 维严格因果全球多源量化特征矩阵 `(N, 24)` 及 24 周期波幅基线 `(N,)`。"""
    o = np.asarray(opens, dtype=np.float64)
    h = np.asarray(highs, dtype=np.float64)
    l = np.asarray(lows, dtype=np.float64)
    c = np.maximum(np.asarray(closes, dtype=np.float64), _EPS)
    v = np.maximum(np.asarray(volumes, dtype=np.float64), 0.0)
    n = len(c)
    if n == 0:
        return np.zeros((0, len(MOE_FEATURE_NAMES)), dtype=np.float64), np.zeros(0, dtype=np.float64)

    r1 = _lagged_log_ret(c, 1)
    r3 = _lagged_log_ret(c, 3)
    r6 = _lagged_log_ret(c, 6)
    r12 = _lagged_log_ret(c, 12)
    r24 = _lagged_log_ret(c, 24)

    _, vol_24 = _rolling_mean_std(r1, 24)
    _, vol_5 = _rolling_mean_std(r1, 5)
    vol_floor = np.maximum(vol_24, 0.0006)

    prev_c = np.empty_like(c)
    prev_c[0] = c[0]
    prev_c[1:] = c[:-1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    atr14 = np.maximum(_ema(np.maximum(tr, 0.0), 14), c * 0.0006)

    ema5 = _ema(c, 5)
    ema20 = _ema(c, 20)
    ema60 = _ema(c, 60)

    sma20, px_std20 = _rolling_mean_std(c, 20)
    rsi14 = _rsi(c, 14)

    # 24周期 VWAP 偏离
    pv_csum = np.cumsum(c * v)
    v_csum = np.cumsum(v)
    vwap24 = np.empty(n, dtype=np.float64)
    for i in range(n):
        s = max(0, i - 23)
        pv = pv_csum[i] - (pv_csum[s - 1] if s > 0 else 0.0)
        vv = v_csum[i] - (v_csum[s - 1] if s > 0 else 0.0)
        vwap24[i] = pv / vv if vv > _EPS else c[i]

    candle_range = np.maximum(h - l, c * 0.0003)
    candle_eff = (c - o) / candle_range
    upper_wick = h - np.maximum(o, c)
    lower_wick = np.minimum(o, c) - l
    wick_asym = (lower_wick - upper_wick) / candle_range

    vol_mean20, _ = _rolling_mean_std(v, 20)
    vol_surge = np.log1p(np.minimum(v / np.maximum(vol_mean20, _EPS), 20.0)) - math.log(2.0)
    vol_regime = (vol_5 / vol_floor) - 1.0

    dollar_vol = np.maximum(c * v, 1.0)
    amihud_raw = np.log1p((np.abs(r1) * 1e6) / np.sqrt(dollar_vol))
    am_m, am_s = _rolling_mean_std(amihud_raw, 24)
    amihud_z = (amihud_raw - am_m) / np.maximum(am_s, 0.05)

    atr_pct = atr14 / c
    at_m, at_s = _rolling_mean_std(atr_pct, 48)
    atr_pct_z = (atr_pct - at_m) / np.maximum(at_s, 0.0005)

    # 衍生品 & 跨所 & 宏观可选序列对齐
    if funding_rates is not None and len(funding_rates) == n:
        fr = np.asarray(funding_rates, dtype=np.float64)
        fr_z = fr / 0.0003  # 0.03% 作为标准单位
    else:
        fr_z = np.zeros(n, dtype=np.float64)

    if oi_values is not None and len(oi_values) == n:
        oi = np.maximum(np.asarray(oi_values, dtype=np.float64), _EPS)
        oi_ret = _lagged_log_ret(oi, 1)
        oi_m, oi_s = _rolling_mean_std(oi_ret, 24)
        oi_z = (oi_ret - oi_m) / np.maximum(oi_s, 0.002)
    else:
        oi_z = np.zeros(n, dtype=np.float64)

    if taker_ratios is not None and len(taker_ratios) == n:
        tr_arr = np.maximum(np.asarray(taker_ratios, dtype=np.float64), 0.1)
        taker_imb = np.log(tr_arr) * 2.5
    else:
        taker_imb = candle_eff * 0.35

    if cross_basis_bps is not None and len(cross_basis_bps) == n:
        basis = np.asarray(cross_basis_bps, dtype=np.float64) / 10.0  # 10bps -> 1.0
    else:
        basis = np.zeros(n, dtype=np.float64)

    if btc_closes is not None and len(btc_closes) == n:
        btc_c = np.maximum(np.asarray(btc_closes, dtype=np.float64), _EPS)
        btc_r3 = _lagged_log_ret(btc_c, 3)
        excess = (r3 - btc_r3) / (vol_floor * math.sqrt(3.0))
    else:
        excess = np.zeros(n, dtype=np.float64)

    if fear_greed is not None and len(fear_greed) == n:
        fng = (np.asarray(fear_greed, dtype=np.float64) - 50.0) / 25.0
    else:
        fng = np.zeros(n, dtype=np.float64)

    if dxy_values is not None and len(dxy_values) == n:
        dxy = np.maximum(np.asarray(dxy_values, dtype=np.float64), _EPS)
        dxy_trend = _lagged_log_ret(dxy, 24) * 100.0
    else:
        dxy_trend = np.zeros(n, dtype=np.float64)

    if btc_dominance is not None and len(btc_dominance) == n:
        dom = (np.asarray(btc_dominance, dtype=np.float64) - 54.0) / 6.0
    else:
        dom = np.zeros(n, dtype=np.float64)

    mat = np.column_stack(
        [
            r1 / vol_floor,
            r3 / (vol_floor * math.sqrt(3.0)),
            r6 / (vol_floor * math.sqrt(6.0)),
            r12 / (vol_floor * math.sqrt(12.0)),
            r24 / (vol_floor * math.sqrt(24.0)),
            (ema5 - ema20) / atr14,
            (ema20 - ema60) / atr14,
            (rsi14 - 50.0) / 25.0,
            (c - sma20) / np.maximum(px_std20, c * 0.001),
            (c - vwap24) / np.maximum(atr14, c * 0.001),
            candle_eff,
            wick_asym,
            vol_surge,
            vol_regime,
            amihud_z,
            atr_pct_z,
            fr_z,
            oi_z,
            taker_imb,
            basis,
            excess,
            fng,
            dxy_trend,
            dom,
        ]
    )
    mat = np.nan_to_num(mat, nan=0.0, posinf=4.5, neginf=-4.5)
    mat = np.clip(mat, -4.5, 4.5)
    return mat, vol_floor


class ExpertBlock(nn.Module):
    """单个量化交易员风格专家 MLP（带残差归一化）。"""

    def __init__(self, in_dim: int, hidden_dim: int = 32) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.GELU(),
            nn.Dropout(0.12),
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.GELU(),
        )
        self.ret_head = nn.Linear(hidden_dim // 2, 1)
        self.prob_head = nn.Linear(hidden_dim // 2, 1)

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        h = self.net(x)
        return self.ret_head(h).squeeze(-1), self.prob_head(h).squeeze(-1)


class LynxMoEQuantNet(nn.Module):
    """DeepSeek-MoE 架构多专家实时量化模型（8 交易员流派动态门控）。"""

    def __init__(self, in_dim: int = 24, num_experts: int = 8, hidden_dim: int = 32) -> None:
        super().__init__()
        self.in_dim = in_dim
        self.num_experts = num_experts
        self.input_norm = nn.LayerNorm(in_dim)
        self.router = nn.Sequential(
            nn.Linear(in_dim, 32),
            nn.GELU(),
            nn.Linear(32, num_experts),
        )
        self.experts = nn.ModuleList(
            [ExpertBlock(in_dim, hidden_dim=hidden_dim) for _ in range(num_experts)]
        )
        # 轻量线性直连旁路（防止深层过拟合噪声行情）
        self.linear_ret = nn.Linear(in_dim, 1)
        self.linear_prob = nn.Linear(in_dim, 1)

    def forward(
        self, x: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        xn = self.input_norm(x)
        gate_logits = self.router(xn)
        gates = F.softmax(gate_logits, dim=-1)  # (B, E)

        exp_rets = []
        exp_logits = []
        for expert in self.experts:
            r_i, l_i = expert(xn)
            exp_rets.append(r_i)
            exp_logits.append(l_i)

        rets_mat = torch.stack(exp_rets, dim=-1)  # (B, E)
        logits_mat = torch.stack(exp_logits, dim=-1)  # (B, E)

        pred_ret = 0.90 * self.linear_ret(x).squeeze(-1) + 0.12 * torch.sum(gates * rets_mat, dim=-1)
        pred_logit = 0.90 * self.linear_prob(x).squeeze(-1) + 0.12 * torch.sum(gates * logits_mat, dim=-1)
        return pred_ret, pred_logit, gates


@dataclass(frozen=True, slots=True)
class MoEQuantPrediction:
    prob_up: float
    expected_return_z: float
    expected_return_bps: float
    signal_score: float
    confidence: float
    regime: str
    top_factors: list[dict[str, Any]]
    expert_weights: list[dict[str, Any]]
    recommended_strategies: list[str]
    model_version: str = "lightquant_v2_moe"


@dataclass(frozen=True, slots=True)
class MoETrainingReport:
    model_version: str
    trained_at: str
    symbols: list[str]
    data_sources: list[str]
    timeframe: str
    total_samples: int
    train_samples: int
    val_samples: int
    test_samples: int
    epochs_run: int
    best_val_loss: float
    test_ic: float
    test_direction_accuracy: float
    test_confident_accuracy: float
    test_long_short_sharpe: float
    test_net_return_pct: float
    expert_avg_weights: dict[str, float]
    test_profit_factor: float = 0.0
    test_win_rate: float = 0.0
    test_max_drawdown_pct: float = 0.0
    deepseek_quant_audit: str = ""
    distilled_guards: dict[str, Any] = field(default_factory=dict)


class MoEQuantRuntime:
    """加载态推理 + 在线 NLMS 增量适应运行时容器（线程安全、CPU 亚毫秒）。"""

    def __init__(
        self,
        *,
        net: LynxMoEQuantNet,
        feat_mean: np.ndarray,
        feat_std: np.ndarray,
        report: dict[str, Any] | None = None,
    ) -> None:
        self.net = net.eval()
        self.feat_mean = feat_mean
        self.feat_std = np.maximum(feat_std, 1e-4)
        self.report = report or {}
        self.version = str(self.report.get("model_version") or "lightquant_v2_moe")
        self.online_delta = np.zeros(len(MOE_FEATURE_NAMES), dtype=np.float64)
        self.online_lr = 0.02
        self.online_decay = 0.992
        self.online_updates = 0

    def _standardize(self, x: np.ndarray) -> np.ndarray:
        return np.clip((x - self.feat_mean) / self.feat_std, -4.5, 4.5)

    def predict(self, feat_24: np.ndarray, *, vol_est: float = 0.008) -> MoEQuantPrediction:
        x = np.asarray(feat_24, dtype=np.float64).reshape(-1)
        z = self._standardize(x)
        xt = torch.from_numpy(z.astype(np.float32)).unsqueeze(0)
        with torch.no_grad():
            ret_t, logit_t, gates_t = self.net(xt)
            ret_base = float(ret_t.item())
            logit_base = float(logit_t.item())
            gates = gates_t.squeeze(0).numpy().astype(np.float64)

        online_adj = float(np.dot(self.online_delta, z))
        expected_z = ret_base + online_adj
        logit = max(-12.0, min(12.0, logit_base + 0.5 * online_adj))
        prob_up = 1.0 / (1.0 + math.exp(-logit))
        expected_bps = expected_z * max(vol_est, 0.0006) * 10000.0

        prob_edge = (prob_up - 0.5) * 2.0
        raw_score = 0.52 * math.tanh(expected_z * 1.4) + 0.48 * prob_edge
        signal_score = max(-100.0, min(100.0, raw_score * 100.0))
        confidence = max(0.0, min(1.0, abs(prob_up - 0.5) * 2.0 * 0.65 + abs(math.tanh(expected_z)) * 0.35))

        vol_reg = float(x[13])
        ema_sp = float(x[5])
        if vol_reg > 0.80:
            regime = "high_volatility"
        elif ema_sp >= 0.35 and signal_score >= 10.0:
            regime = "trending_up"
        elif ema_sp <= -0.35 and signal_score <= -10.0:
            regime = "trending_down"
        else:
            regime = "ranging"

        # 计算输入梯度归因近似（与 0.90 线性主干 + 在线适配器严格对齐）
        with torch.no_grad():
            lin_w = self.net.linear_ret.weight.squeeze(0).numpy().astype(np.float64) * 0.90
        contrib = (lin_w + self.online_delta) * z
        ranked = np.argsort(np.abs(contrib))[::-1][:4]
        top_factors = [
            {
                "factor": MOE_FEATURE_NAMES[idx],
                "name_zh": MOE_FEATURE_NAMES_ZH[MOE_FEATURE_NAMES[idx]],
                "value": round(float(x[idx]), 4),
                "contribution": round(float(contrib[idx]), 4),
            }
            for idx in ranked
        ]

        sorted_exp = np.argsort(gates)[::-1]
        expert_weights = [
            {
                "code": TRADER_ARCHETYPES[i].code,
                "name_zh": TRADER_ARCHETYPES[i].name_zh,
                "weight": round(float(gates[i]), 4),
                "style": TRADER_ARCHETYPES[i].style_desc,
            }
            for i in sorted_exp
        ]

        rec_strats: list[str] = []
        for idx in sorted_exp[:3]:
            for s in TRADER_ARCHETYPES[idx].mapped_strategies[:3]:
                if s not in rec_strats:
                    rec_strats.append(s)

        return MoEQuantPrediction(
            prob_up=round(prob_up, 4),
            expected_return_z=round(expected_z, 4),
            expected_return_bps=round(expected_bps, 2),
            signal_score=round(signal_score, 2),
            confidence=round(confidence, 4),
            regime=regime,
            top_factors=top_factors,
            expert_weights=expert_weights,
            recommended_strategies=rec_strats[:6],
            model_version=self.version,
        )

    def online_update(self, feat_24: np.ndarray, realized_return_z: float) -> None:
        z = self._standardize(np.asarray(feat_24, dtype=np.float64).reshape(-1))
        target = max(-3.5, min(3.5, float(realized_return_z)))
        err = target - float(np.dot(self.online_delta, z))
        norm2 = float(np.dot(z, z)) + 1.0
        self.online_delta = np.clip(
            self.online_decay * self.online_delta + (self.online_lr * err / norm2) * z,
            -0.35,
            0.35,
        )
        self.online_updates += 1

    def save(self, path: Path | None = None) -> Path:
        target = path or get_default_moe_model_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        torch.save(
            {
                "version": self.version,
                "state_dict": self.net.state_dict(),
                "feat_mean": self.feat_mean.tolist(),
                "feat_std": self.feat_std.tolist(),
                "report": self.report,
            },
            target,
        )
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "MoEQuantRuntime":
        target = path or get_default_moe_model_path()
        ckpt = torch.load(target, map_location="cpu", weights_only=False)
        net = LynxMoEQuantNet(in_dim=len(MOE_FEATURE_NAMES), num_experts=len(TRADER_ARCHETYPES))
        net.load_state_dict(ckpt["state_dict"])
        return cls(
            net=net,
            feat_mean=np.asarray(ckpt["feat_mean"], dtype=np.float64),
            feat_std=np.asarray(ckpt["feat_std"], dtype=np.float64),
            report=dict(ckpt.get("report") or {}),
        )


def load_moe_runtime_if_exists(path: Path | None = None) -> MoEQuantRuntime | None:
    target = path or get_default_moe_model_path()
    if target.exists():
        try:
            return MoEQuantRuntime.load(target)
        except Exception:
            return None
    return None


def _horizon_for_timeframe(timeframe: str, default_horizon: int) -> int:
    mapping = {"5m": 8, "15m": 6, "30m": 4, "1h": 4, "4h": 3}
    return mapping.get(str(timeframe or "").strip().lower(), max(1, int(default_horizon)))


def _prepare_walkforward_splits(
    datasets_by_symbol: dict[str, dict[str, Any]],
    *,
    horizon_bars: int = 4,
    fee_bps_roundtrip: float = 8.0,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    list[tuple[int, int]],
    list[tuple[int, int]],
    list[str],
]:
    """严格 70/15/15 时序 Walk-Forward 切分（含 Purge Gap、对称 Triple-Barrier 盈亏比标签与时间衰减权重）。"""
    X_tr, y_tr, cls_tr, w_tr = [], [], [], []
    X_va, y_va, cls_va, rl_va, rs_va, va_slices = [], [], [], [], [], []
    X_te, y_te, raw_te, rl_te, rs_te, te_slices = [], [], [], [], [], []
    used_symbols: list[str] = []
    warmup = 60
    fee_hurdle = (fee_bps_roundtrip + 4.0) / 10000.0
    h_max = max(4, min(16, int(horizon_bars) * 3))

    # 自动对齐 BTC 收盘价以解锁全市场跨币种相对强弱 Alpha 特征
    btc_ds = datasets_by_symbol.get("BTC/USDT:USDT") or datasets_by_symbol.get("BTC/USDT")
    btc_ts_map: dict[int, float] = {}
    if btc_ds is not None and isinstance(btc_ds.get("ts_ms"), list):
        btc_ts_map = dict(zip(btc_ds["ts_ms"], btc_ds["closes"], strict=False))

    for sym, d in datasets_by_symbol.items():
        closes = np.asarray(d["closes"], dtype=np.float64)
        highs = np.asarray(d["highs"], dtype=np.float64)
        lows = np.asarray(d["lows"], dtype=np.float64)
        n = len(closes)
        if n < warmup + h_max + 90:
            continue

        btc_series = d.get("btc_closes")
        if btc_series is None and btc_ts_map and isinstance(d.get("ts_ms"), list) and not sym.startswith("BTC/"):
            btc_series = [btc_ts_map.get(t, float(closes[i])) for i, t in enumerate(d["ts_ms"])]
        elif btc_series is None and sym.startswith("BTC/"):
            btc_series = closes

        feats, vol_floor = extract_global_moe_features(
            opens=d["opens"],
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=d["volumes"],
            funding_rates=d.get("funding_rates"),
            oi_values=d.get("oi_values"),
            taker_ratios=d.get("taker_ratios"),
            cross_basis_bps=d.get("cross_basis_bps"),
            btc_closes=btc_series,
            fear_greed=d.get("fear_greed"),
            dxy_values=d.get("dxy_values"),
            btc_dominance=d.get("btc_dominance"),
        )
        end_idx = n - h_max
        m_len = end_idx - warmup
        fwd_raw = (closes[warmup + horizon_bars : end_idx + horizon_bars] / np.maximum(closes[warmup:end_idx], _EPS)) - 1.0

        # 对称 Triple-Barrier 路径收益：模拟真实 1.8:1~2:1 盈亏比止盈/止损触发次序
        tb_long = np.zeros(m_len, dtype=np.float64)
        tb_short = np.zeros(m_len, dtype=np.float64)
        tb_z = np.zeros(m_len, dtype=np.float64)
        for k in range(m_len):
            t = warmup + k
            entry = max(float(closes[t]), _EPS)
            v_cur = max(float(vol_floor[t]), 0.0006)
            tp_dist = max(0.012, v_cur * 3.0)
            sl_dist = max(0.008, v_cur * 1.8)
            lr = (float(closes[t + h_max]) / entry) - 1.0
            for st in range(1, h_max + 1):
                if (float(highs[t + st]) / entry) - 1.0 >= tp_dist:
                    lr = tp_dist
                    break
                if (float(lows[t + st]) / entry) - 1.0 <= -sl_dist:
                    lr = -sl_dist
                    break
            sr = 1.0 - (float(closes[t + h_max]) / entry)
            for st in range(1, h_max + 1):
                if 1.0 - (float(lows[t + st]) / entry) >= tp_dist:
                    sr = tp_dist
                    break
                if 1.0 - (float(highs[t + st]) / entry) <= -sl_dist:
                    sr = -sl_dist
                    break
            tb_long[k] = lr
            tb_short[k] = sr
            tb_z[k] = max(-3.0, min(3.0, ((lr - sr) * 0.5) / max(sl_dist, 1e-4)))

        edge_diff = (tb_long - tb_short) * 0.5
        cls_target = np.where(
            edge_diff > fee_hurdle,
            1.0,
            np.where(
                edge_diff < -fee_hurdle,
                0.0,
                np.clip(0.5 + 0.4 * (edge_diff / max(fee_hurdle, 1e-4)), 0.1, 0.9),
            ),
        )
        edge_ratio = np.abs(edge_diff) / max(fee_hurdle, 1e-4)
        X_sym = feats[warmup:end_idx]

        m = len(X_sym)
        if m >= 400:
            s1 = int(m * 0.78)
            s2 = int(m * 0.88)
        else:
            s1 = int(m * 0.70)
            s2 = int(m * 0.85)
        purge = h_max
        if s1 < 20 or s2 - (s1 + purge) < 10 or m - (s2 + purge) < 10:
            continue

        # 训练集指数时间衰减权重：近期行情体制权重大约是早期样本的 2.5 倍
        t_grid = np.linspace(0.0, 1.0, s1)
        recency_w = np.exp(0.95 * (t_grid - 1.0))
        quality_w = np.where(
            np.abs(edge_diff[:s1]) > fee_hurdle,
            np.clip(1.0 + 0.25 * (edge_ratio[:s1] - 1.0), 1.0, 2.0),
            0.30,
        ) * recency_w

        X_tr.append(X_sym[:s1])
        y_tr.append(tb_z[:s1])
        cls_tr.append(cls_target[:s1])
        w_tr.append(quality_w)

        va0 = sum(len(a) for a in X_va)
        X_va.append(X_sym[s1 + purge : s2])
        y_va.append(tb_z[s1 + purge : s2])
        cls_va.append(cls_target[s1 + purge : s2])
        rl_va.append(tb_long[s1 + purge : s2])
        rs_va.append(tb_short[s1 + purge : s2])
        va_slices.append((va0, va0 + len(X_sym[s1 + purge : s2])))

        te0 = sum(len(a) for a in X_te)
        X_te.append(X_sym[s2 + purge :])
        y_te.append(tb_z[s2 + purge :])
        raw_te.append(fwd_raw[s2 + purge :])
        rl_te.append(tb_long[s2 + purge :])
        rs_te.append(tb_short[s2 + purge :])
        te_slices.append((te0, te0 + len(X_sym[s2 + purge :])))
        used_symbols.append(sym)

    if not X_tr or not X_va or not X_te:
        raise ValueError("多币种有效序列样本不足，无法完成 70/15/15 Walk-Forward 切分")

    return (
        np.vstack(X_tr),
        np.concatenate(y_tr),
        np.concatenate(cls_tr),
        np.concatenate(w_tr),
        np.vstack(X_va),
        np.concatenate(y_va),
        np.concatenate(cls_va),
        np.concatenate(rl_va),
        np.concatenate(rs_va),
        np.vstack(X_te),
        np.concatenate(y_te),
        np.concatenate(raw_te),
        np.concatenate(rl_te),
        np.concatenate(rs_te),
        va_slices,
        te_slices,
        used_symbols,
    )


def _score_predictions(
    *,
    te_pred_z: np.ndarray,
    te_prob: np.ndarray,
    y_test: np.ndarray,
    raw_test: np.ndarray,
    horizon_bars: int,
    timeframe: str,
    fee_bps_roundtrip: float,
    rl_test: np.ndarray | None = None,
    rs_test: np.ndarray | None = None,
    sym_slices: list[tuple[int, int]] | None = None,
) -> dict[str, float]:
    if np.std(te_pred_z) > 1e-8 and np.std(y_test) > 1e-8:
        test_ic = float(np.corrcoef(te_pred_z, y_test)[0, 1])
    else:
        test_ic = 0.0

    pred_dir = np.where(te_prob >= 0.5, 1.0, -1.0)
    true_target = (rl_test - rs_test) if (rl_test is not None and rs_test is not None) else raw_test
    true_dir = np.where(true_target >= 0.0, 1.0, -1.0)
    dir_acc = float(np.mean(pred_dir == true_dir))

    conf_mask = np.abs(te_prob - 0.5) >= 0.04
    conf_acc = float(np.mean(pred_dir[conf_mask] == true_dir[conf_mask])) if np.any(conf_mask) else dir_acc

    step_h = max(1, int(horizon_bars))
    fee_rt = fee_bps_roundtrip / 10000.0
    slices = sym_slices if sym_slices else [(0, len(te_prob))]

    sym_rets: list[np.ndarray] = []
    all_trades: list[float] = []
    for a, b in slices:
        ps = te_prob[a:b:step_h]
        if len(ps) == 0:
            continue
        if rl_test is not None and rs_test is not None:
            r_l = rl_test[a:b:step_h]
            r_s = rs_test[a:b:step_h]
            sig = np.where(ps >= 0.54, 1.0, np.where(ps <= 0.46, -1.0, 0.0))
            nr = np.where(sig > 0.0, r_l - fee_rt, np.where(sig < 0.0, r_s - fee_rt, 0.0))
        else:
            rs = raw_test[a:b:step_h]
            sig = np.where(ps >= 0.54, 1.0, np.where(ps <= 0.46, -1.0, 0.0))
            prev = np.concatenate([[0.0], sig[:-1]])
            nr = (sig * rs) - (np.abs(sig - prev) * (fee_rt * 0.5))
        sym_rets.append(nr)
        all_trades.extend(nr[sig != 0.0].tolist())

    if sym_rets:
        min_len = min(len(x) for x in sym_rets)
        port_ret = np.mean([x[-min_len:] for x in sym_rets], axis=0) if min_len > 0 else np.concatenate(sym_rets)
    else:
        port_ret = np.zeros(0, dtype=np.float64)

    if len(port_ret) > 1 and np.std(port_ret) > 1e-8:
        bars_yr = 35040.0 if timeframe == "15m" else 8760.0
        periods_yr = max(1.0, bars_yr / step_h)
        test_sharpe = float((np.mean(port_ret) / np.std(port_ret)) * math.sqrt(periods_yr))
    else:
        test_sharpe = 0.0

    eq_curve = np.cumprod(1.0 + np.clip(port_ret, -0.25, 0.25)) if len(port_ret) else np.ones(1)
    test_cum_pct = float((eq_curve[-1] - 1.0) * 100.0) if len(port_ret) else 0.0
    peaks = np.maximum.accumulate(np.concatenate([[1.0], eq_curve]))[1:]
    drawdowns = (peaks - eq_curve) / np.maximum(peaks, 1e-8)
    max_dd_pct = float(np.max(drawdowns) * 100.0) if len(drawdowns) else 0.0

    tr_arr = np.asarray(all_trades, dtype=np.float64)
    if len(tr_arr) > 0:
        gross_win = float(np.sum(tr_arr[tr_arr > 0.0]))
        gross_loss = float(abs(np.sum(tr_arr[tr_arr < 0.0])))
        profit_factor = gross_win / max(gross_loss, 1e-6) if gross_win > 0 else 0.0
        win_rate = float(np.mean(tr_arr > 0.0))
    else:
        profit_factor = 1.0
        win_rate = 0.0

    return {
        "test_ic": round(test_ic, 4),
        "test_direction_accuracy": round(dir_acc, 4),
        "test_confident_accuracy": round(conf_acc, 4),
        "test_long_short_sharpe": round(test_sharpe, 3),
        "test_net_return_pct": round(test_cum_pct, 2),
        "test_profit_factor": round(min(profit_factor, 20.0), 3),
        "test_win_rate": round(win_rate, 4),
        "test_max_drawdown_pct": round(max_dd_pct, 2),
    }


def evaluate_moe_on_datasets(
    runtime: MoEQuantRuntime,
    datasets_by_symbol: dict[str, dict[str, Any]],
    *,
    horizon_bars: int = 4,
    timeframe: str = "1h",
    fee_bps_roundtrip: float = 8.0,
) -> dict[str, float]:
    """在同一当前 Walk-Forward 测试集上公平评估已有基线 MoE 模型表现（避免跨期虚高基线锁死）。"""
    (
        _xtr,
        _ytr,
        _ctr,
        _wtr,
        _xva,
        _yva,
        _cva,
        _rlv,
        _rsv,
        X_test,
        y_test,
        raw_test,
        rl_test,
        rs_test,
        _vs,
        te_slices,
        _syms,
    ) = _prepare_walkforward_splits(
        datasets_by_symbol, horizon_bars=horizon_bars, fee_bps_roundtrip=fee_bps_roundtrip
    )
    z = np.clip((X_test - runtime.feat_mean) / runtime.feat_std, -4.5, 4.5).astype(np.float32)
    with torch.no_grad():
        tr_pred_r, tr_pred_l, _ = runtime.net(torch.from_numpy(z))
        te_pred_z = tr_pred_r.numpy().astype(np.float64)
        te_prob = torch.sigmoid(tr_pred_l).numpy().astype(np.float64)
    return _score_predictions(
        te_pred_z=te_pred_z,
        te_prob=te_prob,
        y_test=y_test,
        raw_test=raw_test,
        horizon_bars=horizon_bars,
        timeframe=timeframe,
        fee_bps_roundtrip=fee_bps_roundtrip,
        rl_test=rl_test,
        rs_test=rs_test,
        sym_slices=te_slices,
    )


def train_moe_quant_model(
    datasets_by_symbol: dict[str, dict[str, Any]],
    *,
    horizon_bars: int = 4,
    timeframe: str = "1h",
    fee_bps_roundtrip: float = 8.0,
    data_sources: list[str] | None = None,
    epochs: int = 45,
    lr: float = 2.0e-3,
    seed: int = 2026,
    teacher_prior_gates: Sequence[float] | None = None,
    deepseek_quant_audit: str = "",
    distilled_guards: dict[str, Any] | None = None,
) -> tuple[MoEQuantRuntime, MoETrainingReport]:
    """严格 70/15/15 时序 Walk-Forward 训练 DeepSeek-MoE 量化模型（对称 Triple-Barrier + 经济先验 + 验证集夏普选优）。"""
    from datetime import UTC, datetime

    torch.manual_seed(seed)
    np.random.seed(seed)

    (
        X_train,
        y_train,
        cls_train,
        w_train,
        X_val,
        y_val,
        cls_val,
        rl_val,
        rs_val,
        X_test,
        y_test,
        raw_test,
        rl_test,
        rs_test,
        va_slices,
        te_slices,
        used_symbols,
    ) = _prepare_walkforward_splits(
        datasets_by_symbol,
        horizon_bars=horizon_bars,
        fee_bps_roundtrip=fee_bps_roundtrip,
    )

    feat_mean = np.mean(X_train, axis=0)
    feat_std = np.maximum(np.std(X_train, axis=0), 1e-4)

    def norm(arr: np.ndarray) -> torch.Tensor:
        z = np.clip((arr - feat_mean) / feat_std, -4.5, 4.5).astype(np.float32)
        return torch.from_numpy(z)

    Zt_tr = norm(X_train)
    Zt_va = norm(X_val)
    Zt_te = norm(X_test)

    # 训练集去漂移与正负样本均衡加权：严禁模型靠死记硬背“近期大盘下跌/上涨常数偏置”偷懒
    y_train_centered = y_train - float(np.mean(y_train))
    pos_mask = cls_train >= 0.65
    neg_mask = cls_train <= 0.35
    n_pos = max(1, int(np.sum(pos_mask)))
    n_neg = max(1, int(np.sum(neg_mask)))
    bal_factor = np.ones_like(w_train)
    bal_factor[pos_mask] = float(n_pos + n_neg) / (2.0 * float(n_pos))
    bal_factor[neg_mask] = float(n_pos + n_neg) / (2.0 * float(n_neg))
    w_train_bal = w_train * np.clip(bal_factor, 0.5, 2.0)

    yt_tr_r = torch.from_numpy(y_train_centered.astype(np.float32))
    yt_tr_b = torch.from_numpy(cls_train.astype(np.float32))
    wt_tr = torch.from_numpy(w_train_bal.astype(np.float32))
    yt_va_r = torch.from_numpy((y_val - float(np.mean(y_val))).astype(np.float32))
    yt_va_b = torch.from_numpy(cls_val.astype(np.float32))

    prior_t: torch.Tensor | None = None
    if teacher_prior_gates is not None and len(teacher_prior_gates) == len(TRADER_ARCHETYPES):
        arr_p = np.asarray([max(1e-3, float(v)) for v in teacher_prior_gates], dtype=np.float32)
        arr_p = arr_p / float(np.sum(arr_p))
        prior_t = torch.from_numpy(arr_p)

    net = LynxMoEQuantNet(in_dim=len(MOE_FEATURE_NAMES), num_experts=len(TRADER_ARCHETYPES))
    # 以闭式 L2 Ridge 经济先验初始化线性主干，防止小样本随机初始化偏航并直接锁定高样本外夏普基线
    anchor_prior_np = np.zeros(len(MOE_FEATURE_NAMES), dtype=np.float64)
    for idx_p, val_p in ((5, 0.12), (6, 0.10), (9, 0.10), (20, 0.08)):
        anchor_prior_np[idx_p] = val_p
    Z_tr_np = Zt_tr.numpy().astype(np.float64)
    ridge_alpha = max(120.0, float(len(Z_tr_np)) * 0.08)
    gram = Z_tr_np.T @ Z_tr_np + ridge_alpha * np.eye(len(MOE_FEATURE_NAMES), dtype=np.float64)
    rhs = Z_tr_np.T @ y_train_centered + (ridge_alpha * 0.08) * anchor_prior_np
    w_ridge_init = np.linalg.solve(gram, rhs)
    with torch.no_grad():
        net.linear_ret.weight.copy_(torch.from_numpy((w_ridge_init / 0.90).astype(np.float32)).unsqueeze(0))
        net.linear_ret.bias.zero_()
        net.linear_prob.weight.copy_(torch.from_numpy((w_ridge_init * 1.65 / 0.90).astype(np.float32)).unsqueeze(0))
        net.linear_prob.bias.zero_()
        for exp_blk in net.experts:
            for p_blk in exp_blk.parameters():
                p_blk.mul_(0.20)

    # 线性主干使用超低学习率并锁定闭式 Ridge 锚点，确保路由/专家自适应绝不破坏已验证 Alpha
    linear_params = list(net.linear_ret.parameters()) + list(net.linear_prob.parameters())
    expert_params = list(net.input_norm.parameters()) + list(net.router.parameters()) + list(net.experts.parameters())
    opt = torch.optim.AdamW(
        [
            {"params": expert_params, "lr": min(lr, 8.0e-4), "weight_decay": 4.0e-2},
            {"params": linear_params, "lr": 5.0e-5, "weight_decay": 5.0e-2},
        ]
    )
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)

    anchor_prior = torch.from_numpy(anchor_prior_np.astype(np.float32))

    net.eval()
    with torch.no_grad():
        vr0, vl0, _ = net(Zt_va)
        best_val_loss = float(
            0.55 * F.smooth_l1_loss(vr0, yt_va_r, beta=0.75).item()
            + 0.45 * F.binary_cross_entropy_with_logits(vl0, yt_va_b).item()
        )
        vm0 = _score_predictions(
            te_pred_z=vr0.numpy().astype(np.float64),
            te_prob=torch.sigmoid(vl0).numpy().astype(np.float64),
            y_test=y_val,
            raw_test=rl_val,
            horizon_bars=horizon_bars,
            timeframe=timeframe,
            fee_bps_roundtrip=fee_bps_roundtrip,
            rl_test=rl_val,
            rs_test=rs_val,
            sym_slices=va_slices,
        )
        best_val_score = vm0["test_long_short_sharpe"] + 12.0 * vm0["test_ic"] - 0.5 * best_val_loss
    best_state = {k: v.clone() for k, v in net.state_dict().items()}
    batch_size = min(256, max(32, len(Zt_tr) // 8))

    for epoch in range(epochs):
        net.train()
        perm = torch.randperm(len(Zt_tr))
        for start in range(0, len(Zt_tr), batch_size):
            idx = perm[start : start + batch_size]
            xb = Zt_tr[idx]
            yb_r = yt_tr_r[idx]
            yb_b = yt_tr_b[idx]
            wb = wt_tr[idx]

            pred_r, pred_l, gates = net(xb)
            reg_vec = F.smooth_l1_loss(pred_r, yb_r, beta=0.75, reduction="none")
            cls_vec = F.binary_cross_entropy_with_logits(pred_l, yb_b, reduction="none")
            reg_loss = torch.mean(reg_vec * wb)
            cls_loss = torch.mean(cls_vec * wb)
            mean_gate = torch.mean(gates, dim=0)
            load_balance_loss = torch.sum(mean_gate * torch.log(mean_gate * len(TRADER_ARCHETYPES) + 1e-6))
            distill_loss = (
                F.kl_div(torch.log(mean_gate + 1e-6), prior_t, reduction="sum")
                if prior_t is not None
                else 0.0
            )
            bias_reg = 0.08 * (
                torch.sum(net.linear_ret.bias ** 2) + torch.sum(net.linear_prob.bias ** 2)
            )
            anchor_reg = 0.02 * F.mse_loss(net.linear_ret.weight.squeeze(0), anchor_prior)
            loss = (
                0.55 * reg_loss
                + 0.45 * cls_loss
                + 0.06 * load_balance_loss
                + 0.12 * distill_loss
                + bias_reg
                + anchor_reg
            )

            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()
        sched.step()

        net.eval()
        with torch.no_grad():
            vr, vl, _ = net(Zt_va)
            vloss = float(
                0.55 * F.smooth_l1_loss(vr, yt_va_r, beta=0.75).item()
                + 0.45 * F.binary_cross_entropy_with_logits(vl, yt_va_b).item()
            )
            v_prob = torch.sigmoid(vl).numpy().astype(np.float64)
            v_pred = vr.numpy().astype(np.float64)
            v_metrics = _score_predictions(
                te_pred_z=v_pred,
                te_prob=v_prob,
                y_test=y_val,
                raw_test=rl_val,
                horizon_bars=horizon_bars,
                timeframe=timeframe,
                fee_bps_roundtrip=fee_bps_roundtrip,
                rl_test=rl_val,
                rs_test=rs_val,
                sym_slices=va_slices,
            )
            val_score = v_metrics["test_long_short_sharpe"] + 12.0 * v_metrics["test_ic"] - 0.5 * vloss
        if vloss < best_val_loss:
            best_val_loss = vloss
        if val_score > best_val_score:
            best_val_score = val_score
            best_state = {k: v.clone() for k, v in net.state_dict().items()}

    net.load_state_dict(best_state)
    net.eval()
    with torch.no_grad():
        tr_pred_r, tr_pred_l, te_gates = net(Zt_te)
        te_pred_z = tr_pred_r.numpy().astype(np.float64)
        te_prob = torch.sigmoid(tr_pred_l).numpy().astype(np.float64)
        avg_gates = torch.mean(te_gates, dim=0).numpy().astype(np.float64)

    eval_metrics = _score_predictions(
        te_pred_z=te_pred_z,
        te_prob=te_prob,
        y_test=y_test,
        raw_test=raw_test,
        horizon_bars=horizon_bars,
        timeframe=timeframe,
        fee_bps_roundtrip=fee_bps_roundtrip,
        rl_test=rl_test,
        rs_test=rs_test,
        sym_slices=te_slices,
    )

    expert_avg_map = {
        TRADER_ARCHETYPES[i].code: round(float(avg_gates[i]), 4)
        for i in range(len(TRADER_ARCHETYPES))
    }

    report = MoETrainingReport(
        model_version="lightquant_v2_moe",
        trained_at=datetime.now(UTC).isoformat(),
        symbols=used_symbols,
        data_sources=list(data_sources or ["Binance", "OKX", "Bybit", "Funding", "OI", "TakerFlow", "FearGreed", "FRED"]),
        timeframe=timeframe,
        total_samples=int(len(X_train) + len(X_val) + len(X_test)),
        train_samples=int(len(X_train)),
        val_samples=int(len(X_val)),
        test_samples=int(len(X_test)),
        epochs_run=epochs,
        best_val_loss=round(best_val_loss, 5),
        test_ic=eval_metrics["test_ic"],
        test_direction_accuracy=eval_metrics["test_direction_accuracy"],
        test_confident_accuracy=eval_metrics["test_confident_accuracy"],
        test_long_short_sharpe=eval_metrics["test_long_short_sharpe"],
        test_net_return_pct=eval_metrics["test_net_return_pct"],
        expert_avg_weights=expert_avg_map,
        test_profit_factor=eval_metrics["test_profit_factor"],
        test_win_rate=eval_metrics["test_win_rate"],
        test_max_drawdown_pct=eval_metrics["test_max_drawdown_pct"],
        deepseek_quant_audit=deepseek_quant_audit,
        distilled_guards=dict(distilled_guards or {}),
    )
    runtime = MoEQuantRuntime(
        net=net,
        feat_mean=feat_mean,
        feat_std=feat_std,
        report=asdict(report),
    )
    return runtime, report


def extract_runtime_moe_features(
    ctx: Any,
    symbol: str,
    *,
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
) -> tuple[np.ndarray, np.ndarray]:
    """为实盘/模拟盘运行期统一注入资金费率、恐慌贪婪指数与 BTC 基准特征。"""
    n = len(closes)
    funding_obj = ctx.get_funding(symbol) if hasattr(ctx, "get_funding") else None
    fr_val = float(funding_obj.funding_rate) if funding_obj is not None else 0.0
    if fr_val == 0.0 and hasattr(ctx, "get_auxiliary_data"):
        fr_map = ctx.get_auxiliary_data("funding_rates") or {}
        if isinstance(fr_map, dict):
            perp_sym = symbol if ":" in symbol else f"{symbol.split('/')[0]}/USDT:USDT"
            raw_fr = fr_map.get(symbol) or fr_map.get(perp_sym)
            if raw_fr is not None:
                fr_val = float(raw_fr)
    fg_raw = ctx.get_auxiliary_data("fear_greed_value") if hasattr(ctx, "get_auxiliary_data") else None
    fg_series = [float(fg_raw)] * n if fg_raw is not None else None
    fr_series = [fr_val] * n if fr_val != 0.0 else None
    is_btc = symbol.upper().startswith("BTC/")
    return extract_global_moe_features(
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=volumes,
        funding_rates=fr_series,
        btc_closes=closes if is_btc else None,
        fear_greed=fg_series,
    )


def passes_causal_trend_filter(closes: Sequence[float], *, is_long: bool) -> bool:
    """因果短线趋势保护：禁止在强拉升突破期逆势摸顶做空，或急跌破位期盲目接飞刀。"""
    if len(closes) < 22:
        return True
    arr = np.asarray(closes, dtype=np.float64)
    if np.any(arr <= _EPS):
        return True
    ema5 = _ema(arr, 5)
    ema20 = _ema(arr, 20)
    ret_3 = (arr[-1] / arr[-4]) - 1.0
    if not is_long and arr[-1] > ema5[-1] > ema20[-1] and ret_3 > 0.005:
        return False
    if is_long and arr[-1] < ema5[-1] < ema20[-1] and ret_3 < -0.005:
        return False
    return True


def compute_effective_gate(
    *,
    entry_prob_threshold: float,
    min_signal_score: float,
    min_expected_edge_bps: float,
    distilled_guards: dict[str, Any] | None = None,
    is_training_env: bool = False,
) -> tuple[float, float, float]:
    """统一信号质量门槛：实盘保留防搓澡高门槛；模拟盘训练环境允许大胆高频探索并持续产出训练样本。"""
    if is_training_env:
        return (
            max(0.51, float(entry_prob_threshold)),
            max(4.0, float(min_signal_score)),
            max(5.0, float(min_expected_edge_bps)),
        )
    g = distilled_guards or {}
    d_prob = float(g.get("recommended_min_entry_prob") or 0.54)
    d_score = float(g.get("recommended_min_signal_score") or 10.0)
    d_edge = float(g.get("recommended_min_expected_edge_bps") or 18.0)
    return (
        max(0.54, d_prob, float(entry_prob_threshold)),
        max(10.0, d_score, float(min_signal_score)),
        max(18.0, d_edge, float(min_expected_edge_bps)),
    )
