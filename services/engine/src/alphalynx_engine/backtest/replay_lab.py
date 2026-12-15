"""行情回放模拟器（Market Replay Lab：1–100 倍速手动练盘 + 策略演练 + Hub 挑战赛）。"""

import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import HUNDRED, ONE, ZERO, utc_now

from alphalynx_engine.core.events import BarEvent
from alphalynx_engine.core.registry import get_strategy_registry
from alphalynx_engine.core.strategy import BaseStrategy, CoreStrategyContext
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield


@dataclass(slots=True)
class ReplayFill:
    """回放练兵场成交记录（全 Decimal 精度，始终经过 Lynx Shield 审核）。"""

    order_id: str
    symbol: str
    side: OrderSide
    price: Decimal
    quantity: Decimal
    fee_usdt: Decimal
    realized_pnl_usdt: Decimal
    timestamp_ms: int
    source: str  # manual | strategy


@dataclass(frozen=True, slots=True)
class ReplayScorecard:
    """行情回放成绩单（可用于个人复盘与 Lynx Hub 回放挑战赛排名）。"""

    session_id: str
    symbol: str
    speed_multiplier: int
    initial_capital_usdt: Decimal
    final_equity_usdt: Decimal
    total_return_pct: Decimal
    max_drawdown_pct: Decimal
    win_rate_pct: Decimal
    trade_count: int
    bars_replayed: int
    mode: str  # manual | strategy
    strategy_key: str | None = None
    challenge_id: str | None = None
    finished_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "symbol": self.symbol,
            "speed_multiplier": self.speed_multiplier,
            "initial_capital_usdt": format(self.initial_capital_usdt, "f"),
            "final_equity_usdt": format(self.final_equity_usdt, "f"),
            "total_return_pct": format(self.total_return_pct, "f"),
            "max_drawdown_pct": format(self.max_drawdown_pct, "f"),
            "win_rate_pct": format(self.win_rate_pct, "f"),
            "trade_count": self.trade_count,
            "bars_replayed": self.bars_replayed,
            "mode": self.mode,
            "strategy_key": self.strategy_key,
            "challenge_id": self.challenge_id,
            "finished_at": self.finished_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class ReplayChallengeEntry:
    """Lynx Hub 回放挑战赛参赛排行榜条目。"""

    challenge_id: str
    user_id: str
    display_name: str
    scorecard: ReplayScorecard
    composite_score: Decimal


