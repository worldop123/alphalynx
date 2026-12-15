"""Lynx Radar 动态币池 RadarUniverse、AND/OR 条件树筛选器、套餐权限与安全门禁。"""

from dataclasses import asdict
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import AccountEnvironment, PlanTier, RadarOpportunityType, TradingMode
from alphalynx_shared.types import ONE, ZERO, to_utc_ms, utc_now

from alphalynx_engine.radar.models import (
    RadarOpportunityReport,
    RadarUniverseRule,
    RotationDecision,
)
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker

_BPS_TO_PCT = Decimal("0.01")


def _get_field_value(report: RadarOpportunityReport, field_name: str) -> Decimal | str:
    if field_name == "score":
        return report.score
    if field_name == "l1_score":
        return report.l1_score
    if field_name == "l2_score":
        return report.l2_score
    if field_name == "last_price":
        return report.last_price
    if field_name == "opportunity_type":
        return report.opportunity_type.value
    if field_name == "exchange":
        return report.exchange.value
    if field_name in report.factors:
        return report.factors[field_name]
    return ZERO


class ConditionTreeEvaluator:
    """递归评估用户自定义的 AND / OR 条件树筛选器。

    树节点结构示例：
    {
      "op": "AND",
      "rules": [
        {"factor": "score", "cmp": ">=", "value": "65"},
        {"op": "OR", "rules": [
          {"factor": "volume_surge_mult", "cmp": ">", "value": "2.0"},
          {"factor": "funding_arb_net_annualized_pct", "cmp": ">=", "value": "15"}
        ]}
      ]
    }
    """

    @classmethod
    def matches(
        cls,
        tree: dict[str, Any],
        report: RadarOpportunityReport,
    ) -> bool:
        if not tree:
            return True
        if "op" in tree:
            op = str(tree["op"]).upper()
            children = list(tree.get("rules") or [])
            if not children:
                return True
            if op == "OR":
                return any(cls.matches(child, report) for child in children)
            return all(cls.matches(child, report) for child in children)

        factor = str(tree.get("factor") or "")
        cmp_op = str(tree.get("cmp") or ">=").strip()
        raw_val = tree.get("value")
        if not factor:
            return True

        actual = _get_field_value(report, factor)
        if isinstance(actual, str):
            target_s = str(raw_val)
            if cmp_op in ("=", "==", "eq"):
                return actual == target_s
            if cmp_op in ("!=", "ne"):
                return actual != target_s
            if cmp_op == "in" and isinstance(raw_val, (list, tuple, set)):
                return actual in {str(x) for x in raw_val}
            return False

        target_d = Decimal(str(raw_val))
        if cmp_op in (">", "gt"):
            return actual > target_d
        if cmp_op in (">=", "gte"):
            return actual >= target_d
        if cmp_op in ("<", "lt"):
            return actual < target_d
        if cmp_op in ("<=", "lte"):
            return actual <= target_d
        if cmp_op in ("=", "==", "eq"):
            return actual == target_d
        if cmp_op in ("!=", "ne"):
            return actual != target_d
        return False


class SavedFilterMatcher:
    """增量实时匹配平台所有已保存用户自定义筛选器并在命中时触发提醒。"""

    def __init__(self) -> None:
        self._filters: dict[str, tuple[str, dict[str, Any]]] = {}  # filter_id -> (user_id, tree)

    def register_filter(self, *, filter_id: str, user_id: str, tree: dict[str, Any]) -> None:
        self._filters[filter_id] = (user_id, tree)

    def unregister_filter(self, filter_id: str) -> None:
        self._filters.pop(filter_id, None)

    def match_batch(
        self,
        reports: list[RadarOpportunityReport],
    ) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        for filter_id, (user_id, tree) in self._filters.items():
            matched = [
                {
                    "symbol": rep.symbol,
                    "exchange": rep.exchange.value,
                    "score": format(rep.score, "f"),
                    "opportunity_type": rep.opportunity_type.value,
                }
                for rep in reports
                if ConditionTreeEvaluator.matches(tree, rep)
            ]
            if matched:
                hits.append(
                    {
                        "filter_id": filter_id,
                        "user_id": user_id,
                        "matched": matched,
                    }
                )
        return hits


