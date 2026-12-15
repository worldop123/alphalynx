"""覆盖率补强测试：Optuna 参数边界/多目标约束与执行算法取消/超时撤单分支。"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from alphalynx_engine.backtest.engine import BacktestConfig
from alphalynx_engine.backtest.optimizer import (
    OptunaBacktestOptimizer,
    ParamBound,
    default_param_bounds,
)
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_engine.exchanges.types import OrderInfo, OrderRequest, TickerInfo
from alphalynx_engine.execution import (
    AlgoContext,
    IcebergExecutor,
    LimitChaseExecutor,
    OrderManager,
    TwapExecutor,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_shared.enums import (
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now


def _bars(count: int = 32) -> list[NormalizedKline]:
    base_ms = int((datetime.now(UTC) - timedelta(hours=count)).timestamp() * 1000)
    price = Decimal("50000")
    out: list[NormalizedKline] = []
    for idx in range(count):
        step = Decimal("150") if idx % 3 != 0 else Decimal("-120")
        op = price
        cl = op + step
        out.append(
            NormalizedKline(
                exchange=ExchangeId.OKX,
                environment=AccountEnvironment.SHADOW,
                market_type=MarketType.LINEAR_PERP,
                symbol="BTC/USDT:USDT",
                timeframe="1h",
                open_time_ms=base_ms + idx * 3600_000,
                open=op,
                high=max(op, cl) + Decimal("60"),
                low=min(op, cl) - Decimal("50"),
                close=cl,
                volume=Decimal("100"),
                is_closed=True,
            )
        )
        price = cl
    return out


@pytest.mark.asyncio
async def test_optuna_optimizer_bounds_validation_and_multi_objective_constraints() -> None:
    assert len(default_param_bounds("rsi_reversion")) == 2
    assert len(default_param_bounds("spot_grid")) == 1

    import optuna

    study = optuna.create_study()
    trial = study.ask()
    assert Decimal(
        ParamBound(
            name="step_dec",
            kind="decimal",
            low=Decimal("0.1"),
            high=Decimal("0.5"),
            step=Decimal("0.1"),
        ).suggest(trial)
    ) >= Decimal("0.1")
    assert ParamBound(name="mode", kind="categorical", choices=("a", "b")).suggest(trial) in {
        "a",
        "b",
    }

    with pytest.raises(ValueError):
        ParamBound(name="bad_int", kind="int").suggest(trial)
    with pytest.raises(ValueError):
        ParamBound(name="bad_dec", kind="decimal").suggest(trial)
    with pytest.raises(ValueError):
        ParamBound(name="bad_cat", kind="categorical").suggest(trial)
    with pytest.raises(ValueError):
        ParamBound(name="bad_kind", kind="unknown").suggest(trial)

    opt = OptunaBacktestOptimizer()
    cfg = BacktestConfig(strategy_code="trend_ema", symbol="BTC/USDT:USDT")
    bars = _bars()

    with pytest.raises(ValueError):
        await opt.optimize(base_config=cfg, bars=bars, n_trials=0)
    with pytest.raises(ValueError):
        await opt.optimize_multi_objective(base_config=cfg, bars=bars, n_trials=0)

    # 验证多目标优化在约束违例时写入惩罚并能收敛到 Pareto 推荐
    mo_res = await opt.optimize_multi_objective(
        base_config=cfg,
        bars=bars,
        n_trials=3,
        param_bounds=[
            ParamBound(name="fast_period", kind="int", low=3, high=8),
            ParamBound(name="slow_period", kind="int", low=10, high=16),
        ],
        constraint_fn=lambda params: int(params["fast_period"]) < int(params["slow_period"]) - 99,
    )
    assert mo_res.trials_count == 3
    assert mo_res.recommended.total_return_pct == Decimal("-999")


@pytest.mark.asyncio
async def test_execution_algos_cancel_timeout_and_edge_branches() -> None:
    shield = LynxShield(signing_secret="alphalynx-execution-engine-secret-32b")
    oms = OrderManager(shield=shield)
    ctx = AlgoContext(
        tenant_id="t-1",
        user_id="u-1",
        bot_id="b-1",
        credential_id="c-1",
        exchange=ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        market_type=MarketType.LINEAR_PERP,
        symbol="BTC/USDT:USDT",
        strategy_code="ema_trend",
        policy=RiskPolicy.from_mode(TradingMode.BALANCED),
        account=AccountRiskSnapshot(
            current_equity_usdt=Decimal("100000"),
            peak_equity_usdt=Decimal("100000"),
            daily_start_equity_usdt=Decimal("100000"),
            daily_pnl_usdt=ZERO,
        ),
        leverage=Decimal("3"),
        stop_loss_price=Decimal("48000"),
        tick_size=Decimal("0.1"),
        step_size=Decimal("0.01"),
    )

    async def _no_sleep(_sec: float) -> None:
        return None

    adapter = AsyncMock()
    adapter.exchange = "okx"
    adapter.fetch_ticker.return_value = TickerInfo(
        symbol="BTC/USDT:USDT",
        last=Decimal("50000"),
        bid=Decimal("49995"),
        ask=Decimal("50005"),
        high_24h=None,
        low_24h=None,
        volume_24h=None,
        quote_volume_24h=None,
        timestamp=utc_now(),
    )

    async def _open_order(req: OrderRequest) -> OrderInfo:
        return OrderInfo(
            order_id=f"ex-{req.client_order_id}",
            client_order_id=req.client_order_id,
            symbol=req.symbol,
            side=req.side,
            order_type=req.order_type,
            status="open",
            amount=req.amount,
            filled=ZERO,
            remaining=req.amount,
            price=req.price,
            average_price=None,
            stop_price=None,
            created_at=utc_now(),
            updated_at=utc_now(),
        )

    async def _canceled_order(
        oid: str, symbol: str, *, client_order_id: str | None = None
    ) -> OrderInfo:
        _ = symbol
        return OrderInfo(
            order_id=oid,
            client_order_id=client_order_id,
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type="limit",
            status="canceled",
            amount=Decimal("0.10"),
            filled=ZERO,
            remaining=Decimal("0.10"),
            price=Decimal("50000"),
            average_price=None,
            stop_price=None,
            created_at=utc_now(),
            updated_at=utc_now(),
        )

    adapter.create_order.side_effect = _open_order
    adapter.fetch_order.side_effect = _canceled_order
    adapter.cancel_order.side_effect = _canceled_order

    # 1. Iceberg 参数校验、stop_event 取消与超时撤单
    ice = IcebergExecutor(shield=shield, oms=oms, adapter=adapter, sleep_fn=_no_sleep)
    with pytest.raises(ValueError):
        await ice.execute(
            ctx=ctx,
            side=OrderSide.BUY,
            total_quantity=Decimal("0.20"),
            display_quantity=ZERO,
            limit_price=Decimal("50000"),
        )

    ev = asyncio.Event()
    ev.set()
    rep_stop = await ice.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        total_quantity=Decimal("0.20"),
        display_quantity=Decimal("0.10"),
        limit_price=Decimal("50000"),
        stop_event=ev,
    )
    assert rep_stop.stopped_reason == "iceberg_cancelled"

    rep_to = await ice.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        total_quantity=Decimal("0.20"),
        display_quantity=Decimal("0.10"),
        limit_price=Decimal("50000"),
        timeout_seconds=0.0,
    )
    assert rep_to.stopped_reason == "iceberg_timeout"

    # 测试轮询未成交期间 stop_event 触发 cancel_order 分支
    ev_mid = asyncio.Event()

    async def _fetch_then_stop(
        oid: str, symbol: str, *, client_order_id: str | None = None
    ) -> OrderInfo:
        ev_mid.set()
        return OrderInfo(
            order_id=oid,
            client_order_id=client_order_id,
            symbol=symbol,
            side=OrderSide.BUY,
            order_type="limit",
            status="open",
            amount=Decimal("0.10"),
            filled=ZERO,
            remaining=Decimal("0.10"),
            price=Decimal("50000"),
            average_price=None,
            stop_price=None,
            created_at=utc_now(),
            updated_at=utc_now(),
        )

    adapter.fetch_order.side_effect = _fetch_then_stop
    rep_mid = await ice.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        total_quantity=Decimal("0.20"),
        display_quantity=Decimal("0.10"),
        limit_price=Decimal("50000"),
        timeout_seconds=10.0,
        stop_event=ev_mid,
    )
    assert rep_mid.stopped_reason == "iceberg_timeout_or_cancelled"

    # 2. TWAP 与 LimitChase 取消及边界分支
    twap = TwapExecutor(shield=shield, oms=oms, adapter=adapter, sleep_fn=_no_sleep)
    with pytest.raises(ValueError):
        await twap.execute(
            ctx=ctx,
            side=OrderSide.BUY,
            total_quantity=Decimal("0.20"),
            duration_seconds=1.0,
            slices=0,
        )
    rep_twap_stop = await twap.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        total_quantity=Decimal("0.20"),
        duration_seconds=1.0,
        slices=2,
        stop_event=ev,
    )
    assert rep_twap_stop.stopped_reason == "twap_cancelled"

    chase = LimitChaseExecutor(shield=shield, oms=oms, adapter=adapter, sleep_fn=_no_sleep)
    rep_chase_to = await chase.execute(
        ctx=ctx,
        side=OrderSide.BUY,
        quantity=Decimal("0.10"),
        timeout_seconds=0.0,
        fallback_to_ioc=False,
    )
    assert rep_chase_to.stopped_reason is not None
