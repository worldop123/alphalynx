"""高性能增量技术指标计算模块（纯 Decimal 实现，无 float）。

支持按单根 K 线 O(1) 增量更新及批量序列计算：
EMA、SMA、MACD、RSI、布林带(Bollinger Bands)、ATR、ADX、Supertrend、
唐奇安通道(Donchian Channel)、VWAP、OBV、成交量均线(Volume MA)。
"""

from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import HUNDRED, ONE, ZERO, to_decimal

from alphalynx_engine.exchanges.types import OhlcvCandle

_TWO = Decimal("2")
_THREE = Decimal("3")


def _dec(val: Decimal | int | str) -> Decimal:
    return to_decimal(val)


@dataclass(slots=True)
class IncrementalSMA:
    """O(1) 滚动简单移动平均线 (SMA)。"""

    period: int
    _window: deque[Decimal] = field(init=False)
    _running_sum: Decimal = field(init=False, default=ZERO)
    value: Decimal | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("SMA period 必须 >= 1")
        self._window = deque()

    def update(self, price: Decimal) -> Decimal | None:
        px = _dec(price)
        self._window.append(px)
        self._running_sum += px
        if len(self._window) > self.period:
            removed = self._window.popleft()
            self._running_sum -= removed
        if len(self._window) == self.period:
            self.value = self._running_sum / Decimal(self.period)
        return self.value


@dataclass(slots=True)
class IncrementalEMA:
    """O(1) 增量指数移动平均线 (EMA)。"""

    period: int
    _alpha: Decimal = field(init=False)
    _seed_count: int = field(init=False, default=0)
    _seed_sum: Decimal = field(init=False, default=ZERO)
    value: Decimal | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("EMA period 必须 >= 1")
        self._alpha = _TWO / Decimal(self.period + 1)

    def update(self, price: Decimal) -> Decimal | None:
        px = _dec(price)
        if self.value is None:
            self._seed_count += 1
            self._seed_sum += px
            if self._seed_count == self.period:
                self.value = self._seed_sum / Decimal(self.period)
            return self.value

        self.value = (px - self.value) * self._alpha + self.value
        return self.value


@dataclass(frozen=True, slots=True)
class MacdValue:
    """MACD 指标三值输出。"""

    macd: Decimal
    signal: Decimal | None
    histogram: Decimal | None


@dataclass(slots=True)
class IncrementalMACD:
    """O(1) 增量 MACD (fast / slow / signal)。"""

    fast_period: int = 12
    slow_period: int = 26
    signal_period: int = 9
    _fast: IncrementalEMA = field(init=False)
    _slow: IncrementalEMA = field(init=False)
    _signal: IncrementalEMA = field(init=False)
    value: MacdValue | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.fast_period >= self.slow_period:
            raise ValueError("MACD fast_period 必须小于 slow_period")
        self._fast = IncrementalEMA(self.fast_period)
        self._slow = IncrementalEMA(self.slow_period)
        self._signal = IncrementalEMA(self.signal_period)

    def update(self, price: Decimal) -> MacdValue | None:
        f_val = self._fast.update(price)
        s_val = self._slow.update(price)
        if f_val is None or s_val is None:
            return None
        macd_line = f_val - s_val
        sig_val = self._signal.update(macd_line)
        hist = (macd_line - sig_val) if sig_val is not None else None
        self.value = MacdValue(macd=macd_line, signal=sig_val, histogram=hist)
        return self.value


@dataclass(slots=True)
class IncrementalRSI:
    """O(1) 增量 Wilder 平滑相对强弱指数 (RSI)。"""

    period: int = 14
    _prev_close: Decimal | None = field(init=False, default=None)
    _seed_gains: Decimal = field(init=False, default=ZERO)
    _seed_losses: Decimal = field(init=False, default=ZERO)
    _seed_count: int = field(init=False, default=0)
    _avg_gain: Decimal | None = field(init=False, default=None)
    _avg_loss: Decimal | None = field(init=False, default=None)
    value: Decimal | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("RSI period 必须 >= 1")

    def update(self, close: Decimal) -> Decimal | None:
        c = _dec(close)
        if self._prev_close is None:
            self._prev_close = c
            return None

        delta = c - self._prev_close
        self._prev_close = c
        gain = delta if delta > ZERO else ZERO
        loss = -delta if delta < ZERO else ZERO

        p_dec = Decimal(self.period)
        if self._avg_gain is None or self._avg_loss is None:
            self._seed_count += 1
            self._seed_gains += gain
            self._seed_losses += loss
            if self._seed_count == self.period:
                self._avg_gain = self._seed_gains / p_dec
                self._avg_loss = self._seed_losses / p_dec
                self.value = self._compute_rsi(self._avg_gain, self._avg_loss)
            return self.value

        self._avg_gain = (self._avg_gain * Decimal(self.period - 1) + gain) / p_dec
        self._avg_loss = (self._avg_loss * Decimal(self.period - 1) + loss) / p_dec
        self.value = self._compute_rsi(self._avg_gain, self._avg_loss)
        return self.value

    @staticmethod
    def _compute_rsi(avg_gain: Decimal, avg_loss: Decimal) -> Decimal:
        if avg_loss == ZERO:
            return HUNDRED if avg_gain > ZERO else Decimal("50")
        rs = avg_gain / avg_loss
        return HUNDRED - (HUNDRED / (ONE + rs))