class MarketReplaySession:
    """支持 1–100 倍速的历史 K 线/盘口回放会话（所有下单必须经过 Lynx Shield）。"""

    def __init__(
        self,
        *,
        bars: list[NormalizedKline],
        initial_capital_usdt: Decimal = Decimal("10000"),
        speed_multiplier: int = 10,
        trading_mode: TradingMode = TradingMode.BALANCED,
        taker_fee_bps: Decimal = Decimal("5"),
        slippage_bps: Decimal = Decimal("2"),
        strategy_key: str | None = None,
        strategy_params: dict[str, Any] | None = None,
        challenge_id: str | None = None,
        shield_secret: str | None = None,
    ) -> None:
        if not bars:
            raise ValidationError("回放 K 线历史序列不能为空")
        if speed_multiplier < 1 or speed_multiplier > 100:
            raise ValidationError("回放倍速必须严格位于 1x 到 100x 之间")
        if initial_capital_usdt <= ZERO:
            raise ValidationError("初始练兵资金必须大于 0")

        self.session_id = f"replay-{uuid.uuid4().hex[:12]}"
        self._bars = sorted(bars, key=lambda b: b.open_time_ms)
        self.symbol = self._bars[0].symbol
        self.speed_multiplier = speed_multiplier
        self.challenge_id = challenge_id
        self._initial_capital = initial_capital_usdt
        self._cash_usdt = initial_capital_usdt
        self._position_qty = ZERO
        self._avg_entry = ZERO
        self._peak_equity = initial_capital_usdt
        self._max_dd_pct = ZERO
        self._cursor = 0
        self._taker_fee_bps = taker_fee_bps
        self._slippage_bps = slippage_bps
        self._fills: list[ReplayFill] = []
        self._equity_curve: list[dict[str, str]] = []
        self._trading_mode = trading_mode

        allowed = (strategy_key,) if strategy_key else ("manual_replay",)
        self._policy = RiskPolicy.from_mode(trading_mode, allowed_strategies=allowed)
        self._shield = LynxShield(signing_secret=shield_secret or secrets.token_hex(24))

        self._strategy_key = strategy_key
        self._strategy: BaseStrategy[Any] | None = None
        self._ctx: CoreStrategyContext | None = None
        if strategy_key:
            reg = get_strategy_registry()
            self._strategy = reg.instantiate(strategy_key, strategy_params or {})
            self._ctx = CoreStrategyContext(
                tenant_id="replay",
                user_id="replay-user",
                bot_id=self.session_id,
                credential_id="replay-cred",
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.SPOT,
                symbols=[self.symbol],
                strategy_key=strategy_key,
                allocated_capital=initial_capital_usdt,
            )
            self._strategy.bind_context(self._ctx)

    def set_speed(self, speed_multiplier: int) -> None:
        if speed_multiplier < 1 or speed_multiplier > 100:
            raise ValidationError("回放倍速必须位于 1x 到 100x 之间")
        self.speed_multiplier = speed_multiplier

    def current_bar(self) -> NormalizedKline:
        idx = min(max(0, self._cursor - 1), len(self._bars) - 1)
        return self._bars[idx]

    def current_orderbook(self) -> dict[str, Any]:
        """构造当前回放时刻的仿真盘口快照（买一/卖一）。"""
        bar = self.current_bar()
        half_spread = bar.close * Decimal("0.0002")
        return {
            "symbol": bar.symbol,
            "best_bid": str((bar.close - half_spread).quantize(Decimal("0.01"))),
            "best_ask": str((bar.close + half_spread).quantize(Decimal("0.01"))),
            "timestamp_ms": bar.open_time_ms,
        }

    def current_equity(self) -> Decimal:
        px = self.current_bar().close
        upnl = (px - self._avg_entry) * self._position_qty if self._position_qty != ZERO else ZERO
        return (self._cash_usdt + upnl).quantize(Decimal("0.01"))

    def _execute_intent(self, intent: OrderIntent, *, source: str) -> ReplayFill | None:
        eq = self.current_equity()
        acct = AccountRiskSnapshot(
            current_equity_usdt=eq,
            peak_equity_usdt=max(self._peak_equity, eq),
            daily_start_equity_usdt=self._initial_capital,
            daily_pnl_usdt=eq - self._initial_capital,
        )
        res = self._shield.evaluate(intent, policy=self._policy, account=acct)
        if res.decision == RiskDecision.REJECTED or res.token is None:
            return None
        final_intent = res.adjusted_intent or intent
        self._shield.verify_token(res.token, final_intent)
        qty = res.token.quantity
        if qty <= ZERO:
            return None

        bar = self.current_bar()
        slip = self._slippage_bps / Decimal("10000")
        fill_px = (
            bar.close * (ONE + slip) if intent.side == OrderSide.BUY else bar.close * (ONE - slip)
        ).quantize(Decimal("0.01"))
        notional = fill_px * qty
        fee = (notional * self._taker_fee_bps / Decimal("10000")).quantize(Decimal("0.0001"))

        signed_delta = qty if intent.side == OrderSide.BUY else -qty
        realized = ZERO
        if (
            self._position_qty == ZERO
            or (self._position_qty > 0 and signed_delta > 0)
            or (self._position_qty < 0 and signed_delta < 0)
        ):
            new_qty = self._position_qty + signed_delta
            if abs(new_qty) > ZERO:
                self._avg_entry = (
                    (abs(self._position_qty) * self._avg_entry + abs(signed_delta) * fill_px)
                    / abs(new_qty)
                ).quantize(Decimal("0.01"))
            self._position_qty = new_qty
        else:
            closed = min(abs(self._position_qty), abs(signed_delta))
            pnl_dir = ONE if self._position_qty > ZERO else -ONE
            realized = ((fill_px - self._avg_entry) * closed * pnl_dir).quantize(Decimal("0.01"))
            self._position_qty += signed_delta
            if self._position_qty == ZERO:
                self._avg_entry = ZERO

        self._cash_usdt = (self._cash_usdt + realized - fee).quantize(Decimal("0.01"))
        fill = ReplayFill(
            order_id=f"rep-{uuid.uuid4().hex[:8]}",
            symbol=intent.symbol,
            side=intent.side,
            price=fill_px,
            quantity=qty,
            fee_usdt=fee,
            realized_pnl_usdt=realized,
            timestamp_ms=bar.open_time_ms,
            source=source,
        )
        self._fills.append(fill)
        return fill

    def submit_manual_order(
        self,
        *,
        side: OrderSide,
        quantity: Decimal,
        stop_loss_price: Decimal | None = None,
    ) -> ReplayFill:
        """手动练盘下单（严格强制过 Lynx Shield 审核）。"""
        if self._cursor == 0:
            self._cursor = 1
        bar = self.current_bar()
        sl = stop_loss_price
        if sl is None:
            sl = (
                (bar.close * Decimal("0.95")).quantize(Decimal("0.01"))
                if side == OrderSide.BUY
                else (bar.close * Decimal("1.05")).quantize(Decimal("0.01"))
            )
        intent = OrderIntent(
            intent_id=uuid.uuid4().hex,
            tenant_id="replay",
            user_id="replay-user",
            bot_id=self.session_id,
            credential_id="replay-cred",
            exchange=ExchangeId.OKX,
            environment=AccountEnvironment.SHADOW,
            market_type=MarketType.SPOT,
            symbol=bar.symbol,
            side=side,
            order_type=OrderType.MARKET,
            quantity=quantity,
            price=bar.close,
            reference_price=bar.close,
            stop_loss_price=sl,
            strategy_code="manual_replay",
        )
        fill = self._execute_intent(intent, source="manual")
        if fill is None:
            raise ValidationError(
                "手动练盘下单未通过 Lynx Shield 风控审核（可能超过模式单笔或杠杆限制）"
            )
        return fill

    async def step(self, *, bars_count: int | None = None) -> dict[str, Any]:
        """推进回放游标（默认按 speed_multiplier 步进），更新策略信号并统计净值曲线。"""
        count = bars_count if bars_count is not None else max(1, min(self.speed_multiplier, 100))
        if self._strategy is not None and self._cursor == 0:
            await self._strategy.on_start()

        processed = 0
        while processed < count and self._cursor < len(self._bars):
            bar = self._bars[self._cursor]
            self._cursor += 1
            processed += 1

            if self._strategy is not None and self._ctx is not None:
                b_ev = BarEvent(
                    exchange=bar.exchange.value,
                    symbol=bar.symbol,
                    timeframe=bar.timeframe,
                    open_time_ms=bar.open_time_ms,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                    is_closed=bar.is_closed,
                )
                self._ctx.sync_account_state(
                    equity_usdt=self.current_equity(),
                    balances={"USDT": self._cash_usdt},
                    positions={self.symbol: self._position_qty}
                    if self._position_qty != ZERO
                    else {},
                    avg_entry_prices={self.symbol: self._avg_entry}
                    if self._avg_entry > ZERO
                    else {},
                )
                self._ctx.ingest_bar(b_ev)
                await self._strategy.on_bar(b_ev)
                for intent in self._ctx.drain_submitted_intents():
                    self._execute_intent(intent, source="strategy")

            eq = self.current_equity()
            self._peak_equity = max(self._peak_equity, eq)
            if self._peak_equity > ZERO:
                dd = ((self._peak_equity - eq) / self._peak_equity) * HUNDRED
                self._max_dd_pct = max(self._max_dd_pct, dd)
            self._equity_curve.append({"ts_ms": str(bar.open_time_ms), "equity": str(eq)})

        return {
            "session_id": self.session_id,
            "cursor": self._cursor,
            "total_bars": len(self._bars),
            "finished": self._cursor >= len(self._bars),
            "current_equity_usdt": str(self.current_equity()),
            "position_qty": str(self._position_qty),
            "orderbook": self.current_orderbook(),
            "trades_count": len(self._fills),
        }

    def get_scorecard(self) -> ReplayScorecard:
        final_eq = self.current_equity()
        ret_pct = (((final_eq - self._initial_capital) / self._initial_capital) * HUNDRED).quantize(
            Decimal("0.01")
        )
        closed_pnls = [f.realized_pnl_usdt for f in self._fills if f.realized_pnl_usdt != ZERO]
        wins = sum(1 for p in closed_pnls if p > ZERO)
        win_rate = (
            ((Decimal(wins) / Decimal(len(closed_pnls))) * HUNDRED).quantize(Decimal("0.01"))
            if closed_pnls
            else ZERO
        )
        return ReplayScorecard(
            session_id=self.session_id,
            symbol=self.symbol,
            speed_multiplier=self.speed_multiplier,
            initial_capital_usdt=self._initial_capital.quantize(Decimal("0.01")),
            final_equity_usdt=final_eq,
            total_return_pct=ret_pct,
            max_drawdown_pct=self._max_dd_pct.quantize(Decimal("0.01")),
            win_rate_pct=win_rate,
            trade_count=len(self._fills),
            bars_replayed=self._cursor,
            mode="strategy" if self._strategy_key else "manual",
            strategy_key=self._strategy_key,
            challenge_id=self.challenge_id,
        )


