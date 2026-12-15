"""Lynx Hub 策略市场业绩核验、实时跟单同步与防作弊引擎。"""

import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import Bot, BotFill, CopyFollowConfig, EquitySnapshot
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
)
from alphalynx_shared.types import ONE, ZERO, utc_now

from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield

_HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class VerifiedBotStats:
    """严格由平台真实流水与净值快照算出的可信业绩（禁止手工填报）。"""

    verified_env: str
    roi_pct: Decimal
    sharpe_ratio: Decimal
    max_drawdown_pct: Decimal
    running_days: int
    total_fills: int


def compute_verified_bot_metrics(
    bot: Bot,
    snapshots: list[EquitySnapshot],
    fills_count: int,
    *,
    now: datetime | None = None,
) -> VerifiedBotStats:
    """根据平台持久化净值快照与成交记录计算不可伪造的收益率/夏普/回撤/运行天数。"""
    ref_now = now or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=UTC)
    created_t = bot.created_at
    if created_t.tzinfo is None:
        created_t = created_t.replace(tzinfo=UTC)
    running_days = max(0, (ref_now - created_t).days)

    alloc = bot.allocated_equity_usdt if bot.allocated_equity_usdt > ZERO else ONE
    ordered = sorted(snapshots, key=lambda s: s.snapshot_at)
    if ordered:
        latest_eq = ordered[-1].equity_usdt
        roi = ((latest_eq - alloc) / alloc * _HUNDRED).quantize(Decimal("0.01"))
        peak = alloc
        max_dd = ZERO
        returns: list[float] = []
        prev_eq = alloc
        for snap in ordered:
            eq = snap.equity_usdt
            if eq > peak:
                peak = eq
            if peak > ZERO:
                dd = ((peak - eq) / peak) * _HUNDRED
                if dd > max_dd:
                    max_dd = dd
            if prev_eq > ZERO:
                returns.append(float((eq - prev_eq) / prev_eq))
            prev_eq = eq
        sharpe = ZERO
        if len(returns) >= 2:
            mean_r = sum(returns) / len(returns)
            var_r = sum((r - mean_r) ** 2 for r in returns) / (len(returns) - 1)
            std_r = math.sqrt(var_r)
            if std_r > 1e-9:
                sharpe = Decimal(str(round((mean_r / std_r) * math.sqrt(252.0), 2)))
    else:
        roi = (((bot.current_equity_usdt - alloc) / alloc) * _HUNDRED).quantize(Decimal("0.01"))
        peak = max(alloc, bot.peak_equity_usdt)
        max_dd = (
            ((peak - bot.current_equity_usdt) / peak) * _HUNDRED if peak > ZERO else ZERO
        ).quantize(Decimal("0.01"))
        sharpe = ZERO

    return VerifiedBotStats(
        verified_env=bot.environment,
        roi_pct=roi,
        sharpe_ratio=sharpe,
        max_drawdown_pct=max_dd.quantize(Decimal("0.01")),
        running_days=running_days,
        total_fills=fills_count,
    )


@dataclass(frozen=True, slots=True)
class LeaderTradeSignal:
    """带单员私有数据流捕获到的实时开/平仓同步信号。"""

    leader_user_id: str
    exchange: str
    symbol: str
    side: OrderSide
    notional_usdt: Decimal
    reference_price: Decimal
    stop_loss_price: Decimal
    reduce_only: bool = False


@dataclass(frozen=True, slots=True)
class CopyExecutionOutcome:
    """单个跟单者经过自身 LynxShield 审核后的跟单裁决。"""

    follower_user_id: str
    config_id: str
    executed: bool
    paused_by_drawdown: bool
    risk_decision: str
    quantity: Decimal
    reason: str