class RadarUniverseManager:
    """RadarUniverse 动态选币与换仓控制器（轮换周期 + 冷却期 + 换币成本检验 + 单币敞口限制）。"""

    def __init__(self) -> None:
        self._last_rotated_ms: dict[str, int] = {}
        self._removed_at_ms: dict[tuple[str, str], int] = {}

    def evaluate_rotation(
        self,
        *,
        bot_id: str,
        rule: RadarUniverseRule,
        current_pool: list[str],
        opportunities: list[RadarOpportunityReport],
        now_ms: int = 0,
    ) -> RotationDecision:
        ts_ms = now_ms or to_utc_ms(utc_now())
        last_rot = self._last_rotated_ms.get(bot_id)
        if last_rot is not None and (ts_ms - last_rot) < rule.rotation_interval_seconds * 1000:
            return RotationDecision(
                keep=tuple(current_pool),
                add=(),
                remove=(),
                final_pool=tuple(current_pool),
                removal_action=rule.on_remove_action,
                max_symbol_position_usdt=rule.max_symbol_position_usdt,
            )

        # 1. 按规则筛选并排序合格候选
        allowed_types = set(rule.opportunity_types)
        candidates: list[RadarOpportunityReport] = []
        rep_by_symbol: dict[str, RadarOpportunityReport] = {}
        for rep in opportunities:
            rep_by_symbol[rep.symbol] = rep
            if rep.score < rule.min_score:
                continue
            if allowed_types and rep.opportunity_type not in allowed_types:
                continue
            if rule.condition_tree and not ConditionTreeEvaluator.matches(rule.condition_tree, rep):
                continue
            candidates.append(rep)

        candidates.sort(
            key=lambda r: (
                _get_field_value(r, rule.sort_by)
                if isinstance(_get_field_value(r, rule.sort_by), Decimal)
                else r.score
            ),
            reverse=True,
        )

        target_top_syms = [r.symbol for r in candidates[: rule.top_n]]
        kept = [sym for sym in current_pool if sym in target_top_syms]
        removed = [sym for sym in current_pool if sym not in kept]

        # 2. 检查换币成本（边际优势需覆盖双边换手手续费+滑点）与冷却期
        kept_scores = [rep_by_symbol[s].score for s in kept if s in rep_by_symbol]
        min_kept_score = min(kept_scores) if kept_scores else ZERO
        required_edge_score = (
            rule.estimated_switch_cost_bps + rule.min_edge_over_cost_bps
        ) * _BPS_TO_PCT

        added: list[str] = []
        blocked_cooldown: list[str] = []
        blocked_cost: list[str] = []

        for rep in candidates:
            if len(kept) + len(added) >= rule.top_n:
                break
            if rep.symbol in kept or rep.symbol in added:
                continue
            last_rem = self._removed_at_ms.get((bot_id, rep.symbol))
            if last_rem is not None and (ts_ms - last_rem) < rule.cooldown_seconds * 1000:
                blocked_cooldown.append(rep.symbol)
                continue
            # 当旧币被替换时校验换手收益率优势
            if removed and (rep.score - min_kept_score) < required_edge_score:
                blocked_cost.append(rep.symbol)
                continue
            added.append(rep.symbol)

        for sym in removed:
            self._removed_at_ms[(bot_id, sym)] = ts_ms
        self._last_rotated_ms[bot_id] = ts_ms

        return RotationDecision(
            keep=tuple(kept),
            add=tuple(added),
            remove=tuple(removed),
            final_pool=tuple(kept + added),
            blocked_by_cooldown=tuple(blocked_cooldown),
            blocked_by_cost=tuple(blocked_cost),
            removal_action=rule.on_remove_action,
            max_symbol_position_usdt=rule.max_symbol_position_usdt,
        )


