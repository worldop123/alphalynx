"""统一订单执行网关：无缝衔接实盘、交易所官方模拟盘与本地影子盘。

无论模式为 live、exchange demo/testnet 还是 local shadow，均强制经过 Lynx Shield
一票否决风控审核后执行，并产出完全一致的 OrderUpdateEvent 与 FillEvent。
"""

import contextlib
import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal

from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderStatus,
    OrderType,
)
from alphalynx_shared.types import ONE, ZERO, to_utc_ms, utc_now

from alphalynx_engine.core.events import FillEvent, OrderBookEvent, OrderUpdateEvent
from alphalynx_engine.ssot import (
    BOT_CID_PREFIX,
    TERMINAL_CID_PREFIX,
    build_bot_client_order_id,
    classify_order_source,
    fetch_all_open_orders_compat,
)
from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.types import MarginMode, OrderBookSnapshot, OrderRequest, OrderTriggerType
from alphalynx_engine.execution.shadow import ShadowMatchingEngine
from alphalynx_engine.execution.smart_pricing import compute_smart_order_pricing
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RestingOrderRef,
    RiskEvaluationContext,
    RiskEvaluationResult,
    RiskPolicy,
)
from alphalynx_engine.risk.shield import LynxShield


@dataclass(frozen=True, slots=True)
class GatewayDispatchOutcome:
    """网关单次下单执行后的风控结论及标准回报事件。"""

    approved: bool
    risk_result: RiskEvaluationResult
    order_event: OrderUpdateEvent | None = None
    fill_event: FillEvent | None = None
    is_simulated: bool = False


@dataclass(slots=True)
class ShadowPaperBroker:
    """基于实盘实时行情的本地影子撮合代理（模拟手续费、滑点、限价撮合与资金费率结算）。"""

    initial_capital_usdt: Decimal
    maker_fee_rate: Decimal = Decimal("0.0002")
    taker_fee_rate: Decimal = Decimal("0.0005")
    slippage_rate: Decimal = Decimal("0.0003")
    funding_paid_usdt: Decimal = field(default=ZERO, init=False)
    engine: ShadowMatchingEngine = field(init=False)
    last_bids: dict[str, Decimal] = field(default_factory=dict, init=False)
    last_asks: dict[str, Decimal] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.engine = ShadowMatchingEngine(
            initial_capital_usdt=self.initial_capital_usdt,
            maker_fee_rate=self.maker_fee_rate,
            taker_fee_rate=self.taker_fee_rate,
            slippage_rate=self.slippage_rate,
        )

    def get_resting_refs(self) -> tuple[RestingOrderRef, ...]:
        return self.engine.get_resting_refs()

    def submit_intent(
        self, intent: OrderIntent, *, ts_ms: int
    ) -> tuple[OrderUpdateEvent, FillEvent | None]:
        """按实时盘口提交影子撮合，发出与真实交易所一致的 OrderUpdateEvent 与 FillEvent。"""
        bid = self.last_bids.get(intent.symbol, intent.reference_price)
        ask = self.last_asks.get(intent.symbol, intent.reference_price)
        status, fill, order_id = self.engine.submit_order(
            intent, best_bid=bid, best_ask=ask, ts_ms=ts_ms
        )
        ord_ev = OrderUpdateEvent(
            order_id=order_id,
            client_order_id=intent.intent_id,
            symbol=intent.symbol,
            side=intent.side,
            order_type=intent.order_type.value,
            status=status.value,
            amount=intent.quantity,
            filled=fill.quantity if fill is not None else ZERO,
            price=intent.price,
            average_price=fill.price if fill is not None else None,
            ts_ms=ts_ms,
        )
        fill_ev: FillEvent | None = None
        if fill is not None:
            fill_ev = FillEvent(
                trade_id=fill.fill_id,
                order_id=order_id,
                client_order_id=intent.intent_id,
                symbol=intent.symbol,
                side=intent.side,
                price=fill.price,
                amount=fill.quantity,
                fee=fill.fee_usdt,
                fee_currency="USDT",
                realized_pnl=fill.realized_pnl_usdt,
                ts_ms=ts_ms,
            )
        return ord_ev, fill_ev

    def on_market_price(
        self,
        *,
        symbol: str,
        high: Decimal,
        low: Decimal,
        bid: Decimal | None = None,
        ask: Decimal | None = None,
        ts_ms: int,
    ) -> list[tuple[OrderUpdateEvent, FillEvent]]:
        """行情推进时触发影子盘限价单撮合并生成标准回报事件。"""
        if bid is not None:
            self.last_bids[symbol] = bid
        if ask is not None:
            self.last_asks[symbol] = ask

        from alphalynx_engine.exchange_adapters.models import NormalizedKline

        kline = NormalizedKline(
            exchange=(
                self.engine.resting_orders[0].intent.exchange
                if self.engine.resting_orders
                else ExchangeId.BINANCE
            ),
            environment=AccountEnvironment.SHADOW,
            market_type=(
                self.engine.resting_orders[0].intent.market_type
                if self.engine.resting_orders
                else MarketType.LINEAR_PERP
            ),
            symbol=symbol,
            timeframe="1m",
            open_time_ms=ts_ms,
            open=low,
            high=high,
            low=low,
            close=(high + low) / Decimal("2"),
            volume=ONE,
            is_closed=True,
        )
        matched = self.engine.on_kline_bar(kline)
        out: list[tuple[OrderUpdateEvent, FillEvent]] = []
        for fill in matched:
            ord_ev = OrderUpdateEvent(
                order_id=fill.order_id,
                client_order_id=fill.intent_id,
                symbol=fill.symbol,
                side=fill.side,
                order_type="limit",
                status=OrderStatus.FILLED.value,
                amount=fill.quantity,
                filled=fill.quantity,
                price=fill.price,
                average_price=fill.price,
                ts_ms=ts_ms,
            )
            fill_ev = FillEvent(
                trade_id=fill.fill_id,
                order_id=fill.order_id,
                client_order_id=fill.intent_id,
                symbol=fill.symbol,
                side=fill.side,
                price=fill.price,
                amount=fill.quantity,
                fee=fill.fee_usdt,
                fee_currency="USDT",
                realized_pnl=fill.realized_pnl_usdt,
                ts_ms=ts_ms,
            )
            out.append((ord_ev, fill_ev))
        return out

    def apply_funding_rate(
        self,
        *,
        symbol: str,
        funding_rate: Decimal,
        mark_price: Decimal,
    ) -> Decimal:
        """按实时资金费率结算影子盘持仓资金费（正数支付，负数收取）。"""
        pos = self.engine.positions.get(symbol)
        if pos is None or pos.quantity == ZERO:
            return ZERO
        # 多头在 funding_rate > 0 时支付资金费；空头则收取
        notional_signed = pos.quantity * mark_price
        fee = notional_signed * funding_rate
        self.engine.cash_usdt -= fee
        self.funding_paid_usdt += fee
        return fee


