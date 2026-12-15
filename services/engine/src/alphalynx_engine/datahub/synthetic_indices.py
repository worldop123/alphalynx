"""DataHub 2.0 内置合成全景指标与宏观事件历史振幅统计引擎（纯 Decimal 计算）。

覆盖：
- 全市场等权指数（Equal-Weight Market Index）
- 山寨季强弱指数（Altcoin Season Index，90 天跑赢 BTC 占比）
- 全网加权资金费率热力指数
- 期权全景指标：25-Delta Skew、期限结构（近远月 IV 差）、VRP（IV - RV）
- 宏观事件（FOMC / CPI / 非农）历史 1h / 4h / 24h BTC/ETH 平均振幅与方向分布
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from alphalynx_shared.types import HUNDRED, ONE, ZERO, utc_now


@dataclass(frozen=True, slots=True)
class PanoramicIndexSnapshot:
    """单次全景合成指标计算输出。"""

    equal_weight_index: Decimal
    altcoin_season_index: Decimal
    global_weighted_funding_heat: Decimal
    opt_25d_skew: Decimal
    opt_term_structure_iv_diff: Decimal
    opt_vrp: Decimal
    computed_at: datetime
    components: dict[str, str]


@dataclass(frozen=True, slots=True)
class MacroImpactStatsSummary:
    """单个宏观事件类型与窗口的历史振幅统计输出。"""

    event_code: str
    asset_symbol: str
    window_label: str  # 1h | 4h | 24h
    sample_count: int
    avg_abs_move_pct: Decimal
    max_move_pct: Decimal
    up_probability_pct: Decimal


class SyntheticIndexEngine:
    """全市场全景 synthetic 指标计算器（严格 Decimal 计算，喂给雷达 / 策略 / AI）。"""

    @staticmethod
    def compute_equal_weight_index(returns_pct_by_symbol: dict[str, Decimal]) -> Decimal:
        """以基准 100 起算全市场等权指数。"""
        if not returns_pct_by_symbol:
            return HUNDRED
        avg_ret = sum(returns_pct_by_symbol.values(), ZERO) / Decimal(len(returns_pct_by_symbol))
        return (HUNDRED * (ONE + avg_ret / HUNDRED)).quantize(Decimal("0.0001"))

    @staticmethod
    def compute_altcoin_season_index(
        *,
        btc_90d_return_pct: Decimal,
        alt_90d_returns_pct: dict[str, Decimal],
    ) -> Decimal:
        """山寨季强弱指数 (0-100)：90 天跑赢 BTC 的主流非 BTC 币种数量占比。"""
        if not alt_90d_returns_pct:
            return ZERO
        outperformers = sum(1 for ret in alt_90d_returns_pct.values() if ret > btc_90d_return_pct)
        return ((Decimal(outperformers) / Decimal(len(alt_90d_returns_pct))) * HUNDRED).quantize(
            Decimal("0.01")
        )

    @staticmethod
    def compute_weighted_funding_heat(
        funding_with_oi: list[tuple[Decimal, Decimal]],
    ) -> Decimal:
        """计算 OI 加权全网年化资金费率热力指数（% 年化，3 次/天 * 365）。"""
        total_oi = sum((max(ZERO, oi) for _, oi in funding_with_oi), ZERO)
        if total_oi <= ZERO:
            return ZERO
        weighted_8h = sum(
            (rate * max(ZERO, oi) for rate, oi in funding_with_oi), ZERO
        ) / total_oi
        return (weighted_8h * Decimal("1095") * HUNDRED).quantize(Decimal("0.0001"))

    @staticmethod
    def compute_option_panoramic_indices(
        *,
        put_25d_iv_pct: Decimal,
        call_25d_iv_pct: Decimal,
        near_atm_iv_pct: Decimal,
        far_atm_iv_pct: Decimal,
        realized_vol_30d_pct: Decimal,
    ) -> tuple[Decimal, Decimal, Decimal]:
        """计算 25D Skew (看跌避险溢价)、期限结构 (远月-近月 IV) 与 VRP (IV - RV)。"""
        skew_25d = (put_25d_iv_pct - call_25d_iv_pct).quantize(Decimal("0.0001"))
        term_diff = (far_atm_iv_pct - near_atm_iv_pct).quantize(Decimal("0.0001"))
        vrp = (near_atm_iv_pct - realized_vol_30d_pct).quantize(Decimal("0.0001"))
        return skew_25d, term_diff, vrp

    @classmethod
    def build_snapshot(
        cls,
        *,
        returns_pct_by_symbol: dict[str, Decimal],
        btc_90d_return_pct: Decimal,
        alt_90d_returns_pct: dict[str, Decimal],
        funding_with_oi: list[tuple[Decimal, Decimal]],
        put_25d_iv_pct: Decimal,
        call_25d_iv_pct: Decimal,
        near_atm_iv_pct: Decimal,
        far_atm_iv_pct: Decimal,
        realized_vol_30d_pct: Decimal,
    ) -> PanoramicIndexSnapshot:
        eq_idx = cls.compute_equal_weight_index(returns_pct_by_symbol)
        alt_idx = cls.compute_altcoin_season_index(
            btc_90d_return_pct=btc_90d_return_pct,
            alt_90d_returns_pct=alt_90d_returns_pct,
        )
        heat = cls.compute_weighted_funding_heat(funding_with_oi)
        skew_25d, term_diff, vrp = cls.compute_option_panoramic_indices(
            put_25d_iv_pct=put_25d_iv_pct,
            call_25d_iv_pct=call_25d_iv_pct,
            near_atm_iv_pct=near_atm_iv_pct,
            far_atm_iv_pct=far_atm_iv_pct,
            realized_vol_30d_pct=realized_vol_30d_pct,
        )
        return PanoramicIndexSnapshot(
            equal_weight_index=eq_idx,
            altcoin_season_index=alt_idx,
            global_weighted_funding_heat=heat,
            opt_25d_skew=skew_25d,
            opt_term_structure_iv_diff=term_diff,
            opt_vrp=vrp,
            computed_at=utc_now(),
            components={
                "universe_size": str(len(returns_pct_by_symbol)),
                "alts_tracked": str(len(alt_90d_returns_pct)),
                "funding_pairs": str(len(funding_with_oi)),
            },
        )

    @staticmethod
    def compute_macro_event_impacts(
        *,
        event_code: str,
        asset_symbol: str,
        window_label: str,
        signed_moves_pct: list[Decimal],
    ) -> MacroImpactStatsSummary:
        """统计历次 FOMC / CPI / 非农发布后指定窗口 (1h/4h/24h) 的振幅与上涨概率。"""
        if not signed_moves_pct:
            return MacroImpactStatsSummary(
                event_code=event_code.upper(),
                asset_symbol=asset_symbol.upper(),
                window_label=window_label,
                sample_count=0,
                avg_abs_move_pct=ZERO,
                max_move_pct=ZERO,
                up_probability_pct=Decimal("50"),
            )
        n = len(signed_moves_pct)
        abs_moves = [abs(m) for m in signed_moves_pct]
        avg_abs = (sum(abs_moves, ZERO) / Decimal(n)).quantize(Decimal("0.0001"))
        max_mv = max(abs_moves).quantize(Decimal("0.0001"))
        ups = sum(1 for m in signed_moves_pct if m > ZERO)
        up_prob = ((Decimal(ups) / Decimal(n)) * HUNDRED).quantize(Decimal("0.01"))
        return MacroImpactStatsSummary(
            event_code=event_code.upper(),
            asset_symbol=asset_symbol.upper(),
            window_label=window_label,
            sample_count=n,
            avg_abs_move_pct=avg_abs,
            max_move_pct=max_mv,
            up_probability_pct=up_prob,
        )