class RadarAutoTradeGuard:
    """安全门禁：new_listing / anomaly_alert 默认只提醒，自动交易必须激进及以上+风险签署。"""

    @staticmethod
    def check_auto_trade_eligibility(
        *,
        opportunity_type: RadarOpportunityType,
        trading_mode: TradingMode,
        auto_trade_enabled: bool,
        risk_acknowledged: bool,
    ) -> tuple[bool, str]:
        if not auto_trade_enabled:
            return True, "仅推送提醒（未开启自动交易）"
        if opportunity_type not in (
            RadarOpportunityType.NEW_LISTING,
            RadarOpportunityType.ANOMALY_ALERT,
        ):
            return True, "常规机会允许自动交易"
        if trading_mode not in (TradingMode.AGGRESSIVE, TradingMode.EXTREME):
            return (
                False,
                f"{opportunity_type.value} 属于高风险异动类机会，"
                "开启自动交易必须使用激进或极限模式",
            )
        if not risk_acknowledged:
            return (
                False,
                f"开启 {opportunity_type.value} 自动交易前必须单独签署高风险告知确认",
            )
        return True, "高危雷达自动交易安全门禁已通过"


class RadarTierFilter:
    """套餐权限控制：Free(Top 10 + 5分钟延迟) / Pro(全量实时) / Elite(全量+筛选器+动态币池+API)。"""

    @staticmethod
    def normalize_tier(raw_tier: str) -> PlanTier:
        t = (raw_tier or "free").strip().lower()
        if t in ("elite", "vip", "enterprise"):
            return PlanTier.ELITE
        if t == "pro":
            return PlanTier.PRO
        return PlanTier.FREE

    @classmethod
    def filter_for_tier(
        cls,
        reports: list[RadarOpportunityReport],
        *,
        plan_tier: str,
        now_ms: int = 0,
    ) -> list[RadarOpportunityReport]:
        tier = cls.normalize_tier(plan_tier)
        if tier in (PlanTier.PRO, PlanTier.ELITE):
            return list(reports)
        # Free 套餐：只允许查看 5 分钟(300s)前且排名前 10 的机会
        ts_ms = now_ms or to_utc_ms(utc_now())
        cutoff_ms = ts_ms - 300_000
        delayed = [r for r in reports if r.detected_at_ms <= cutoff_ms]
        return delayed[:10]

    @classmethod
    def require_elite_feature(cls, plan_tier: str, feature_name: str) -> tuple[bool, str]:
        tier = cls.normalize_tier(plan_tier)
        if tier != PlanTier.ELITE:
            return False, f"功能 [{feature_name}] 仅向 Elite 套餐开放，当前为 {tier.value}"
        return True, "OK"


async def publish_radar_updates(
    *,
    bus: RedisEventBus,
    seq_tracker: ChannelSequenceTracker,
    reports: list[RadarOpportunityReport],
    filter_hits: list[dict[str, Any]] | None = None,
    now_ms: int = 0,
) -> None:
    """同时发布到 Centrifugo/Redis Streams `radar:opportunities`、`radar:free` 与用户提醒频道。"""
    ts_ms = now_ms or to_utc_ms(utc_now())
    if reports:
        pro_payload = {"opportunities": [asdict(r) for r in reports]}
        await bus.publish(
            await seq_tracker.build_envelope(
                channel="radar:opportunities",
                event_type="radar_pro_update",
                environment=AccountEnvironment.LIVE,
                event_ts_ms=ts_ms,
                payload=pro_payload,
            )
        )
        delayed_top10 = RadarTierFilter.filter_for_tier(reports, plan_tier="free", now_ms=ts_ms)
        if delayed_top10:
            await bus.publish(
                await seq_tracker.build_envelope(
                    channel="radar:free",
                    event_type="radar_free_delayed_update",
                    environment=AccountEnvironment.LIVE,
                    event_ts_ms=ts_ms,
                    payload={"opportunities": [asdict(r) for r in delayed_top10]},
                )
            )

    for hit in filter_hits or []:
        await bus.publish(
            await seq_tracker.build_envelope(
                channel=f"user:{hit['user_id']}",
                event_type="radar_filter_alert",
                environment=AccountEnvironment.LIVE,
                event_ts_ms=ts_ms,
                payload=hit,
            )
        )


def _ensure_utc_ms(val: int) -> int:
    return val or int(ONE * ZERO)
