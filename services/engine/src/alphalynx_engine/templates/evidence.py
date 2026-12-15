"""模板实证与自动衰退下架引擎（90d/365d 滚动回测 + Walk-Forward + 官方影子盘监控）。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import ONE, ZERO, utc_now

from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.templates.catalog import (
    OFFICIAL_TEMPLATE_CATALOG,
    StrategyParameterTemplate,
)


@dataclass(frozen=True, slots=True)
class TemplateEvidenceRecord:
    """单个官方模板的每周滚动回测、样本外 Walk-Forward 与官方影子盘实证记录。"""

    template_id: str
    strategy_key: str
    rolling_90d_return_pct: Decimal
    rolling_365d_return_pct: Decimal
    rolling_90d_drawdown_pct: Decimal
    historical_max_drawdown_pct: Decimal
    rolling_90d_sharpe: Decimal
    walk_forward_score: Decimal  # [0, 1]
    shadow_30d_return_pct: Decimal
    shadow_drawdown_pct: Decimal
    shadow_live_days: int = 30
    recommendation_status: str = "recommended"  # recommended | watch | demoted_decay
    demotion_reason_zh: str | None = None
    is_featured: bool = True
    rank_weight: int = 100
    evaluated_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "strategy_key": self.strategy_key,
            "rolling_90d_return_pct": format(self.rolling_90d_return_pct, "f"),
            "rolling_365d_return_pct": format(self.rolling_365d_return_pct, "f"),
            "rolling_90d_drawdown_pct": format(self.rolling_90d_drawdown_pct, "f"),
            "historical_max_drawdown_pct": format(self.historical_max_drawdown_pct, "f"),
            "rolling_90d_sharpe": format(self.rolling_90d_sharpe, "f"),
            "walk_forward_score": format(self.walk_forward_score, "f"),
            "shadow_30d_return_pct": format(self.shadow_30d_return_pct, "f"),
            "shadow_drawdown_pct": format(self.shadow_drawdown_pct, "f"),
            "shadow_live_days": self.shadow_live_days,
            "recommendation_status": self.recommendation_status,
            "demotion_reason_zh": self.demotion_reason_zh,
            "is_featured": self.is_featured,
            "rank_weight": self.rank_weight,
            "evaluated_at": self.evaluated_at.isoformat(),
        }


class TemplateEvidenceEvaluator:
    """每周实证检验与策略衰退自动降权下架评估器。"""

    def evaluate_metrics(
        self,
        *,
        template_id: str,
        strategy_key: str,
        rolling_90d_return_pct: Decimal,
        rolling_365d_return_pct: Decimal,
        rolling_90d_drawdown_pct: Decimal,
        historical_max_drawdown_pct: Decimal,
        rolling_90d_sharpe: Decimal,
        walk_forward_score: Decimal,
        shadow_30d_return_pct: Decimal,
        shadow_drawdown_pct: Decimal,
        shadow_live_days: int = 30,
    ) -> TemplateEvidenceRecord:
        """评估 90 天滚动回撤、夏普、Walk-Forward 与影子盘偏差，触发衰退则自动降权下架推荐位。"""
        reasons: list[str] = []
        if rolling_90d_sharpe < ZERO:
            reasons.append(f"近 90 天滚动夏普为负（{rolling_90d_sharpe}）")
        if (
            historical_max_drawdown_pct > ZERO
            and rolling_90d_drawdown_pct > historical_max_drawdown_pct
        ):
            reasons.append(
                f"近 90 天回撤（{rolling_90d_drawdown_pct}%）超出历史极值"
                f"（{historical_max_drawdown_pct}%）"
            )
        if shadow_drawdown_pct > historical_max_drawdown_pct > ZERO:
            reasons.append(f"官方影子盘实时回撤（{shadow_drawdown_pct}%）击穿历史极值")
        if walk_forward_score < Decimal("0.35"):
            reasons.append(f"Walk-Forward 样本外稳健分过低（{walk_forward_score}）")

        if reasons:
            return TemplateEvidenceRecord(
                template_id=template_id,
                strategy_key=strategy_key,
                rolling_90d_return_pct=rolling_90d_return_pct,
                rolling_365d_return_pct=rolling_365d_return_pct,
                rolling_90d_drawdown_pct=rolling_90d_drawdown_pct,
                historical_max_drawdown_pct=historical_max_drawdown_pct,
                rolling_90d_sharpe=rolling_90d_sharpe,
                walk_forward_score=walk_forward_score,
                shadow_30d_return_pct=shadow_30d_return_pct,
                shadow_drawdown_pct=shadow_drawdown_pct,
                shadow_live_days=shadow_live_days,
                recommendation_status="demoted_decay",
                demotion_reason_zh="暂不推荐（策略衰退）：" + "；".join(reasons),
                is_featured=False,
                rank_weight=5,
            )

        is_watch = rolling_90d_sharpe < Decimal("0.6") or walk_forward_score < Decimal("0.55")
        return TemplateEvidenceRecord(
            template_id=template_id,
            strategy_key=strategy_key,
            rolling_90d_return_pct=rolling_90d_return_pct,
            rolling_365d_return_pct=rolling_365d_return_pct,
            rolling_90d_drawdown_pct=rolling_90d_drawdown_pct,
            historical_max_drawdown_pct=historical_max_drawdown_pct,
            rolling_90d_sharpe=rolling_90d_sharpe,
            walk_forward_score=walk_forward_score,
            shadow_30d_return_pct=shadow_30d_return_pct,
            shadow_drawdown_pct=shadow_drawdown_pct,
            shadow_live_days=shadow_live_days,
            recommendation_status="watch" if is_watch else "recommended",
            demotion_reason_zh=None,
            is_featured=not is_watch,
            rank_weight=60 if is_watch else 100,
        )

    async def run_weekly_evidence_refresh(
        self,
        *,
        bars: list[NormalizedKline],
        templates: list[StrategyParameterTemplate] | None = None,
        historical_dd_baseline_pct: Decimal = Decimal("18"),
        shadow_metrics_by_id: dict[str, tuple[Decimal, Decimal]] | None = None,
    ) -> list[TemplateEvidenceRecord]:
        """复用 BacktestEngine 对指定模板列表重跑 90d/365d 回测与前后样本外 Walk-Forward 校验。"""
        targets = templates if templates is not None else OFFICIAL_TEMPLATE_CATALOG[:5]
        bt_engine = BacktestEngine()
        results: list[TemplateEvidenceRecord] = []
        split_idx = max(1, (len(bars) * 2) // 3)
        oos_bars = bars[split_idx:] if len(bars) >= 6 else bars
        recent_90_bars = bars[-min(len(bars), 90) :]

        for tpl in targets:
            cfg_full = BacktestConfig(
                strategy_code=tpl.strategy_key,
                strategy_params=dict(tpl.params),
                symbol=tpl.symbol,
                trading_mode=tpl.trading_mode,
                initial_capital_usdt=max(tpl.min_capital_usdt, Decimal("1000")),
            )
            res_365 = await bt_engine.run(cfg_full, bars)
            res_90 = await bt_engine.run(cfg_full, recent_90_bars)
            res_oos = await bt_engine.run(cfg_full, oos_bars)

            is_sh = res_365.metrics.sharpe_ratio
            oos_sh = res_oos.metrics.sharpe_ratio
            if is_sh > ZERO:
                wf_raw = oos_sh / is_sh
                wf_score = max(ZERO, min(ONE, wf_raw)).quantize(Decimal("0.01"))
            else:
                wf_score = Decimal("0.50") if oos_sh >= ZERO else Decimal("0.20")

            s_ret, s_dd = (shadow_metrics_by_id or {}).get(
                tpl.template_id,
                (
                    (res_90.metrics.total_return_pct * Decimal("0.85")).quantize(Decimal("0.01")),
                    res_90.metrics.max_drawdown_pct,
                ),
            )
            rec = self.evaluate_metrics(
                template_id=tpl.template_id,
                strategy_key=tpl.strategy_key,
                rolling_90d_return_pct=res_90.metrics.total_return_pct,
                rolling_365d_return_pct=res_365.metrics.total_return_pct,
                rolling_90d_drawdown_pct=res_90.metrics.max_drawdown_pct,
                historical_max_drawdown_pct=max(
                    historical_dd_baseline_pct, res_365.metrics.max_drawdown_pct
                ),
                rolling_90d_sharpe=res_90.metrics.sharpe_ratio,
                walk_forward_score=wf_score,
                shadow_30d_return_pct=s_ret,
                shadow_drawdown_pct=s_dd,
            )
            results.append(rec)
        return sorted(results, key=lambda r: r.rank_weight, reverse=True)