@dataclass(frozen=True, slots=True)
class BollingerValue:
    """布林带指标输出（中轨/上轨/下轨/带宽）。"""

    upper: Decimal
    middle: Decimal
    lower: Decimal
    bandwidth: Decimal


@dataclass(slots=True)
class IncrementalBollingerBands:
    """O(1) 增量布林带 (维护窗口和与平方和以实现常数时间计算)。"""

    period: int = 20
    std_multiplier: Decimal = _TWO
    _window: deque[Decimal] = field(init=False)
    _sum: Decimal = field(init=False, default=ZERO)
    _sum_sq: Decimal = field(init=False, default=ZERO)
    value: BollingerValue | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("BollingerBands period 必须 >= 1")
        self._window = deque()

    def update(self, close: Decimal) -> BollingerValue | None:
        c = _dec(close)
        self._window.append(c)
        self._sum += c
        self._sum_sq += c * c
        if len(self._window) > self.period:
            old = self._window.popleft()
            self._sum -= old
            self._sum_sq -= old * old

        if len(self._window) < self.period:
            return None

        n = Decimal(self.period)
        mean = self._sum / n
        variance = max(ZERO, (self._sum_sq / n) - (mean * mean))
        std = variance.sqrt()
        offset = std * self.std_multiplier
        upper = mean + offset
        lower = mean - offset
        bw = (upper - lower) / mean if mean > ZERO else ZERO
        self.value = BollingerValue(upper=upper, middle=mean, lower=lower, bandwidth=bw)
        return self.value


@dataclass(slots=True)
class IncrementalATR:
    """O(1) 增量 Wilder 平均真实波幅 (ATR)。"""

    period: int = 14
    _prev_close: Decimal | None = field(init=False, default=None)
    _seed_sum: Decimal = field(init=False, default=ZERO)
    _seed_count: int = field(init=False, default=0)
    value: Decimal | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("ATR period 必须 >= 1")

    def update(self, high: Decimal, low: Decimal, close: Decimal) -> Decimal | None:
        h, l_px, c = _dec(high), _dec(low), _dec(close)
        if self._prev_close is None:
            tr = h - l_px
        else:
            tr = max(h - l_px, abs(h - self._prev_close), abs(l_px - self._prev_close))
        self._prev_close = c

        p_dec = Decimal(self.period)
        if self.value is None:
            self._seed_count += 1
            self._seed_sum += tr
            if self._seed_count == self.period:
                self.value = self._seed_sum / p_dec
            return self.value

        self.value = (self.value * Decimal(self.period - 1) + tr) / p_dec
        return self.value


@dataclass(frozen=True, slots=True)
class AdxValue:
    """ADX 趋势强度及方向指标 (+DI / -DI)。"""

    adx: Decimal | None
    plus_di: Decimal
    minus_di: Decimal