class ReplayChallengeLeaderboard:
    """Lynx Hub 行情回放挑战赛排行榜聚合器（严格防止低成本刷单榜首，综合考量回撤惩罚）。"""

    def __init__(self, challenge_id: str, title: str = "灵犀历史极端行情回放挑战赛") -> None:
        self.challenge_id = challenge_id
        self.title = title
        self._entries: list[ReplayChallengeEntry] = []

    def submit(
        self,
        *,
        user_id: str,
        display_name: str,
        scorecard: ReplayScorecard,
    ) -> ReplayChallengeEntry:
        # 综合评分 = 收益率 - 0.5 * 最大回撤（防止重仓赌博）
        comp = (scorecard.total_return_pct - scorecard.max_drawdown_pct * Decimal("0.5")).quantize(
            Decimal("0.01")
        )
        entry = ReplayChallengeEntry(
            challenge_id=self.challenge_id,
            user_id=user_id,
            display_name=display_name,
            scorecard=scorecard,
            composite_score=comp,
        )
        self._entries.append(entry)
        self._entries.sort(key=lambda e: e.composite_score, reverse=True)
        return entry

    def get_rankings(self) -> list[dict[str, Any]]:
        return [
            {
                "rank": idx + 1,
                "challenge_id": e.challenge_id,
                "user_id": e.user_id,
                "display_name": e.display_name,
                "composite_score": format(e.composite_score, "f"),
                "scorecard": e.scorecard.to_dict(),
            }
            for idx, e in enumerate(self._entries)
        ]
