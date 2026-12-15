"""Lynx Radar O(1) 增量滚动窗口 14 因子实时计算引擎（全量 Decimal，支持 5000+ 交易对 < 2s）。"""

from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal

from alphalynx_shared.enums import ExchangeId, MarketType
from alphalynx_shared.types import HUNDRED, ONE, ZERO

from alphalynx_engine.radar.models import L1TickerSnapshot, L2DepthSnapshot, RadarFactorVector

_FIFTY = Decimal("50")
_TWO = Decimal("2")
_ANNUAL_FUNDING_PERIODS = Decimal("1095")  # 365 * 3 (8h 结算)
_DEFAULT_ARB_ROUND_TRIP_FEE_PCT = Decimal("0.14")  # 现货+永续双腿开平预估磨损 0.14%
_ANNUAL_HOLD_CYCLES = Decimal("12")  # 按平均持仓 30 天摊销开平手续费


def _extract_canonical_base(symbol: str, override: str = "") -> str:
    if override:
        return override.upper()
    base = symbol.split("/", 1)[0].upper()
    for prefix in ("1000000", "10000", "1000"):
        if base.startswith(prefix) and len(base) > len(prefix):
            return base[len(prefix) :]
    return base


@dataclass(slots=True)
class _RollingSeriesState:
    """单币种 O(1) 滚动窗口历史状态。"""

    closes: deque[Decimal] = field(default_factory=lambda: deque(maxlen=48))
    highs: deque[Decimal] = field(default_factory=lambda: deque(maxlen=48))
    lows: deque[Decimal] = field(default_factory=lambda: deque(maxlen=48))
    volumes: deque[Decimal] = field(default_factory=lambda: deque(maxlen=24))
    volume_sum: Decimal = ZERO
    ranges: deque[Decimal] = field(default_factory=lambda: deque(maxlen=24))
    range_sum: Decimal = ZERO
    prev_oi: Decimal | None = None
    last_l2: L2DepthSnapshot | None = None