@dataclass(slots=True)
class IncrementalADX:
    """O(1) 增量平均趋向指数 (ADX / +DI / -DI)。"""

    period: int = 14
    _prev_high: Decimal | None = field(init=False, default=None)
    _prev_low: Decimal | None = field(init=False, default=None)
    _prev_close: Decimal | None = field(init=False, default=None)
    _seed_count: int = field(init=False, default=0)
    _seed_tr: Decimal = field(init=False, default=ZERO)
    _seed_plus_dm: Decimal = field(init=False, default=ZERO)
    _seed_minus_dm: Decimal = field(init=False, default=ZERO)
    _sm_tr: Decimal | None = field(init=False, default=None)
    _sm_plus_dm: Decimal | None = field(init=False, default=None)
    _sm_minus_dm: Decimal | None = field(init=False, default=None)
    _dx_seed: list[Decimal] = field(init=False, default_factory=list)
    _adx: Decimal | None = field(init=False, default=None)
    value: AdxValue | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("ADX period 必须 >= 1")

    def update(self, high: Decimal, low: Decimal, close: Decimal) -> AdxValue | None:
        h, l_px, c = _dec(high), _dec(low), _dec(close)
        if self._prev_high is None or self._prev_low is None or self._prev_close is None:
            self._prev_high, self._prev_low, self._prev_close = h, l_px, c
            return None

        up_move = h - self._prev_high
        down_move = self._prev_low - l_px
        plus_dm = up_move if (up_move > down_move and up_move > ZERO) else ZERO
        minus_dm = down_move if (down_move > up_move and down_move > ZERO) else ZERO
        tr = max(h - l_px, abs(h - self._prev_close), abs(l_px - self._prev_close))
        self._prev_high, self._prev_low, self._prev_close = h, l_px, c

        p_dec = Decimal(self.period)
        if self._sm_tr is None or self._sm_plus_dm is None or self._sm_minus_dm is None:
            self._seed_count += 1
            self._seed_tr += tr
            self._seed_plus_dm += plus_dm
            self._seed_minus_dm += minus_dm
            if self._seed_count < self.period:
                return None
            self._sm_tr = self._seed_tr
            self._sm_plus_dm = self._seed_plus_dm
            self._sm_minus_dm = self._seed_minus_dm
        else:
            factor = (p_dec - ONE) / p_dec
            self._sm_tr = self._sm_tr * factor + tr
            self._sm_plus_dm = self._sm_plus_dm * factor + plus_dm
            self._sm_minus_dm = self._sm_minus_dm * factor + minus_dm

        if self._sm_tr == ZERO:
            plus_di = ZERO
            minus_di = ZERO
        else:
            plus_di = HUNDRED * (self._sm_plus_dm / self._sm_tr)
            minus_di = HUNDRED * (self._sm_minus_dm / self._sm_tr)

        di_sum = plus_di + minus_di
        dx = HUNDRED * abs(plus_di - minus_di) / di_sum if di_sum > ZERO else ZERO

        if self._adx is None:
            self._dx_seed.append(dx)
            if len(self._dx_seed) == self.period:
                self._adx = sum(self._dx_seed, ZERO) / p_dec
        else:
            self._adx = (self._adx * Decimal(self.period - 1) + dx) / p_dec

        self.value = AdxValue(adx=self._adx, plus_di=plus_di, minus_di=minus_di)
        return self.value


@dataclass(frozen=True, slots=True)
class SupertrendValue:
    """Supertrend 指标输出（值及方向：1 看涨 / -1 看跌）。"""

    supertrend: Decimal
    direction: int


@dataclass(slots=True)
class IncrementalSupertrend:
    """O(1) 增量 Supertrend 指标。"""

    period: int = 10
    multiplier: Decimal = _THREE
    _atr: IncrementalATR = field(init=False)
    _prev_final_upper: Decimal | None = field(init=False, default=None)
    _prev_final_lower: Decimal | None = field(init=False, default=None)
    _prev_close: Decimal | None = field(init=False, default=None)
    _direction: int = field(init=False, default=1)
    value: SupertrendValue | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self._atr = IncrementalATR(self.period)

    def update(self, high: Decimal, low: Decimal, close: Decimal) -> SupertrendValue | None:
        h, l_px, c = _dec(high), _dec(low), _dec(close)
        atr_val = self._atr.update(h, l_px, c)
        if atr_val is None:
            self._prev_close = c
            return None

        hl2 = (h + l_px) / _TWO
        basic_upper = hl2 + self.multiplier * atr_val
        basic_lower = hl2 - self.multiplier * atr_val

        if (
            self._prev_final_upper is None
            or self._prev_final_lower is None
            or self._prev_close is None
        ):
            final_upper = basic_upper
            final_lower = basic_lower
            direction = 1 if c >= hl2 else -1
        else:
            prev_u = self._prev_final_upper
            prev_l = self._prev_final_lower
            final_upper = (
                basic_upper if (basic_upper < prev_u or self._prev_close > prev_u) else prev_u
            )
            final_lower = (
                basic_lower if (basic_lower > prev_l or self._prev_close < prev_l) else prev_l
            )
            if self._direction == 1:
                direction = -1 if c < final_lower else 1
            else:
                direction = 1 if c > final_upper else -1

        self._prev_final_upper = final_upper
        self._prev_final_lower = final_lower
        self._prev_close = c
        self._direction = direction
        st_val = final_lower if direction == 1 else final_upper
        self.value = SupertrendValue(supertrend=st_val, direction=direction)
        return self.value


@dataclass(frozen=True, slots=True)
class DonchianValue:
    """唐奇安通道上/中/下轨。"""

    upper: Decimal
    middle: Decimal
    lower: Decimal


@dataclass(slots=True)
class IncrementalDonchianChannel:
    """增量唐奇安通道 (Donchian Channel)。"""

    period: int = 20
    _highs: deque[Decimal] = field(init=False)
    _lows: deque[Decimal] = field(init=False)
    value: DonchianValue | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.period < 1:
            raise ValueError("Donchian period 必须 >= 1")
        self._highs = deque(maxlen=self.period)
        self._lows = deque(maxlen=self.period)

    def update(self, high: Decimal, low: Decimal) -> DonchianValue | None:
        self._highs.append(_dec(high))
        self._lows.append(_dec(low))
        if len(self._highs) < self.period:
            return None
        upper = max(self._highs)
        lower = min(self._lows)
        self.value = DonchianValue(upper=upper, middle=(upper + lower) / _TWO, lower=lower)
        return self.value


