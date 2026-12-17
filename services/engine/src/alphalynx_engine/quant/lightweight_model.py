"""AlphaLynx 自研轻量实时量化模型（LightQuant v1）。

设计目标：
1. **零外部大模型 Token 消耗、亚毫秒级本地推理**：基于纯 NumPy 矢量化计算，单次 K 线信号推理 < 1ms。
2. **严格因果（Zero Lookahead Bias）特征工程**：仅使用截至当前 Bar 闭合时刻 `t` 的历史量价特征，绝不泄露未来收益。
3. **双头轻量线性/逻辑模型 + 在线增量学习**：
   - **Ridge 回归头**：预测标准化未来收益 `expected_return_z`（并换算为基点 `expected_return_bps`）；
   - **L2 逻辑回归头**：输出校准后的上涨概率 `prob_up ∈ (0, 1)`；
   - **在线 NLMS 残差适配器**：随最新 K 线实时结算收益率（1-bar realized return）执行有界梯度微调与 L2 衰减，自适应行情机制切换而不会灾难性遗忘。
4. **时序 Walk-Forward 样本外校验**：按时间严格切分训练集与验证集（带 Purge Gap），输出样本外 IC（相关系数）、方向准确率与扣费年化夏普比率。
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np

FEATURE_NAMES: tuple[str, ...] = (
    "ret_1_z",
    "ret_3_z",
    "ema_spread_atr",
    "rsi_14_norm",
    "bb_20_z",
    "vol_surge",
    "candle_pressure",
    "vol_regime",
)

FEATURE_NAMES_ZH: dict[str, str] = {
    "ret_1_z": "1周期动量(波动率标准化)",
    "ret_3_z": "3周期短线趋势脉冲",
    "ema_spread_atr": "快慢均线乖离率(EMA5-EMA20)/ATR",
    "rsi_14_norm": "RSI(14) 超买超卖偏离",
    "bb_20_z": "布林带 Z-Score 均值回归位置",
    "vol_surge": "成交量相对均量放大量比",
    "candle_pressure": "K线实体多空微观买压",
    "vol_regime": "短长波动率比值(加速扩张度)",
}

_EPS = 1e-8


def get_default_model_path() -> Path:
    """定位本地训练产出的轻量量化模型权重文件。"""
    here = Path(__file__).resolve()
    # services/engine/src/alphalynx_engine/quant/lightweight_model.py -> repo root is 5 parents up
    for parent in here.parents:
        if (parent / "services" / "engine").is_dir() and (parent / "deploy").is_dir():
            return parent / "deploy" / "local_runtime" / "models" / "lightquant_v1.json"
    return Path.cwd() / "deploy" / "local_runtime" / "models" / "lightquant_v1.json"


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
        var = max(0.0, (s2 / cnt) - (m * m))
        mean[i] = m
        std[i] = math.sqrt(var)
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
            rs = avg_g / avg_l
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def extract_causal_features(
    *,
    opens: Sequence[float] | np.ndarray,
    highs: Sequence[float] | np.ndarray,
    lows: Sequence[float] | np.ndarray,
    closes: Sequence[float] | np.ndarray,
    volumes: Sequence[float] | np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """从 OHLCV 序列提取严格因果的 8 维平稳量化因子与每根 K 线波动率估计。

    返回:
        features: shape `(N, 8)`, 严格满足 `features[t]` 仅依赖索引 `<= t` 的数据
        vol_20: shape `(N,)`, 每根 K 线的 20 周期对数收益率标准差
    """
    o = np.asarray(opens, dtype=np.float64)
    h = np.asarray(highs, dtype=np.float64)
    l = np.asarray(lows, dtype=np.float64)
    c = np.asarray(closes, dtype=np.float64)
    v = np.asarray(volumes, dtype=np.float64)

    n = len(c)
    if n == 0:
        return np.zeros((0, len(FEATURE_NAMES)), dtype=np.float64), np.zeros(0, dtype=np.float64)

    safe_c = np.maximum(c, _EPS)
    prev_c = np.empty_like(safe_c)
    prev_c[0] = safe_c[0]
    prev_c[1:] = safe_c[:-1]
    log_ret_1 = np.log(safe_c / prev_c)

    prev_c3 = np.empty_like(safe_c)
    for i in range(n):
        prev_c3[i] = safe_c[max(0, i - 3)]
    log_ret_3 = np.log(safe_c / prev_c3)

    _, vol_20 = _rolling_mean_std(log_ret_1, 20)
    _, vol_5 = _rolling_mean_std(log_ret_1, 5)
    vol_floor = np.maximum(vol_20, 0.0005)

    ema5 = _ema(safe_c, 5)
    ema20 = _ema(safe_c, 20)

    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    atr14 = np.maximum(_ema(np.maximum(tr, 0.0), 14), safe_c * 0.0005)

    sma20, price_std20 = _rolling_mean_std(safe_c, 20)
    rsi14 = _rsi(safe_c, 14)

    vol_mean20, _ = _rolling_mean_std(np.maximum(v, 0.0), 20)
    vol_ratio_raw = np.maximum(v, 0.0) / np.maximum(vol_mean20, _EPS)

    f0 = log_ret_1 / vol_floor
    f1 = log_ret_3 / (vol_floor * math.sqrt(3.0))
    f2 = (ema5 - ema20) / atr14
    f3 = (rsi14 - 50.0) / 25.0
    f4 = (safe_c - sma20) / np.maximum(price_std20, safe_c * 0.001)
    f5 = np.log1p(np.minimum(vol_ratio_raw, 20.0)) - math.log(2.0)
    f6 = (safe_c - o) / np.maximum(h - l, safe_c * 0.0003)
    f7 = (vol_5 / vol_floor) - 1.0

    mat = np.column_stack([f0, f1, f2, f3, f4, f5, f6, f7])
    mat = np.nan_to_num(mat, nan=0.0, posinf=4.0, neginf=-4.0)
    mat = np.clip(mat, -4.0, 4.0)
    return mat, vol_floor


@dataclass(frozen=True, slots=True)
class LightQuantPrediction:
    """轻量量化模型单次推理结果（含方向概率、预期收益基点、信号强弱与中文因子归因）。"""

    prob_up: float
    expected_return_z: float
    expected_return_bps: float
    signal_score: float  # -100 .. +100
    confidence: float  # 0.0 .. 1.0
    regime: str  # trending_up | trending_down | ranging | high_volatility
    top_factors: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class QuantTrainingReport:
    """时序 Walk-Forward 样本外训练评估报告。"""

    model_version: str
    trained_at: str
    symbols: list[str]
    timeframe: str
    total_samples: int
    train_samples: int
    val_samples: int
    ridge_alpha: float
    oos_ic: float
    oos_direction_accuracy: float
    oos_confident_accuracy: float
    oos_long_short_sharpe: float
    oos_cumulative_return_pct: float
    feature_importance: dict[str, float]


@dataclass
class LightQuantModel:
    """基于 Ridge + Logistic + 在线 NLMS 自适应的轻量实时量化模型。"""

    version: str = "lightquant_v1"
    feature_names: tuple[str, ...] = FEATURE_NAMES
    feat_mean: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURE_NAMES), dtype=np.float64))
    feat_std: np.ndarray = field(default_factory=lambda: np.ones(len(FEATURE_NAMES), dtype=np.float64))
    ridge_weights: np.ndarray = field(
        # 经过量纲校准的默认先验权重（确保无外部权重文件时单元测试亦可合理工作）
        default_factory=lambda: np.array([0.08, 0.14, 0.22, -0.06, -0.05, 0.09, 0.11, 0.04], dtype=np.float64)
    )
    ridge_bias: float = 0.0
    cls_weights: np.ndarray = field(
        default_factory=lambda: np.array([0.15, 0.28, 0.42, -0.10, -0.08, 0.18, 0.22, 0.06], dtype=np.float64)
    )
    cls_bias: float = 0.0
    online_delta: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURE_NAMES), dtype=np.float64))
    online_lr: float = 0.025
    online_decay: float = 0.992
    online_updates: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def _standardize(self, x: np.ndarray) -> np.ndarray:
        safe_std = np.maximum(self.feat_std, 1e-4)
        z = (x - self.feat_mean) / safe_std
        return np.clip(z, -4.5, 4.5)

    def predict(self, feature_vec: np.ndarray, *, vol_est: float = 0.008) -> LightQuantPrediction:
        """单根 K 线亚毫秒推理，返回上涨概率、预期收益及多维归因。"""
        x = np.asarray(feature_vec, dtype=np.float64).reshape(-1)
        z = self._standardize(x)

        eff_ridge_w = self.ridge_weights + self.online_delta
        expected_z = float(np.dot(eff_ridge_w, z) + self.ridge_bias)

        logit = float(np.dot(self.cls_weights + 0.5 * self.online_delta, z) + self.cls_bias)
        logit = max(-12.0, min(12.0, logit))
        prob_up = 1.0 / (1.0 + math.exp(-logit))

        expected_bps = float(expected_z * max(vol_est, 0.0005) * 10000.0)
        # 综合回归幅度与方向概率，映射到 -100..+100
        prob_edge = (prob_up - 0.5) * 2.0  # -1..+1
        raw_score = 0.55 * math.tanh(expected_z * 1.35) + 0.45 * prob_edge
        signal_score = max(-100.0, min(100.0, raw_score * 100.0))
        confidence = max(0.0, min(1.0, abs(prob_up - 0.5) * 2.0 * 0.7 + abs(math.tanh(expected_z)) * 0.3))

        # 判别轻量状态机
        vol_reg = float(x[7]) if len(x) >= 8 else 0.0
        ema_sp = float(x[2]) if len(x) >= 3 else 0.0
        if vol_reg > 0.75:
            regime = "high_volatility"
        elif ema_sp >= 0.35 and signal_score >= 12.0:
            regime = "trending_up"
        elif ema_sp <= -0.35 and signal_score <= -12.0:
            regime = "trending_down"
        else:
            regime = "ranging"

        contrib = eff_ridge_w * z
        ranked_idx = np.argsort(np.abs(contrib))[::-1][:3]
        top_factors = [
            {
                "factor": self.feature_names[idx],
                "name_zh": FEATURE_NAMES_ZH.get(self.feature_names[idx], self.feature_names[idx]),
                "value": round(float(x[idx]), 4),
                "contribution": round(float(contrib[idx]), 4),
            }
            for idx in ranked_idx
        ]

        return LightQuantPrediction(
            prob_up=round(prob_up, 4),
            expected_return_z=round(expected_z, 4),
            expected_return_bps=round(expected_bps, 2),
            signal_score=round(signal_score, 2),
            confidence=round(confidence, 4),
            regime=regime,
            top_factors=top_factors,
        )

    def online_update(
        self,
        feature_vec: np.ndarray,
        realized_return_z: float,
    ) -> None:
        """实时 NLMS 在线增量学习：利用上一根已结算 K 线的真实收益持续校准局部漂移。"""
        x = np.asarray(feature_vec, dtype=np.float64).reshape(-1)
        z = self._standardize(x)
        target = max(-3.5, min(3.5, float(realized_return_z)))
        pred = float(np.dot(self.ridge_weights + self.online_delta, z) + self.ridge_bias)
        err = target - pred
        norm2 = float(np.dot(z, z)) + 1.0
        step = (self.online_lr * err / norm2) * z
        self.online_delta = np.clip(self.online_decay * self.online_delta + step, -0.35, 0.35)
        self.online_updates += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "feature_names": list(self.feature_names),
            "feat_mean": [round(float(v), 8) for v in self.feat_mean],
            "feat_std": [round(float(v), 8) for v in self.feat_std],
            "ridge_weights": [round(float(v), 8) for v in self.ridge_weights],
            "ridge_bias": round(float(self.ridge_bias), 8),
            "cls_weights": [round(float(v), 8) for v in self.cls_weights],
            "cls_bias": round(float(self.cls_bias), 8),
            "online_lr": self.online_lr,
            "online_decay": self.online_decay,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LightQuantModel":
        return cls(
            version=str(payload.get("version") or "lightquant_v1"),
            feature_names=tuple(payload.get("feature_names") or FEATURE_NAMES),
            feat_mean=np.asarray(payload["feat_mean"], dtype=np.float64),
            feat_std=np.asarray(payload["feat_std"], dtype=np.float64),
            ridge_weights=np.asarray(payload["ridge_weights"], dtype=np.float64),
            ridge_bias=float(payload.get("ridge_bias", 0.0)),
            cls_weights=np.asarray(payload["cls_weights"], dtype=np.float64),
            cls_bias=float(payload.get("cls_bias", 0.0)),
            online_lr=float(payload.get("online_lr", 0.025)),
            online_decay=float(payload.get("online_decay", 0.992)),
            metadata=dict(payload.get("metadata") or {}),
        )

    def save(self, path: Path | None = None) -> Path:
        target = path or get_default_model_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "LightQuantModel":
        target = path or get_default_model_path()
        payload = json.loads(target.read_text(encoding="utf-8"))
        return cls.from_dict(payload)


def load_or_default_model(path: Path | None = None) -> LightQuantModel:
    """加载已训练的模型权重；若尚未训练落盘则安全回退至量纲先验权重。"""
    target = path or get_default_model_path()
    if target.exists():
        try:
            return LightQuantModel.load(target)
        except Exception:
            pass
    return LightQuantModel()


def _fit_ridge(X: np.ndarray, y: np.ndarray, alpha: float) -> tuple[np.ndarray, float]:
    n, d = X.shape
    y_mean = float(np.mean(y))
    y_c = y - y_mean
    x_mean = np.mean(X, axis=0)
    X_c = X - x_mean
    gram = X_c.T @ X_c + alpha * np.eye(d, dtype=np.float64)
    w = np.linalg.solve(gram, X_c.T @ y_c)
    b = y_mean - float(np.dot(x_mean, w))
    return w, b


def _fit_logistic_l2(
    X: np.ndarray,
    y_bin: np.ndarray,
    l2: float = 25.0,
    max_iter: int = 35,
) -> tuple[np.ndarray, float]:
    """牛顿-IRLS 求解 L2 正则化逻辑回归（快速收敛且无额外依赖）。"""
    n, d = X.shape
    Xb = np.column_stack([X, np.ones(n, dtype=np.float64)])
    w = np.zeros(d + 1, dtype=np.float64)
    reg = np.eye(d + 1, dtype=np.float64) * l2
    reg[-1, -1] = 1e-4  # 偏置项不做强收缩

    for _ in range(max_iter):
        logits = np.clip(Xb @ w, -15.0, 15.0)
        p = 1.0 / (1.0 + np.exp(-logits))
        grad = Xb.T @ (p - y_bin) + reg @ w
        wt = np.maximum(p * (1.0 - p), 1e-5)
        H = (Xb * wt[:, None]).T @ Xb + reg
        step = np.linalg.solve(H, grad)
        w -= step
        if np.max(np.abs(step)) < 1e-5:
            break
    return w[:-1], float(w[-1])


def train_lightweight_quant_model(
    ohlcv_by_symbol: dict[str, dict[str, Sequence[float] | np.ndarray]],
    *,
    horizon_bars: int = 3,
    timeframe: str = "15m",
    fee_bps_roundtrip: float = 8.0,
    trained_at: str = "",
) -> tuple[LightQuantModel, QuantTrainingReport]:
    """使用多币种真实 OHLCV 历史序列训练并做严格时序 Walk-Forward 样本外检验。"""
    from datetime import UTC, datetime

    X_train_parts: list[np.ndarray] = []
    y_train_parts: list[np.ndarray] = []
    X_val_parts: list[np.ndarray] = []
    y_val_parts: list[np.ndarray] = []
    raw_ret_val_parts: list[np.ndarray] = []

    warmup = 25
    used_symbols: list[str] = []
    h_max = max(4, min(12, int(horizon_bars) * 3))

    for sym, bars in ohlcv_by_symbol.items():
        closes = np.asarray(bars["closes"], dtype=np.float64)
        highs = np.asarray(bars["highs"], dtype=np.float64)
        lows = np.asarray(bars["lows"], dtype=np.float64)
        n = len(closes)
        if n < warmup + h_max + 40:
            continue
        feats, vol_floor = extract_causal_features(
            opens=bars["opens"],
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=bars["volumes"],
        )
        # 对称 Triple-Barrier 路径收益标签，真实模拟 TP 先行于 SL 的净期望
        end_idx = n - h_max
        m_len = end_idx - warmup
        fwd_raw = (closes[warmup + horizon_bars : end_idx + horizon_bars] / np.maximum(closes[warmup:end_idx], _EPS)) - 1.0
        tb_z = np.zeros(m_len, dtype=np.float64)
        for k in range(m_len):
            t = warmup + k
            entry = max(float(closes[t]), _EPS)
            v_cur = max(float(vol_floor[t]), 0.0005)
            tp_dist = max(0.010, v_cur * 2.8)
            sl_dist = max(0.007, v_cur * 1.7)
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
            tb_z[k] = max(-3.0, min(3.0, ((lr - sr) * 0.5) / max(sl_dist, 1e-4)))
        X_sym = feats[warmup:end_idx]

        m = len(X_sym)
        split = int(m * 0.70)
        purge = h_max
        if split <= 15 or split + purge >= m - 10:
            continue

        X_train_parts.append(X_sym[:split])
        y_train_parts.append(tb_z[:split])
        X_val_parts.append(X_sym[split + purge :])
        y_val_parts.append(tb_z[split + purge :])
        raw_ret_val_parts.append(fwd_raw[split + purge :])
        used_symbols.append(sym)

    if not X_train_parts or not X_val_parts:
        raise ValueError("训练样本不足，至少需要每个币种 >= 70 根有效 K 线")

    X_train = np.vstack(X_train_parts)
    y_train = np.concatenate(y_train_parts)
    X_val = np.vstack(X_val_parts)
    y_val = np.concatenate(y_val_parts)
    raw_val = np.concatenate(raw_ret_val_parts)

    # 严格仅在训练集上统计均值方差，防止数据泄露
    feat_mean = np.mean(X_train, axis=0)
    feat_std = np.maximum(np.std(X_train, axis=0), 1e-4)
    Z_train = np.clip((X_train - feat_mean) / feat_std, -4.5, 4.5)
    Z_val = np.clip((X_val - feat_mean) / feat_std, -4.5, 4.5)

    # 内层交叉选取最优 L2 正则系数
    best_alpha = 50.0
    best_score = -1e9
    inner_split = max(10, int(len(Z_train) * 0.75))
    for cand_alpha in (10.0, 25.0, 50.0, 120.0, 300.0):
        w_tmp, b_tmp = _fit_ridge(Z_train[:inner_split], y_train[:inner_split], cand_alpha)
        preds_tmp = Z_train[inner_split:] @ w_tmp + b_tmp
        if np.std(preds_tmp) > 1e-8 and np.std(y_train[inner_split:]) > 1e-8:
            ic_tmp = float(np.corrcoef(preds_tmp, y_train[inner_split:])[0, 1])
        else:
            ic_tmp = 0.0
        if ic_tmp > best_score:
            best_score = ic_tmp
            best_alpha = cand_alpha

    # 去市场漂移与多空样本均衡：禁止 Ridge/Logistic 靠死背历史单边常数偏置偷懒
    y_train_zero = y_train - float(np.mean(y_train))
    w_ridge, _b_drift = _fit_ridge(Z_train, y_train_zero, best_alpha)
    b_ridge = 0.0
    y_bin_train = (y_train > 0.0).astype(np.float64)
    w_cls, _b_cls_raw = _fit_logistic_l2(Z_train, y_bin_train, l2=max(20.0, best_alpha * 0.6))
    b_cls = max(-0.08, min(0.08, float(_b_cls_raw) * 0.25))

    # 样本外严格评估
    val_pred_z = Z_val @ w_ridge + b_ridge
    val_logits = np.clip(Z_val @ w_cls + b_cls, -12.0, 12.0)
    val_prob = 1.0 / (1.0 + np.exp(-val_logits))

    if np.std(val_pred_z) > 1e-8 and np.std(y_val) > 1e-8:
        oos_ic = float(np.corrcoef(val_pred_z, y_val)[0, 1])
    else:
        oos_ic = 0.0

    pred_dir = np.where(val_prob >= 0.5, 1.0, -1.0)
    true_dir = np.where(raw_val >= 0.0, 1.0, -1.0)
    oos_dir_acc = float(np.mean(pred_dir == true_dir))

    conf_mask = np.abs(val_prob - 0.5) >= 0.04
    if np.any(conf_mask):
        oos_conf_acc = float(np.mean(pred_dir[conf_mask] == true_dir[conf_mask]))
    else:
        oos_conf_acc = oos_dir_acc

    # 计算考虑真实换手双边手续费的样本外多空模拟净收益率与年化夏普
    fee_rate = (fee_bps_roundtrip / 2.0) / 10000.0  # 单边千分之0.4
    pos_signal = np.where(val_prob >= 0.55, 1.0, np.where(val_prob <= 0.45, -1.0, 0.0))
    prev_pos = np.concatenate([[0.0], pos_signal[:-1]])
    turnover = np.abs(pos_signal - prev_pos)
    step_ret = raw_val / max(horizon_bars, 1)
    trade_returns = (pos_signal * step_ret) - (turnover * fee_rate)
    if len(trade_returns) > 1 and np.std(trade_returns) > 1e-8:
        bars_per_year = 35040.0 if timeframe == "15m" else 8760.0
        sharpe = float((np.mean(trade_returns) / np.std(trade_returns)) * math.sqrt(bars_per_year))
    else:
        sharpe = 0.0
    cum_ret_pct = float((np.prod(1.0 + np.clip(trade_returns, -0.2, 0.2)) - 1.0) * 100.0)

    abs_w = np.abs(w_ridge)
    w_sum = float(np.sum(abs_w)) or 1.0
    feat_imp = {
        name: round(float(abs_w[i] / w_sum), 4)
        for i, name in enumerate(FEATURE_NAMES)
    }

    ts = trained_at or datetime.now(UTC).isoformat()
    report = QuantTrainingReport(
        model_version="lightquant_v1",
        trained_at=ts,
        symbols=used_symbols,
        timeframe=timeframe,
        total_samples=int(len(X_train) + len(X_val)),
        train_samples=int(len(X_train)),
        val_samples=int(len(X_val)),
        ridge_alpha=float(best_alpha),
        oos_ic=round(oos_ic, 4),
        oos_direction_accuracy=round(oos_dir_acc, 4),
        oos_confident_accuracy=round(oos_conf_acc, 4),
        oos_long_short_sharpe=round(sharpe, 3),
        oos_cumulative_return_pct=round(cum_ret_pct, 2),
        feature_importance=feat_imp,
    )

    model = LightQuantModel(
        version="lightquant_v1",
        feature_names=FEATURE_NAMES,
        feat_mean=feat_mean,
        feat_std=feat_std,
        ridge_weights=w_ridge,
        ridge_bias=b_ridge,
        cls_weights=w_cls,
        cls_bias=b_cls,
        metadata={
            "report": asdict(report),
        },
    )
    return model, report
