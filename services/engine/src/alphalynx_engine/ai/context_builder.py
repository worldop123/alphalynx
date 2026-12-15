"""AI 结构化输入构建器：只发送预计算的高密度市场摘要，严控 Token 预算。"""

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import ZERO


def _fmt(val: Decimal | int | str | None, digits: int = 4) -> str:
    if val is None:
        return "N/A"
    if isinstance(val, Decimal):
        return f"{val:.{digits}f}".rstrip("0").rstrip(".") or "0"
    return str(val)


@dataclass(frozen=True, slots=True)
class StructuredMarketSummary:
    """压缩后提交给多专家委员会的结构化市场摘要与确定性 Hash。"""

    symbol: str
    timeframe: str
    last_price: Decimal
    trends_by_tf: dict[str, str] = field(
        default_factory=dict
    )  # e.g. {"15m": "up", "1h": "up", "4h": "range"}
    indicators: dict[str, str] = field(default_factory=dict)  # EMA/RSI/ADX/MACD/BB/ATR
    support_levels: tuple[Decimal, ...] = ()
    resistance_levels: tuple[Decimal, ...] = ()
    funding_rate: Decimal = ZERO
    oi_change_pct: Decimal = ZERO
    long_short_ratio: Decimal = Decimal("1")
    liquidation_1h_usdt: Decimal = ZERO
    volatility_pct: Decimal = ZERO
    position_side: str = "flat"  # long | short | flat
    position_qty: Decimal = ZERO
    unrealized_pnl_usdt: Decimal = ZERO
    sentiment_summary: str = ""
    summary_hash: str = ""
    compact_prompt_text: str = ""
    estimated_tokens: int = 0


class MarketContextBuilder:
    """结构化摘要构建器（控制字符与 Token 上限，避免原始 K 线膨胀消耗 Token）。"""

    def __init__(self, *, max_prompt_chars: int = 1800) -> None:
        self._max_chars = max(400, max_prompt_chars)

    def build(
        self,
        *,
        symbol: str,
        timeframe: str,
        last_price: Decimal,
        trends_by_tf: dict[str, str] | None = None,
        indicators: dict[str, Any] | None = None,
        support_levels: list[Decimal] | tuple[Decimal, ...] = (),
        resistance_levels: list[Decimal] | tuple[Decimal, ...] = (),
        funding_rate: Decimal = ZERO,
        oi_change_pct: Decimal = ZERO,
        long_short_ratio: Decimal = Decimal("1"),
        liquidation_1h_usdt: Decimal = ZERO,
        volatility_pct: Decimal = ZERO,
        position_side: str = "flat",
        position_qty: Decimal = ZERO,
        unrealized_pnl_usdt: Decimal = ZERO,
        sentiment_summary: str = "",
    ) -> StructuredMarketSummary:
        """从预计算指标与持仓状态构建紧凑结构化摘要及 SHA-256 缓存指纹。"""
        raw_inds = indicators or {}
        compact_inds: dict[str, str] = {}
        for k, v in raw_inds.items():
            # 过滤掉任何误传的大数组/原始 K 线列表，严格保持标量摘要
            if isinstance(v, (list, tuple)) and len(v) > 6:
                continue
            if isinstance(v, dict):
                compact_inds[str(k)] = ",".join(
                    f"{sub_k}:{_fmt(sub_v, 2)}" for sub_k, sub_v in list(v.items())[:4]
                )
            elif isinstance(v, Decimal):
                compact_inds[str(k)] = _fmt(v, 4)
            else:
                compact_inds[str(k)] = str(v)

        tf_map = dict(trends_by_tf or {timeframe: "neutral"})
        sup = tuple(support_levels[:3])
        res = tuple(resistance_levels[:3])

        canonical_payload = {
            "symbol": symbol,
            "timeframe": timeframe,
            "price": _fmt(last_price, 4),
            "trends": tf_map,
            "indicators": compact_inds,
            "support": [_fmt(x, 2) for x in sup],
            "resistance": [_fmt(x, 2) for x in res],
            "funding": _fmt(funding_rate, 6),
            "oi_chg_pct": _fmt(oi_change_pct, 2),
            "ls_ratio": _fmt(long_short_ratio, 2),
            "liq_1h_usdt": _fmt(liquidation_1h_usdt, 0),
            "vol_pct": _fmt(volatility_pct, 2),
            "pos": f"{position_side}:{_fmt(position_qty, 4)}({_fmt(unrealized_pnl_usdt, 2)}U)",
            "sentiment": sentiment_summary[:240],
        }
        canonical_json = json.dumps(canonical_payload, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

        text = (
            f"标的={symbol} 周期={timeframe} 现价={canonical_payload['price']}\n"
            f"多周期趋势={json.dumps(tf_map, ensure_ascii=False)}\n"
            f"核心指标={json.dumps(compact_inds, ensure_ascii=False)}\n"
            f"支撑位={canonical_payload['support']} 阻力位={canonical_payload['resistance']}\n"
            f"资金流: 资金费率={canonical_payload['funding']}, "
            f"OI变化={canonical_payload['oi_chg_pct']}%, "
            f"多空比={canonical_payload['ls_ratio']}, 1h爆仓={canonical_payload['liq_1h_usdt']}U, "
            f"波动率={canonical_payload['vol_pct']}%\n"
            f"当前持仓={canonical_payload['pos']}\n"
            f"新闻情绪={canonical_payload['sentiment'] or '中性'}"
        )[: self._max_chars]

        # 粗略按中文+JSON 混合 ~2.5 字符/token 估算
        est_tokens = max(1, len(text) // 2)

        return StructuredMarketSummary(
            symbol=symbol,
            timeframe=timeframe,
            last_price=last_price,
            trends_by_tf=tf_map,
            indicators=compact_inds,
            support_levels=sup,
            resistance_levels=res,
            funding_rate=funding_rate,
            oi_change_pct=oi_change_pct,
            long_short_ratio=long_short_ratio,
            liquidation_1h_usdt=liquidation_1h_usdt,
            volatility_pct=volatility_pct,
            position_side=position_side,
            position_qty=position_qty,
            unrealized_pnl_usdt=unrealized_pnl_usdt,
            sentiment_summary=sentiment_summary,
            summary_hash=digest,
            compact_prompt_text=text,
            estimated_tokens=est_tokens,
        )