@dataclass(slots=True)
class IncrementalVWAP:
    """O(1) 增量成交量加权平均价 (VWAP，支持可选滑动窗口周期或累计模式)。"""

    window: int | None = None
    _cum_pv: Decimal = field(init=False, default=ZERO)
    _cum_vol: Decimal = field(init=False, default=ZERO)
    _items: deque[tuple[Decimal, Decimal]] = field(init=False)
    value: Decimal | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self._items = deque()

    def update(
        self,
        high: Decimal,
        low: Decimal,
        close: Decimal,
        volume: Decimal,
    ) -> Decimal | None:
        typical = (_dec(high) + _dec(low) + _dec(close)) / _THREE
        vol = _dec(volume)
        pv = typical * vol
        self._cum_pv += pv
        self._cum_vol += vol
        if self.window is not None and self.window > 0:
            self._items.append((pv, vol))
            if len(self._items) > self.window:
                old_pv, old_vol = self._items.popleft()
                self._cum_pv -= old_pv
                self._cum_vol -= old_vol
        if self._cum_vol > ZERO:
            self.value = self._cum_pv / self._cum_vol
        return self.value


@dataclass(slots=True)
class IncrementalOBV:
    """O(1) 增量能量潮指标 (On-Balance Volume)。"""

    _prev_close: Decimal | None = field(init=False, default=None)
    value: Decimal = field(init=False, default=ZERO)

    def update(self, close: Decimal, volume: Decimal) -> Decimal:
        c = _dec(close)
        v = _dec(volume)
        if self._prev_close is not None:
            if c > self._prev_close:
                self.value += v
            elif c < self._prev_close:
                self.value -= v
        self._prev_close = c
        return self.value


class IncrementalIndicatorEngine:
    """组合增量指标引擎：每收到一根新 K 线以 O(1) 复杂度同步刷新全套技术指标。"""

    def __init__(
        self,
        *,
        ema_periods: tuple[int, ...] = (9, 21, 50, 200),
        sma_periods: tuple[int, ...] = (20, 50),
        rsi_period: int = 14,
        bb_period: int = 20,
        atr_period: int = 14,
        adx_period: int = 14,
        supertrend_period: int = 10,
        supertrend_multiplier: Decimal = _THREE,
        donchian_period: int = 20,
        volume_ma_period: int = 20,
        vwap_window: int | None = None,
    ) -> None:
        self.emas: dict[int, IncrementalEMA] = {p: IncrementalEMA(p) for p in ema_periods}
        self.smas: dict[int, IncrementalSMA] = {p: IncrementalSMA(p) for p in sma_periods}
        self.macd = IncrementalMACD()
        self.rsi = IncrementalRSI(rsi_period)
        self.bollinger = IncrementalBollingerBands(bb_period)
        self.atr = IncrementalATR(atr_period)
        self.adx = IncrementalADX(adx_period)
        self.supertrend = IncrementalSupertrend(supertrend_period, supertrend_multiplier)
        self.donchian = IncrementalDonchianChannel(donchian_period)
        self.vwap = IncrementalVWAP(window=vwap_window)
        self.obv = IncrementalOBV()
        self.volume_ma = IncrementalSMA(volume_ma_period)

    def update(self, bar: OhlcvCandle) -> dict[str, Any]:
        """输入单根 K 线，返回当前时刻全套指标快照。"""
        return {
            "ema": {p: ind.update(bar.close) for p, ind in self.emas.items()},
            "sma": {p: ind.update(bar.close) for p, ind in self.smas.items()},
            "macd": self.macd.update(bar.close),
            "rsi": self.rsi.update(bar.close),
            "bollinger": self.bollinger.update(bar.close),
            "atr": self.atr.update(bar.high, bar.low, bar.close),
            "adx": self.adx.update(bar.high, bar.low, bar.close),
            "supertrend": self.supertrend.update(bar.high, bar.low, bar.close),
            "donchian": self.donchian.update(bar.high, bar.low),
            "vwap": self.vwap.update(bar.high, bar.low, bar.close, bar.volume),
            "obv": self.obv.update(bar.close, bar.volume),
            "volume_ma": self.volume_ma.update(bar.volume),
        }


def compute_indicators_batch(bars: list[OhlcvCandle]) -> list[dict[str, Any]]:
    """对历史 K 线序列按时间升序批量执行增量指标计算。"""
    engine = IncrementalIndicatorEngine()
    return [engine.update(bar) for bar in bars]