class IncrementalFactorEngine:
    """全市场增量因子引擎：全套 14 项实时滚动因子，无 float 参与计算。"""

    def __init__(
        self,
        *,
        btc_symbol_prefixes: tuple[str, ...] = ("BTC/USDT", "BTC/USDC"),
        arb_fee_drag_annual_pct: Decimal = _DEFAULT_ARB_ROUND_TRIP_FEE_PCT * _ANNUAL_HOLD_CYCLES,
    ) -> None:
        self._states: dict[tuple[ExchangeId, MarketType, str], _RollingSeriesState] = {}
        self._btc_prefixes = btc_symbol_prefixes
        self._arb_fee_drag_pct = arb_fee_drag_annual_pct

    def _get_state(self, key: tuple[ExchangeId, MarketType, str]) -> _RollingSeriesState:
        st = self._states.get(key)
        if st is None:
            st = _RollingSeriesState()
            self._states[key] = st
        return st

    def update_l2(
        self,
        *,
        exchange: ExchangeId,
        market_type: MarketType,
        l2: L2DepthSnapshot,
    ) -> None:
        """单独注入 L2 深扫快照（盘口深度、逐笔买卖比、大单与 OI）。"""
        st = self._get_state((exchange, market_type, l2.symbol))
        st.last_l2 = l2

    def compute_batch(
        self,
        tickers: list[L1TickerSnapshot],
        *,
        l2_map: dict[tuple[ExchangeId, str], L2DepthSnapshot] | None = None,
    ) -> dict[tuple[ExchangeId, MarketType, str], RadarFactorVector]:
        """批量增量更新全市场交易对滚动状态并返回 14 项因子向量。"""
        if not tickers:
            return {}

        # 1. 更新滚动窗口并预计算交叉统计基准（BTC 动量、跨所最优买卖价、期现价格）
        btc_return_pct = ZERO
        found_btc = False
        spot_prices: dict[str, Decimal] = {}
        ex_quotes_by_base: dict[str, list[tuple[ExchangeId, Decimal, Decimal]]] = {}
        raw_momentum: dict[tuple[ExchangeId, MarketType, str], Decimal] = {}
        precomputed: dict[
            tuple[ExchangeId, MarketType, str],
            tuple[L1TickerSnapshot, _RollingSeriesState, L2DepthSnapshot | None, str],
        ] = {}

        for t in tickers:
            key = (t.exchange, t.market_type, t.symbol)
            st = self._get_state(key)
            if l2_map is not None:
                l2 = l2_map.get((t.exchange, t.symbol))
                if l2 is not None:
                    st.last_l2 = l2
            l2_eff = st.last_l2

            # O(1) 滚动成交量与波动幅度累计
            cur_vol = t.bar_volume if t.bar_volume > ZERO else (t.volume_24h_usdt / Decimal("24"))
            if len(st.volumes) == 24:
                st.volume_sum -= st.volumes[0]
            st.volumes.append(cur_vol)
            st.volume_sum += cur_vol

            hi = t.bar_high if t.bar_high > ZERO else max(t.last_price, t.ask_price)
            lo = t.bar_low if t.bar_low > ZERO else min(t.last_price, t.bid_price)
            rel_range = ((hi - lo) / t.last_price) if t.last_price > ZERO else ZERO
            if len(st.ranges) == 24:
                st.range_sum -= st.ranges[0]
            st.ranges.append(rel_range)
            st.range_sum += rel_range

            st.closes.append(t.last_price)
            st.highs.append(hi)
            st.lows.append(lo)

            base = _extract_canonical_base(t.symbol, t.canonical_symbol)
            if t.market_type == MarketType.SPOT and t.last_price > ZERO:
                spot_prices.setdefault(base, t.last_price)
            if t.bid_price > ZERO and t.ask_price > ZERO:
                ex_quotes_by_base.setdefault(base, []).append(
                    (t.exchange, t.bid_price, t.ask_price)
                )

            # 多周期加权动量（短窗口 + 24h 动量）
            closes = st.closes
            n_c = len(closes)
            ret_short = ZERO
            if n_c >= 4 and closes[-4] > ZERO:
                ret_short = ((t.last_price - closes[-4]) / closes[-4]) * HUNDRED
            ret_mid = ZERO
            if n_c >= 12 and closes[-12] > ZERO:
                ret_mid = ((t.last_price - closes[-12]) / closes[-12]) * HUNDRED
            comp_mom = (
                (t.price_change_pct_24h * Decimal("0.5"))
                + (ret_mid * Decimal("0.3"))
                + (ret_short * Decimal("0.2"))
            )
            raw_momentum[key] = comp_mom
            if not found_btc and t.symbol.startswith(self._btc_prefixes):
                btc_return_pct = t.price_change_pct_24h
                found_btc = True

            precomputed[key] = (t, st, l2_eff, base)

        # 2. 单次 O(M log M) 排序计算多周期动量横截面百分位排名
        ranked_keys = sorted(raw_momentum.keys(), key=lambda k: raw_momentum[k])
        denom = max(1, len(ranked_keys) - 1)
        mom_rank_map: dict[tuple[ExchangeId, MarketType, str], Decimal] = {
            k: (Decimal(idx) / Decimal(denom)) * HUNDRED if len(ranked_keys) > 1 else _FIFTY
            for idx, k in enumerate(ranked_keys)
        }

        # 3. 跨交易所最优价差预先按 canonical_base 聚合计算 O(M)
        cross_spread_by_base: dict[str, Decimal] = {}
        for base, quotes in ex_quotes_by_base.items():
            if len(quotes) < 2:
                cross_spread_by_base[base] = ZERO
                continue
            best_bid = max(q[1] for q in quotes)
            lowest_ask = min(q[2] for q in quotes)
            if lowest_ask > ZERO and best_bid > lowest_ask:
                cross_spread_by_base[base] = ((best_bid - lowest_ask) / lowest_ask) * HUNDRED
            else:
                cross_spread_by_base[base] = ZERO

        # 4. 组装全部 14 项实时因子向量
        result: dict[tuple[ExchangeId, MarketType, str], RadarFactorVector] = {}
        for key, (t, st, l2_eff, base) in precomputed.items():
            # (1) 成交量突增倍数
            n_vol = len(st.volumes)
            avg_vol = (st.volume_sum / Decimal(n_vol)) if n_vol > 0 else ZERO
            cur_vol = st.volumes[-1] if n_vol > 0 else ZERO
            vol_surge = (cur_vol / avg_vol) if avg_vol > ZERO else ONE

            # (2) N 日高低点突破%
            prior_highs = list(st.highs)[:-1]
            prior_lows = list(st.lows)[:-1]
            hi_brk = ZERO
            lo_brk = ZERO
            if prior_highs:
                n_hi = max(prior_highs)
                if n_hi > ZERO and t.last_price > n_hi:
                    hi_brk = ((t.last_price - n_hi) / n_hi) * HUNDRED
            if prior_lows:
                n_lo = min(prior_lows)
                if n_lo > ZERO and t.last_price < n_lo:
                    lo_brk = ((n_lo - t.last_price) / n_lo) * HUNDRED

            # (3) 波动率扩张/收缩比率
            n_rng = len(st.ranges)
            avg_rng = (st.range_sum / Decimal(n_rng)) if n_rng > 0 else ZERO
            cur_rng = st.ranges[-1] if n_rng > 0 else ZERO
            vol_exp = (cur_rng / avg_rng) if avg_rng > ZERO else ONE

            # (4) 资金费率年化 & 扣除手续费后的资金费套利净年化
            funding_ann = t.funding_rate * _ANNUAL_FUNDING_PERIODS * HUNDRED
            funding_arb_net = max(ZERO, abs(funding_ann) - self._arb_fee_drag_pct)

            # (5) L2 微观结构因子（持仓量变化率、多空比、盘口失衡、大单净流）
            ob_imbalance = ZERO
            oi_chg = ZERO
            ls_ratio = ONE
            large_net = ZERO
            if l2_eff is not None:
                tot_d = l2_eff.bid_depth_top5_usdt + l2_eff.ask_depth_top5_usdt
                if tot_d > ZERO:
                    ob_imbalance = (l2_eff.bid_depth_top5_usdt - l2_eff.ask_depth_top5_usdt) / tot_d
                oi_chg = l2_eff.oi_change_1h_pct
                if oi_chg == ZERO and st.prev_oi is not None and st.prev_oi > ZERO:
                    oi_chg = ((l2_eff.open_interest_usdt - st.prev_oi) / st.prev_oi) * HUNDRED
                if l2_eff.open_interest_usdt > ZERO:
                    st.prev_oi = l2_eff.open_interest_usdt
                ls_ratio = l2_eff.long_short_ratio
                large_net = l2_eff.large_trade_net_flow_usdt

            # (6) 期现基差%
            spot_ref = (
                t.spot_reference_price
                if t.spot_reference_price > ZERO
                else spot_prices.get(base, ZERO)
            )
            fut_px = t.mark_price if t.mark_price > ZERO else t.last_price
            if spot_ref > ZERO and t.market_type != MarketType.SPOT:
                basis_pct = ((fut_px - spot_ref) / spot_ref) * HUNDRED
            else:
                basis_pct = ZERO

            result[key] = RadarFactorVector(
                volume_surge_mult=vol_surge,
                n_day_high_breakout_pct=hi_brk,
                n_day_low_breakout_pct=lo_brk,
                momentum_rank_pct=mom_rank_map[key],
                rel_strength_btc_pct=t.price_change_pct_24h - btc_return_pct,
                volatility_expansion_ratio=vol_exp,
                funding_rate=t.funding_rate,
                funding_annualized_pct=funding_ann,
                funding_arb_net_annualized_pct=funding_arb_net,
                oi_change_pct=oi_chg,
                long_short_ratio=ls_ratio,
                liquidation_cluster_usdt=t.liquidation_1h_usdt,
                orderbook_imbalance=ob_imbalance,
                large_trade_net_flow_usdt=large_net,
                cross_exchange_spread_pct=cross_spread_by_base.get(base, ZERO),
                spot_futures_basis_pct=basis_pct,
            )

        return result