class BotExecutionGateway:
    """统一路由实盘/交易所模拟盘/本地影子盘，强制 Lynx Shield 风控审查。"""

    def __init__(
        self,
        *,
        shield: LynxShield,
        policy: RiskPolicy,
        environment: AccountEnvironment,
        adapter: ExchangeAdapter | None = None,
        shadow_broker: ShadowPaperBroker | None = None,
        bot_id: str | None = None,
    ) -> None:
        self._shield = shield
        self._policy = policy
        self._env = environment
        self._adapter = adapter
        self._shadow = shadow_broker
        self._bot_id = bot_id
        self._synced_leverage: dict[str, int] = {}

    @staticmethod
    def _to_trigger_type(order_type: OrderType) -> OrderTriggerType:
        mapping = {
            OrderType.LIMIT: OrderTriggerType.LIMIT,
            OrderType.POST_ONLY: OrderTriggerType.LIMIT,
            OrderType.MARKET: OrderTriggerType.MARKET,
            OrderType.STOP_MARKET: OrderTriggerType.STOP_LOSS,
            OrderType.TAKE_PROFIT_MARKET: OrderTriggerType.TAKE_PROFIT,
            OrderType.CONDITIONAL: OrderTriggerType.CONDITIONAL,
        }
        return mapping.get(order_type, OrderTriggerType.LIMIT)

    async def execute_intent(
        self,
        intent: OrderIntent,
        *,
        account: AccountRiskSnapshot,
        resting_orders: tuple[RestingOrderRef, ...] = (),
        risk_context: RiskEvaluationContext | None = None,
        orderbook: OrderBookSnapshot | OrderBookEvent | None = None,
    ) -> GatewayDispatchOutcome:
        """强制经过智能盘口校准、Lynx Shield 评估与令牌验证后执行下单（支持缩量与 STP 透传）。"""
        ob_now = orderbook
        tick_sz: Decimal | None = None
        if self._adapter is not None and intent.order_type in {
            OrderType.MARKET,
            OrderType.LIMIT,
            OrderType.POST_ONLY,
        }:
            if hasattr(self._adapter, "load_markets"):
                with contextlib.suppress(Exception):
                    mkts_pre = await self._adapter.load_markets()
                    if isinstance(mkts_pre, dict) and intent.symbol in mkts_pre:
                        mkt_obj = mkts_pre[intent.symbol]
                        tick_sz = getattr(mkt_obj, "tick_size", None) or getattr(
                            mkt_obj, "price_tick", None
                        )
            ob_fetcher = getattr(self._adapter, "fetch_order_book", None) or getattr(
                self._adapter, "fetch_orderbook", None
            )
            if ob_now is None and callable(ob_fetcher) and not (intent.metadata or {}).get("disable_smart_pricing"):
                with contextlib.suppress(Exception):
                    ob_now = await ob_fetcher(intent.symbol, limit=5)

        if ob_now is not None:
            chase_n = int((intent.metadata or {}).get("chase_attempt") or 0)
            smart_dec = compute_smart_order_pricing(
                intent,
                orderbook=ob_now,
                tick_size=tick_sz,
                chase_attempt=chase_n,
            )
            if smart_dec.adjusted:
                next_meta = dict(intent.metadata or {})
                next_meta["smart_pricing_reason"] = smart_dec.reason_zh
                adj_sl = intent.stop_loss_price
                if (
                    not intent.reduce_only
                    and adj_sl is not None
                    and adj_sl > ZERO
                    and smart_dec.price is not None
                    and smart_dec.price > ZERO
                    and intent.reference_price > ZERO
                ):
                    sl_dist_ratio = abs(intent.reference_price - adj_sl) / intent.reference_price
                    sl_dist_ratio = max(Decimal("0.003"), min(Decimal("0.30"), sl_dist_ratio))
                    adj_sl = (
                        smart_dec.price * (ONE - sl_dist_ratio)
                        if intent.side == OrderSide.BUY
                        else smart_dec.price * (ONE + sl_dist_ratio)
                    )
                intent = replace(
                    intent,
                    order_type=smart_dec.order_type,
                    price=smart_dec.price,
                    reference_price=(smart_dec.price or intent.reference_price),
                    stop_loss_price=adj_sl,
                    metadata=next_meta,
                )

        risk_res = await self._shield.evaluate_and_audit(
            intent,
            policy=self._policy,
            account=account,
            resting_orders=resting_orders,
            context=risk_context,
        )
        if not risk_res.approved or risk_res.token is None:
            return GatewayDispatchOutcome(
                approved=False,
                risk_result=risk_res,
                is_simulated=(self._env != AccountEnvironment.LIVE),
            )

        effective_intent = risk_res.adjusted_intent or intent
        self._shield.verify_token(risk_res.token, effective_intent)
        now_ms = to_utc_ms(utc_now())

        if self._env == AccountEnvironment.SHADOW:
            if self._shadow is None:
                raise RuntimeError("本地影子盘执行模式必须提供 ShadowPaperBroker")
            ord_ev, fill_ev = self._shadow.submit_intent(effective_intent, ts_ms=now_ms)
            return GatewayDispatchOutcome(
                approved=True,
                risk_result=risk_res,
                order_event=ord_ev,
                fill_event=fill_ev,
                is_simulated=True,
            )

        if self._adapter is None:
            raise RuntimeError("实盘与交易所模拟盘模式必须提供 ExchangeAdapter")

        raw_cid = effective_intent.intent_id or ""
        if raw_cid.startswith((BOT_CID_PREFIX, TERMINAL_CID_PREFIX)):
            canon_cid = raw_cid
        else:
            canon_cid = build_bot_client_order_id(effective_intent.bot_id, suffix=raw_cid)

        order_amt = effective_intent.quantity
        contract_size = ONE
        if (
            effective_intent.market_type != MarketType.SPOT
            and hasattr(self._adapter, "_client")
            and hasattr(self._adapter, "load_markets")
        ):
            try:
                mkts = await self._adapter.load_markets()
                if isinstance(mkts, dict):
                    mkt = mkts.get(effective_intent.symbol)
                    if mkt is not None and mkt.contract_size > ZERO and mkt.contract_size != ONE:
                        contract_size = mkt.contract_size
                        order_amt = order_amt / contract_size
            except Exception:
                pass

        if (
            not effective_intent.reduce_only
            and effective_intent.market_type != MarketType.SPOT
            and effective_intent.leverage > ONE
            and hasattr(self._adapter, "set_leverage")
        ):
            target_lev = max(1, int(effective_intent.leverage))
            if self._synced_leverage.get(effective_intent.symbol) != target_lev:
                with contextlib.suppress(Exception):
                    await self._adapter.set_leverage(
                        effective_intent.symbol,
                        target_lev,
                        margin_mode=MarginMode.CROSS,
                    )
                    self._synced_leverage[effective_intent.symbol] = target_lev

        req = OrderRequest(
            symbol=effective_intent.symbol,
            side=effective_intent.side,
            order_type=self._to_trigger_type(effective_intent.order_type),
            amount=order_amt,
            price=effective_intent.price,
            stop_price=effective_intent.stop_loss_price,
            post_only=(effective_intent.order_type == OrderType.POST_ONLY),
            reduce_only=(effective_intent.reduce_only and effective_intent.market_type != MarketType.SPOT),
            position_side=effective_intent.position_side,
            client_order_id=canon_cid,
            params=dict(risk_res.stp_params),
        )
        created = await self._adapter.create_order(req)
        # 交易所合约回报张数必须按 contract_size 还原为真实基础币数量，
        # 避免 BTC(0.01)/ETH(0.1)/BNB(0.01)/XRP(100) 导致 PnL 与平仓数量出现百倍偏差
        base_amount = created.amount * contract_size
        base_filled = created.filled * contract_size
        ord_ev = OrderUpdateEvent(
            order_id=created.order_id,
            client_order_id=created.client_order_id or canon_cid,
            symbol=created.symbol,
            side=created.side,
            order_type=created.order_type,
            status=created.status,
            amount=base_amount,
            filled=base_filled,
            price=created.price,
            average_price=created.average_price,
            ts_ms=to_utc_ms(created.updated_at),
        )
        # 实盘与官方模拟盘禁止本地自生成虚假 Fill；仅当交易所原始回包明确携带真实 tradeId 时才立即入账，
        # 否则等待私有 WebSocket trade_fill / REST fetch_my_trades 对账同步真实成交。
        live_fill_ev: FillEvent | None = None
        raw_map = dict(created.raw or {})
        raw_fills = raw_map.get("fills")
        real_trade_id: str | None = None
        if raw_map.get("tradeId") or raw_map.get("t"):
            real_trade_id = str(raw_map.get("tradeId") or raw_map.get("t"))
        elif isinstance(raw_fills, list) and len(raw_fills) == 1 and isinstance(raw_fills[0], dict):
            tid = raw_fills[0].get("tradeId") or raw_fills[0].get("id")
            if tid:
                real_trade_id = str(tid)

        if base_filled > ZERO and created.average_price is not None:
            # 若交易所同步回包未附带 tradeId，则以确定性的 ordfill:{order_id} 临时占位于对账层去重，绝不生成随机假 ID
            fill_tid = real_trade_id or f"ordfill:{created.order_id}"
            live_fill_ev = FillEvent(
                trade_id=fill_tid,
                order_id=created.order_id,
                client_order_id=created.client_order_id or canon_cid,
                symbol=created.symbol,
                side=created.side,
                price=created.average_price,
                amount=base_filled,
                fee=created.fee,
                fee_currency=created.fee_currency,
                realized_pnl=ZERO,
                ts_ms=to_utc_ms(created.updated_at),
            )
        return GatewayDispatchOutcome(
            approved=True,
            risk_result=risk_res,
            order_event=ord_ev,
            fill_event=live_fill_ev,
            is_simulated=(self._env != AccountEnvironment.LIVE),
        )

    async def cancel_all(self, symbol: str | None = None) -> None:
        if self._env == AccountEnvironment.SHADOW and self._shadow is not None:
            self._shadow.engine.resting_orders = [
                o
                for o in self._shadow.engine.resting_orders
                if symbol is not None and o.intent.symbol != symbol
            ]
            return
        if self._adapter is None:
            return
        # 严格隔离用户手工委托：绑定 bot_id 时仅撤销本机器人带有 ALX_<bot> 前缀的挂单，绝不误删用户手工单
        if self._bot_id:
            bot_prefix = "".join(ch for ch in str(self._bot_id) if ch.isalnum())[:10]
            prefix_map = {bot_prefix: str(self._bot_id)}
            open_orders = await fetch_all_open_orders_compat(self._adapter, symbol)
            for ord_info in open_orders:
                attr = classify_order_source(ord_info.client_order_id, bot_id_by_prefix=prefix_map)
                if attr.source_kind == "bot" and attr.bot_id == str(self._bot_id):
                    with contextlib.suppress(Exception):
                        await self._adapter.cancel_order(
                            ord_info.order_id,
                            ord_info.symbol,
                            client_order_id=ord_info.client_order_id,
                        )
            return
        await self._adapter.cancel_all(symbol)