class CopyTradingEngine:
    """实时跟单分发引擎：按比例缩放 -> 回撤上限检查 -> 跟单者独立风控裁决。"""

    def __init__(self, *, shield: LynxShield) -> None:
        self._shield = shield

    def fanout_leader_trade(
        self,
        signal: LeaderTradeSignal,
        *,
        followers: list[tuple[CopyFollowConfig, RiskPolicy, AccountRiskSnapshot]],
    ) -> list[CopyExecutionOutcome]:
        outcomes: list[CopyExecutionOutcome] = []
        for cfg, policy, acct in followers:
            if cfg.status != "active":
                continue
            # 自动止损回撤熔断检查
            if cfg.current_drawdown_pct >= cfg.max_drawdown_pct:
                cfg.status = "paused_drawdown"
                outcomes.append(
                    CopyExecutionOutcome(
                        follower_user_id=str(cfg.user_id),
                        config_id=str(cfg.id),
                        executed=False,
                        paused_by_drawdown=True,
                        risk_decision="rejected",
                        quantity=ZERO,
                        reason=(
                            f"跟单回撤 {cfg.current_drawdown_pct}% 已达上限 "
                            f"{cfg.max_drawdown_pct}%，自动停止跟单"
                        ),
                    )
                )
                continue

            scaled_notional = min(
                cfg.max_per_trade_usdt,
                signal.notional_usdt * cfg.copy_ratio,
            )
            if scaled_notional <= ZERO or signal.reference_price <= ZERO:
                continue
            qty = (scaled_notional / signal.reference_price).quantize(Decimal("0.0001"))
            if qty <= ZERO:
                continue

            intent = OrderIntent(
                intent_id=f"copy-{uuid.uuid4().hex[:12]}",
                tenant_id=str(cfg.tenant_id),
                user_id=str(cfg.user_id),
                bot_id=f"copy:{cfg.listing_id}",
                credential_id=str(cfg.exchange_account_id),
                exchange=ExchangeId(signal.exchange.strip().lower()),
                environment=AccountEnvironment.LIVE,
                market_type=MarketType.LINEAR_PERP,
                symbol=signal.symbol,
                side=signal.side,
                order_type=OrderType.MARKET,
                quantity=qty,
                price=None,
                reference_price=signal.reference_price,
                leverage=min(policy.max_leverage, Decimal("3")),
                reduce_only=signal.reduce_only,
                stop_loss_price=signal.stop_loss_price,
                strategy_code="copy_trading",
            )
            verdict = self._shield.evaluate(intent, policy=policy, account=acct)
            final_qty = (
                verdict.adjusted_intent.quantity
                if verdict.adjusted_intent is not None
                else intent.quantity
            )
            outcomes.append(
                CopyExecutionOutcome(
                    follower_user_id=str(cfg.user_id),
                    config_id=str(cfg.id),
                    executed=(verdict.decision == RiskDecision.APPROVED),
                    paused_by_drawdown=False,
                    risk_decision=verdict.decision.value,
                    quantity=final_qty if verdict.decision == RiskDecision.APPROVED else ZERO,
                    reason=verdict.reason,
                )
            )
        return outcomes


class AntiCheatDetector:
    """Lynx Hub 防作弊检测器：刷单刷业绩 & 同人多账号关联跟单检测。"""

    @staticmethod
    def detect_wash_stat_padding(fills: list[BotFill]) -> list[dict[str, Any]]:
        """检测 3 秒内同币种等量反向平仓刷量/刷胜率行为。"""
        ordered = sorted(fills, key=lambda f: f.executed_at)
        alerts: list[dict[str, Any]] = []
        for idx in range(len(ordered) - 1):
            a, b = ordered[idx], ordered[idx + 1]
            dt = (b.executed_at - a.executed_at).total_seconds()
            if (
                a.symbol == b.symbol
                and a.side != b.side
                and dt <= 3.0
                and abs(a.amount - b.amount) <= Decimal("0.0001")
            ):
                alerts.append(
                    {
                        "flag_type": "wash_stat_padding",
                        "symbol": a.symbol,
                        "delta_seconds": round(dt, 2),
                        "amount": str(a.amount),
                    }
                )
        return alerts

    @staticmethod
    def detect_multi_account_self_follow(
        *,
        leader_user_id: str,
        follower_user_id: str,
        leader_ips: set[str],
        follower_ips: set[str],
        mutual_following_pairs: set[tuple[str, str]],
    ) -> list[dict[str, Any]]:
        """检测同人多号互跟、共享登录 IP 或双向互刷返佣作弊。"""
        alerts: list[dict[str, Any]] = []
        if leader_user_id == follower_user_id:
            alerts.append({"flag_type": "self_follow_same_user", "severity": "critical"})
        shared_ips = leader_ips & follower_ips
        if shared_ips:
            alerts.append(
                {
                    "flag_type": "multi_account_shared_ip",
                    "severity": "high",
                    "shared_ips": sorted(shared_ips),
                }
            )
        if (follower_user_id, leader_user_id) in mutual_following_pairs:
            alerts.append(
                {
                    "flag_type": "mutual_cross_follow_ring",
                    "severity": "high",
                }
            )
        return alerts
