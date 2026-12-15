"""services/engine/tests/test_exchanges_layer.py — 交易所适配层全量单元测试。

覆盖：
1. live / demo / testnet 官方端点与请求头映射
2. Decimal 精度取整与最小下单额校验（禁止 float）
3. 双维度令牌桶限流器（交易所级 + API Key 级）
4. 统一错误映射（OKX / Binance 原生码 + CCXT 异常）
5. CcxtAdapter、OkxAdapter（统一账户/期权/撤单）、BinanceAdapter（PAPI/EAPI/SAPI）
6. 插件注册工厂与 Engine 专属凭证解密隔离
"""

import base64
import json
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import ccxt.async_support as ccxt_async
import httpx
import pytest
from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.binance import BinanceAdapter
from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.endpoints import resolve_endpoints
from alphalynx_engine.exchanges.exceptions import (
    ExchangeAuthError,
    ExchangeMaintenanceError,
    ExchangeNetworkError,
    ExchangeRateLimitError,
    InsufficientBalanceError,
    InvalidPrecisionError,
    MinNotionalError,
    OrderNotFoundError,
    PositionNotFoundError,
    map_exchange_exception,
)
from alphalynx_engine.exchanges.factory import (
    ExchangeAdapterFactory,
    register_exchange_adapter,
)
from alphalynx_engine.exchanges.okx import OkxAdapter
from alphalynx_engine.exchanges.precision import round_to_step, validate_and_format_order
from alphalynx_engine.exchanges.rate_limiter import DualRateLimiter, RateLimitSpec
from alphalynx_engine.exchanges.types import (
    MarginMode,
    MarketInfo,
    OrderRequest,
    OrderTriggerType,
    PositionMode,
)
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import EnvMasterKeyProvider
from alphalynx_shared.db.models import ExchangeAccount
from alphalynx_shared.enums import AccountEnvironment, MarketType, OrderSide
from alphalynx_shared.exceptions import AuthorizationError, ValidationError
from alphalynx_shared.types import FloatForbiddenError


def _sample_market(
    *,
    symbol: str = "BTC/USDT:USDT",
    exchange_symbol: str = "BTC-USDT-SWAP",
    tick_size: str = "0.1",
    step_size: str = "0.01",
    min_amount: str = "0.01",
    min_notional: str = "10",
    contract_size: str = "1",
) -> MarketInfo:
    return MarketInfo(
        symbol=symbol,
        exchange_symbol=exchange_symbol,
        base="BTC",
        quote="USDT",
        settle="USDT",
        market_type=MarketType.LINEAR_PERP,
        price_precision=Decimal(tick_size),
        amount_precision=Decimal(step_size),
        tick_size=Decimal(tick_size),
        step_size=Decimal(step_size),
        min_amount=Decimal(min_amount),
        max_amount=Decimal("1000"),
        min_notional=Decimal(min_notional),
        contract_size=Decimal(contract_size),
    )


def test_endpoints_mapping_and_unsupported_env() -> None:
    okx_demo = resolve_endpoints("okx", AccountEnvironment.DEMO)
    assert okx_demo.rest_url == "https://www.okx.com"
    assert okx_demo.private_ws_url == "wss://wspap.okx.com/ws/v5/private"
    assert okx_demo.headers == {"x-simulated-trading": "1"}

    bn_usdm_test = resolve_endpoints("binance", "testnet", business_line="usdm")
    assert bn_usdm_test.rest_url == "https://testnet.binancefuture.com"
    assert bn_usdm_test.public_ws_url == "wss://fstream.binancefuture.com"

    bn_papi_live = resolve_endpoints("binance", "live", business_line="papi")
    assert bn_papi_live.rest_url == "https://papi.binance.com"

    bn_eapi_live = resolve_endpoints("binance", "live", business_line="eapi")
    assert bn_eapi_live.rest_url == "https://eapi.binance.com"

    bitget_demo = resolve_endpoints("bitget", "demo")
    assert bitget_demo.headers == {"paptrading": "1"}
    assert bitget_demo.private_ws_url == "wss://wspap.bitget.com/v2/ws/private"

    bybit_demo = resolve_endpoints("bybit", "demo")
    assert bybit_demo.rest_url == "https://api-demo.bybit.com"

    deribit_test = resolve_endpoints("deribit", "testnet")
    assert deribit_test.rest_url == "https://test.deribit.com/api/v2"

    with pytest.raises(ValidationError):
        resolve_endpoints("okx", AccountEnvironment.TESTNET)


def test_decimal_precision_and_min_notional() -> None:
    assert round_to_step(Decimal("100.73"), Decimal("0.25")) == Decimal("100.50")
    with pytest.raises(FloatForbiddenError):
        round_to_step(1.23, Decimal("0.01"))  # type: ignore[arg-type]

    market = _sample_market(
        tick_size="0.5", step_size="0.01", min_amount="0.02", min_notional="100"
    )

    buy_req = OrderRequest(
        symbol=market.symbol,
        side=OrderSide.BUY,
        order_type=OrderTriggerType.LIMIT,
        amount=Decimal("0.039"),
        price=Decimal("50000.7"),
    )
    amt, px, _ = validate_and_format_order(buy_req, market)
    assert amt == Decimal("0.03")
    assert px == Decimal("50000.5")

    sell_req = OrderRequest(
        symbol=market.symbol,
        side=OrderSide.SELL,
        order_type=OrderTriggerType.LIMIT,
        amount=Decimal("0.039"),
        price=Decimal("50000.1"),
    )
    _, sell_px, _ = validate_and_format_order(sell_req, market)
    assert sell_px == Decimal("50000.5")

    small_amt_req = OrderRequest(
        symbol=market.symbol,
        side=OrderSide.BUY,
        order_type=OrderTriggerType.LIMIT,
        amount=Decimal("0.01"),
        price=Decimal("50000"),
    )
    with pytest.raises(MinNotionalError):
        validate_and_format_order(small_amt_req, market)

    small_notional_req = OrderRequest(
        symbol=market.symbol,
        side=OrderSide.BUY,
        order_type=OrderTriggerType.LIMIT,
        amount=Decimal("0.02"),
        price=Decimal("1000"),
    )
    with pytest.raises(MinNotionalError):
        validate_and_format_order(small_notional_req, market)

    zero_amt_req = OrderRequest(
        symbol=market.symbol,
        side=OrderSide.BUY,
        order_type=OrderTriggerType.LIMIT,
        amount=Decimal("0.001"),
        price=Decimal("50000"),
    )
    with pytest.raises(InvalidPrecisionError):
        validate_and_format_order(zero_amt_req, market)


def test_unified_error_mapping() -> None:
    assert isinstance(
        map_exchange_exception(RuntimeError("rate"), exchange="okx", raw_code="50011"),
        ExchangeRateLimitError,
    )
    assert isinstance(
        map_exchange_exception(RuntimeError("bal"), exchange="okx", raw_code="51008"),
        InsufficientBalanceError,
    )
    assert isinstance(
        map_exchange_exception(RuntimeError("notional"), exchange="binance", raw_code="-4164"),
        MinNotionalError,
    )
    assert isinstance(
        map_exchange_exception(RuntimeError("prec"), exchange="binance", raw_code="-1111"),
        InvalidPrecisionError,
    )
    assert isinstance(
        map_exchange_exception(RuntimeError("ord"), exchange="binance", raw_code="-2011"),
        OrderNotFoundError,
    )
    assert isinstance(
        map_exchange_exception(RuntimeError("no position"), exchange="binance"),
        PositionNotFoundError,
    )
    assert isinstance(
        map_exchange_exception(ccxt_async.OnMaintenance("maint"), exchange="okx"),
        ExchangeMaintenanceError,
    )
    assert isinstance(
        map_exchange_exception(TimeoutError("timeout"), exchange="okx"),
        ExchangeNetworkError,
    )
    assert isinstance(
        map_exchange_exception(ccxt_async.AuthenticationError("bad"), exchange="binance"),
        ExchangeAuthError,
    )


async def test_dual_rate_limiter_enforces_exchange_and_key_dimensions() -> None:
    clock_now = [0.0]
    waits: list[float] = []

    def _clock() -> float:
        return clock_now[0]

    async def _sleep(secs: float) -> None:
        waits.append(secs)
        clock_now[0] += secs

    limiter = DualRateLimiter(
        exchange_specs={"okx": RateLimitSpec(capacity=4.0, refill_per_second=2.0)},
        key_specs={"okx": RateLimitSpec(capacity=2.0, refill_per_second=1.0)},
        clock=_clock,
        sleep_fn=_sleep,
    )

    # Key-1 连续消耗 2 个令牌不等待
    assert await limiter.acquire(exchange="okx", env="demo", key_fingerprint="fp1") == 0.0
    assert await limiter.acquire(exchange="okx", env="demo", key_fingerprint="fp1") == 0.0
    # Key-1 第 3 次请求因 Key 桶耗尽需等待 1s
    w_key = await limiter.acquire(exchange="okx", env="demo", key_fingerprint="fp1")
    assert pytest.approx(w_key, rel=1e-6) == 1.0
    # Key-2 首次调用立刻通过（不共享 Key-1 令牌桶）
    assert await limiter.acquire(exchange="okx", env="demo", key_fingerprint="fp2") == 0.0
    assert waits == [1.0]


async def test_ccxt_adapter_full_trading_and_market_methods() -> None:
    mock_ccxt = AsyncMock()
    mock_ccxt.precisionMode = 4
    mock_ccxt.load_markets.return_value = {
        "BTC/USDT": {
            "symbol": "BTC/USDT",
            "id": "BTCUSDT",
            "base": "BTC",
            "quote": "USDT",
            "spot": True,
            "active": True,
            "precision": {"price": 0.1, "amount": 0.001},
            "limits": {"amount": {"min": 0.001}, "cost": {"min": 10}},
        }
    }
    mock_ccxt.fetch_balance.return_value = {
        "free": {"USDT": "1000.5"},
        "used": {"USDT": "200.0"},
        "total": {"USDT": "1200.5"},
    }
    mock_ccxt.fetch_positions.return_value = [
        {
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "contracts": "0.5",
            "notional": "35000",
            "entryPrice": "68000",
            "markPrice": "70000",
            "liquidationPrice": "55000",
            "leverage": "5",
            "marginMode": "isolated",
            "unrealizedPnl": "1000",
            "timestamp": 1734134400000,
        }
    ]
    mock_ccxt.create_order.return_value = {
        "id": "ord-1",
        "clientOrderId": "cli-1",
        "symbol": "BTC/USDT",
        "side": "buy",
        "type": "limit",
        "status": "open",
        "amount": "0.100",
        "filled": "0",
        "price": "65000.1",
        "postOnly": True,
        "reduceOnly": False,
        "timestamp": 1734134400000,
    }
    mock_ccxt.fetch_ohlcv.return_value = [
        [1734134400000, "65000", "65500", "64900", "65200", "12.5"]
    ]
    mock_ccxt.fetch_order_book.return_value = {
        "bids": [["65199.5", "1.2"]],
        "asks": [["65200.5", "0.8"]],
        "timestamp": 1734134400000,
        "nonce": 99,
    }
    mock_ccxt.fetch_ticker.return_value = {
        "symbol": "BTC/USDT",
        "last": "65200",
        "bid": "65199.5",
        "ask": "65200.5",
        "timestamp": 1734134400000,
    }
    mock_ccxt.fetch_funding_rate.return_value = {
        "symbol": "BTC/USDT:USDT",
        "fundingRate": "0.0001",
        "markPrice": "65210",
        "indexPrice": "65205",
        "timestamp": 1734134400000,
    }
    mock_ccxt.fetch_funding_rate_history.return_value = [
        {"symbol": "BTC/USDT:USDT", "fundingRate": "0.00012", "timestamp": 1734105600000}
    ]
    mock_ccxt.fetch_my_trades.return_value = [
        {
            "id": "tr-1",
            "order": "ord-1",
            "symbol": "BTC/USDT",
            "side": "buy",
            "price": "65000.1",
            "amount": "0.1",
            "cost": "6500.01",
            "fee": {"cost": "1.3", "currency": "USDT"},
            "takerOrMaker": "maker",
            "timestamp": 1734134400000,
        }
    ]

    adapter = CcxtAdapter(exchange="bybit", env=AccountEnvironment.DEMO, client=mock_ccxt)
    bal = await adapter.fetch_balance()
    assert bal["USDT"].total == Decimal("1200.5")
    positions = await adapter.fetch_positions()
    assert len(positions) == 1
    assert positions[0].margin_mode == MarginMode.ISOLATED

    order = await adapter.create_order(
        OrderRequest(
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            order_type=OrderTriggerType.LIMIT,
            amount=Decimal("0.1009"),
            price=Decimal("65000.19"),
            post_only=True,
            client_order_id="cli-1",
        )
    )
    assert order.order_id == "ord-1"
    call_args = mock_ccxt.create_order.call_args.args
    assert call_args[3] == "0.100"
    assert call_args[4] == "65000.1"
    assert call_args[5]["postOnly"] is True

    candles = await adapter.fetch_ohlcv("BTC/USDT")
    assert candles[0].close == Decimal("65200")
    book = await adapter.fetch_order_book("BTC/USDT")
    assert book.bids[0].price == Decimal("65199.5")
    fr = await adapter.fetch_funding_rate("BTC/USDT:USDT")
    assert fr.funding_rate == Decimal("0.0001")
    hist = await adapter.fetch_funding_history("BTC/USDT:USDT")
    assert hist[0].funding_rate == Decimal("0.00012")
    mp = await adapter.fetch_mark_price("BTC/USDT:USDT")
    assert mp.mark_price == Decimal("65210")
    trades = await adapter.fetch_my_trades("BTC/USDT")
    assert trades[0].fee == Decimal("1.3")
    await adapter.close()


async def test_okx_adapter_native_rest_unified_options_and_demo_header() -> None:
    captured_headers: list[dict[str, str]] = []
    recorded_paths: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        recorded_paths.append(request.url.path)

        if request.url.path == "/api/v5/account/config":
            return httpx.Response(
                200,
                json={
                    "code": "0",
                    "data": [
                        {
                            "uid": "10001",
                            "acctLv": "4",
                            "posMode": "long_short_mode",
                            "ctIsoMode": "isolated",
                            "perm": "read_only,trade",
                            "ip": "203.0.113.10",
                        }
                    ],
                },
            )
        if request.url.path == "/api/v5/account/set-position-mode":
            body = json.loads(request.content.decode())
            return httpx.Response(200, json={"code": "0", "data": [body]})
        if request.url.path == "/api/v5/account/set-leverage":
            body = json.loads(request.content.decode())
            return httpx.Response(200, json={"code": "0", "data": [body]})
        if request.url.path == "/api/v5/trade/amend-order":
            return httpx.Response(
                200, json={"code": "0", "data": [{"ordId": "okx-ord-1", "clOrdId": "cli-okx"}]}
            )
        if request.url.path == "/api/v5/trade/cancel-batch-orders":
            return httpx.Response(
                200, json={"code": "0", "data": [{"ordId": "okx-ord-1", "sCode": "0"}]}
            )
        if request.url.path == "/api/v5/public/instruments":
            return httpx.Response(
                200,
                json={
                    "code": "0",
                    "data": [
                        {
                            "instId": "BTC-USD-261225-80000-C",
                            "stk": "80000",
                            "expTime": "1798272000000",
                            "optType": "C",
                        }
                    ],
                },
            )
        if request.url.path == "/api/v5/public/opt-summary":
            return httpx.Response(
                200,
                json={
                    "code": "0",
                    "data": [
                        {
                            "instId": "BTC-USD-261225-80000-C",
                            "delta": "0.5234",
                            "gamma": "0.000021",
                            "theta": "-15.4",
                            "vega": "42.1",
                            "markVol": "0.62",
                            "markPx": "0.085",
                            "oi": "1200",
                            "ts": "1734134400000",
                        }
                    ],
                },
            )
        return httpx.Response(404, json={"code": "404", "msg": "not found"})

    mock_ccxt = AsyncMock()
    mock_ccxt.precisionMode = 4
    mock_ccxt.load_markets.return_value = {
        "BTC/USDT:USDT": {
            "symbol": "BTC/USDT:USDT",
            "id": "BTC-USDT-SWAP",
            "base": "BTC",
            "quote": "USDT",
            "settle": "USDT",
            "swap": True,
            "precision": {"price": 0.1, "amount": 0.01},
            "limits": {"amount": {"min": 0.01}, "cost": {"min": 5}},
        }
    }
    mock_ccxt.fetch_open_orders.return_value = [
        {
            "id": "okx-ord-1",
            "clientOrderId": "cli-okx",
            "symbol": "BTC/USDT:USDT",
            "side": "buy",
            "type": "limit",
            "status": "open",
            "amount": "0.1",
            "filled": "0",
            "price": "60000",
            "timestamp": 1734134400000,
        }
    ]

    transport = httpx.MockTransport(_handler)
    http_client = httpx.AsyncClient(base_url="https://www.okx.com", transport=transport)
    adapter = OkxAdapter(
        env=AccountEnvironment.DEMO,
        api_key="okx_demo_key_1234",
        api_secret="okx_demo_secret_1234",
        passphrase="okx_passphrase",  # noqa: S106
        client=mock_ccxt,
        http_client=http_client,
    )

    cfg = await adapter.fetch_account_config()
    assert cfg.account_mode == "portfolio_margin"
    assert cfg.position_mode == PositionMode.HEDGE
    assert captured_headers[0].get("x-simulated-trading") == "1"

    perm = await adapter.check_api_permissions()
    assert perm.read is True and perm.trade is True and perm.withdraw is False
    assert perm.ips == ("203.0.113.10",)

    pos_res = await adapter.set_position_mode(PositionMode.HEDGE)
    assert pos_res["posMode"] == "long_short_mode"

    lev_res = await adapter.set_leverage("BTC/USDT:USDT", 10, margin_mode=MarginMode.ISOLATED)
    assert lev_res["lever"] == "10"

    amended = await adapter.amend_order(
        "okx-ord-1",
        "BTC/USDT:USDT",
        amount=Decimal("0.259"),
        price=Decimal("61234.56"),
    )
    assert amended.amount == Decimal("0.25")
    assert amended.price == Decimal("61234.5")

    canceled = await adapter.cancel_all("BTC/USDT:USDT")
    assert len(canceled) == 1
    assert canceled[0].status == "canceled"

    options = await adapter.fetch_option_chain("BTC")
    assert len(options) == 1
    assert options[0].strike == Decimal("80000")
    assert options[0].greeks.delta == Decimal("0.5234")
    assert options[0].greeks.implied_volatility == Decimal("0.62")

    await http_client.aclose()
    await adapter.close()


async def test_binance_adapter_papi_eapi_and_permissions() -> None:
    requested_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        path = request.url.path
        if path == "/sapi/v1/account/apiRestrictions":
            return httpx.Response(
                200,
                json={
                    "enableReading": True,
                    "enableSpotAndMarginTrading": True,
                    "enableWithdrawals": True,
                    "ipRestrict": True,
                },
            )
        if path == "/papi/v1/account":
            return httpx.Response(200, json={"accountStatus": "NORMAL"})
        if path == "/papi/v1/um/positionSide/dual":
            return httpx.Response(200, json={"dualSidePosition": True})
        if path == "/papi/v1/balance":
            return httpx.Response(
                200,
                json=[
                    {
                        "asset": "USDT",
                        "crossMarginFree": "2500.5",
                        "crossMarginLocked": "500.0",
                        "totalWalletBalance": "3000.5",
                        "umUnrealizedPNL": "125.25",
                        "cmUnrealizedPNL": "0",
                    }
                ],
            )
        if path == "/papi/v1/um/order":
            return httpx.Response(
                200,
                json={
                    "orderId": 889900,
                    "clientOrderId": "cli-papi",
                    "status": "NEW",
                    "executedQty": "0",
                    "updateTime": 1734134400000,
                },
            )
        if path == "/eapi/v1/exchangeInfo":
            return httpx.Response(
                200,
                json={
                    "optionSymbols": [
                        {
                            "symbol": "BTC-261225-90000-C",
                            "underlying": "BTCUSDT",
                            "strikePrice": "90000",
                            "expiryDate": 1798272000000,
                            "side": "CALL",
                        }
                    ]
                },
            )
        if path == "/eapi/v1/mark":
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": "BTC-261225-90000-C",
                        "markPrice": "3450.5",
                        "delta": "0.412",
                        "gamma": "0.00018",
                        "theta": "-18.9",
                        "vega": "55.2",
                        "markIV": "0.58",
                    }
                ],
            )
        if path == "/eapi/v1/position":
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": "BTC-261225-90000-C",
                        "side": "LONG",
                        "quantity": "2",
                        "markValue": "3450",
                        "entryPrice": "3100",
                        "markPrice": "3450",
                        "unrealizedPNL": "700",
                    }
                ],
            )
        return httpx.Response(404, json={"code": -1000, "msg": "unknown"})

    mock_ccxt = AsyncMock()
    mock_ccxt.precisionMode = 4
    mock_ccxt.load_markets.return_value = {
        "BTC/USDT:USDT": {
            "symbol": "BTC/USDT:USDT",
            "id": "BTCUSDT",
            "base": "BTC",
            "quote": "USDT",
            "settle": "USDT",
            "swap": True,
            "precision": {"price": 0.1, "amount": 0.001},
            "limits": {"amount": {"min": 0.001}, "cost": {"min": 5}},
        }
    }

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    papi_adapter = BinanceAdapter(
        env=AccountEnvironment.LIVE,
        use_papi=True,
        api_key="bn_live_key_1234",
        api_secret="bn_live_secret_1234",
        client=mock_ccxt,
        http_client=http_client,
    )

    perm = await papi_adapter.check_api_permissions()
    assert perm.read is True and perm.trade is True and perm.withdraw is True

    cfg = await papi_adapter.fetch_account_config()
    assert cfg.account_mode == "portfolio_margin"
    assert cfg.position_mode == PositionMode.HEDGE

    bal = await papi_adapter.fetch_balance()
    assert bal["USDT"].unrealized_pnl == Decimal("125.25")
    assert bal["USDT"].equity == Decimal("3125.75")

    ord_info = await papi_adapter.create_order(
        OrderRequest(
            symbol="BTC/USDT:USDT",
            side=OrderSide.BUY,
            order_type=OrderTriggerType.LIMIT,
            amount=Decimal("0.0156"),
            price=Decimal("70000.18"),
            post_only=True,
            client_order_id="cli-papi",
        )
    )
    assert ord_info.order_id == "889900"
    assert ord_info.amount == Decimal("0.015")
    assert any("https://papi.binance.com/papi/v1/um/order" in u for u in requested_urls)

    eapi_adapter = BinanceAdapter(
        env=AccountEnvironment.LIVE,
        account_scope="eapi",
        api_key="bn_live_key_1234",
        api_secret="bn_live_secret_1234",
        client=mock_ccxt,
        http_client=http_client,
    )
    opts = await eapi_adapter.fetch_option_chain("BTC")
    assert len(opts) == 1
    assert opts[0].greeks.vega == Decimal("55.2")
    assert opts[0].greeks.implied_volatility == Decimal("0.58")

    eapi_pos = await eapi_adapter.fetch_positions()
    assert len(eapi_pos) == 1
    assert eapi_pos[0].unrealized_pnl == Decimal("700")

    await http_client.aclose()
    await papi_adapter.close()
    await eapi_adapter.close()


async def test_factory_plugin_registration_and_engine_only_decryption() -> None:
    @register_exchange_adapter("custom_dex_test")
    class _DummyCustomAdapter(ExchangeAdapter):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(
                exchange="custom_dex_test",
                env=kwargs.get("env", AccountEnvironment.DEMO),
            )

        async def fetch_balance(self, account_type: str | None = None) -> dict[str, Any]:
            return {}

        async def fetch_positions(self, symbols: list[str] | None = None) -> list[Any]:
            return []

        async def set_leverage(self, symbol: str, leverage: int, **kwargs: Any) -> dict[str, Any]:
            return {}

        async def set_margin_mode(
            self, symbol: str, margin_mode: MarginMode, **kwargs: Any
        ) -> dict[str, Any]:
            return {}

        async def set_position_mode(self, mode: PositionMode, **kwargs: Any) -> dict[str, Any]:
            return {}

        async def fetch_account_config(self) -> Any:
            return None

        async def create_order(self, request: OrderRequest) -> Any:
            return None

        async def cancel_order(self, order_id: str, symbol: str, **kwargs: Any) -> Any:
            return None

        async def cancel_all(self, symbol: str | None = None) -> list[Any]:
            return []

        async def amend_order(self, order_id: str, symbol: str, **kwargs: Any) -> Any:
            return None

        async def fetch_order(self, order_id: str, symbol: str, **kwargs: Any) -> Any:
            return None

        async def fetch_open_orders(self, symbol: str | None = None) -> list[Any]:
            return []

        async def fetch_my_trades(self, symbol: str | None = None, **kwargs: Any) -> list[Any]:
            return []

        async def fetch_ohlcv(self, symbol: str, timeframe: str = "1m", **kwargs: Any) -> list[Any]:
            return []

        async def fetch_order_book(self, symbol: str, **kwargs: Any) -> Any:
            return None

        async def fetch_ticker(self, symbol: str) -> Any:
            return None

        async def fetch_funding_rate(self, symbol: str) -> Any:
            return None

        async def fetch_funding_history(self, symbol: str, **kwargs: Any) -> list[Any]:
            return []

        async def fetch_mark_price(self, symbol: str) -> Any:
            return None

        async def fetch_option_chain(self, underlying: str, **kwargs: Any) -> list[Any]:
            return []

        async def load_markets(self, *, reload: bool = False) -> dict[str, MarketInfo]:
            return {}

        async def check_api_permissions(self) -> Any:
            return None

        async def close(self) -> None:
            return None

    created = ExchangeAdapterFactory.create("custom_dex_test", env="demo")
    assert isinstance(created, _DummyCustomAdapter)
    assert "okx" in ExchangeAdapterFactory.list_registered_exchanges()
    assert "binance" in ExchangeAdapterFactory.list_registered_exchanges()

    # 测试 EngineAccountDecryptor 权限隔离与分字段解密
    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    cipher = EnvelopeCipher(EnvMasterKeyProvider(master_b64))
    with pytest.raises(AuthorizationError):
        EngineAccountDecryptor(cipher, service_name="api")

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    account_id = uuid.uuid4()
    aad = build_credential_aad(
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        credential_id=str(account_id),
    )
    payload = ExchangeSecretPayload(
        api_key="okx_live_alpha_1234",
        api_secret="okx_live_secret_5678",
        passphrase="pass_phrase_okx",  # noqa: S106
    )
    encrypted = await cipher.encrypt_account_fields(payload, aad=aad)
    account = ExchangeAccount(
        id=account_id,
        tenant_id=tenant_id,
        user_id=user_id,
        exchange="okx",
        env="demo",
        label="OKX Demo Account",
        masked_api_key=mask_api_key(payload.api_key),
        key_id=encrypted.key_id,
        dek_nonce_b64=encrypted.dek_nonce_b64,
        encrypted_dek_b64=encrypted.encrypted_dek_b64,
        encrypted_key=encrypted.encrypted_key.model_dump(),
        encrypted_secret=encrypted.encrypted_secret.model_dump(),
        encrypted_passphrase=(
            encrypted.encrypted_passphrase.model_dump()
            if encrypted.encrypted_passphrase is not None
            else None
        ),
        key_fingerprint=compute_key_fingerprint(
            exchange="okx",
            environment="demo",
            api_key=payload.api_key,
            pepper="test_pepper_32_bytes_minimum_ok!",
        ),
        permissions={"read": True, "trade": True, "withdraw": False},
        has_withdraw_permission=False,
        status="active",
        last_checked_at=datetime.now(UTC),
    )

    decryptor = EngineAccountDecryptor(cipher, service_name="engine")
    adapter = await ExchangeAdapterFactory.from_encrypted_account(
        account,
        decryptor=decryptor,
        trace_id="trace-test-1",
    )
    assert isinstance(adapter, OkxAdapter)
    assert adapter.user_id == str(user_id)
    await adapter.close()


async def test_ccxt_and_binance_remaining_methods_and_error_paths() -> None:
    mock_ccxt = AsyncMock()
    mock_ccxt.precisionMode = 4
    mock_ccxt.load_markets.return_value = {
        "ETH/USDT:USDT": {
            "symbol": "ETH/USDT:USDT",
            "id": "ETHUSDT",
            "base": "ETH",
            "quote": "USDT",
            "settle": "USDT",
            "swap": True,
            "precision": {"price": 2, "amount": 3},
            "limits": {"amount": {"min": 0.001}, "cost": {"min": 5}},
        }
    }
    mock_ccxt.set_leverage.return_value = {"leverage": 5}
    mock_ccxt.set_margin_mode.return_value = {"marginMode": "cross"}
    mock_ccxt.set_position_mode.return_value = {"hedged": False}
    mock_ccxt.cancel_order.return_value = {
        "id": "c-1",
        "symbol": "ETH/USDT:USDT",
        "side": "sell",
        "type": "limit",
        "status": "canceled",
        "amount": "1",
        "filled": "0",
        "price": "3200",
        "timestamp": 1734134400000,
    }
    mock_ccxt.edit_order.return_value = {
        "id": "c-1",
        "symbol": "ETH/USDT:USDT",
        "side": "sell",
        "type": "limit",
        "status": "open",
        "amount": "2",
        "filled": "0",
        "price": "3250",
        "timestamp": 1734134400000,
    }
    mock_ccxt.fetch_order.return_value = mock_ccxt.edit_order.return_value
    mock_ccxt.fetch_open_orders.return_value = [mock_ccxt.edit_order.return_value]
    mock_ccxt.cancel_all_orders.return_value = [mock_ccxt.cancel_order.return_value]
    mock_ccxt.fetch_balance.return_value = {"free": {}, "used": {}, "total": {}}

    adapter = CcxtAdapter(exchange="bybit", env=AccountEnvironment.TESTNET, client=mock_ccxt)
    await adapter.set_leverage("ETH/USDT:USDT", 5, margin_mode=MarginMode.CROSS)
    await adapter.set_margin_mode("ETH/USDT:USDT", MarginMode.CROSS, leverage=5)
    await adapter.set_position_mode(PositionMode.ONE_WAY)
    edited = await adapter.amend_order(
        "c-1", "ETH/USDT:USDT", amount=Decimal("2"), price=Decimal("3250")
    )
    assert edited.price == Decimal("3250")
    fetched = await adapter.fetch_order("c-1", "ETH/USDT:USDT")
    assert fetched.order_id == "c-1"
    opens = await adapter.fetch_open_orders("ETH/USDT:USDT")
    assert len(opens) == 1
    canceled_all = await adapter.cancel_all("ETH/USDT:USDT")
    assert len(canceled_all) == 1
    perm = await adapter.check_api_permissions()
    assert perm.read is True
    await adapter.close()

    def _bn_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/fapi/v2/account":
            return httpx.Response(200, json={"canTrade": True})
        if path == "/fapi/v1/leverage":
            return httpx.Response(200, json={"leverage": 10})
        if path == "/fapi/v1/marginType":
            return httpx.Response(200, json={"code": 200, "msg": "success"})
        if path == "/fapi/v1/positionSide/dual":
            return httpx.Response(200, json={"dualSidePosition": False})
        if path == "/papi/v1/um/allOpenOrders":
            return httpx.Response(200, json={"code": 200})
        if path == "/eapi/v1/allOpenOrders":
            return httpx.Response(200, json={"code": 200})
        return httpx.Response(400, json={"code": -2011, "msg": "Unknown order"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_bn_handler))
    bn_test = BinanceAdapter(
        env=AccountEnvironment.TESTNET,
        account_scope="usdm",
        api_key="bn_test_key_1234",
        api_secret="bn_test_sec_1234",
        client=mock_ccxt,
        http_client=http_client,
    )
    assert (await bn_test.check_api_permissions()).withdraw is False
    assert (await bn_test.fetch_account_config()).position_mode == PositionMode.ONE_WAY
    assert (await bn_test.set_leverage("ETH/USDT:USDT", 10))["leverage"] == 10
    await bn_test.set_margin_mode("ETH/USDT:USDT", MarginMode.ISOLATED)
    await bn_test.set_position_mode(PositionMode.ONE_WAY)
    usdm_cancelled = await bn_test.cancel_all("ETH/USDT:USDT")
    assert len(usdm_cancelled) == 1
    assert usdm_cancelled[0].order_id == "c-1"
    await bn_test.close()

    bn_papi = BinanceAdapter(
        env=AccountEnvironment.LIVE,
        use_papi=True,
        api_key="bn_live_key_1234",
        api_secret="bn_live_sec_1234",
        client=mock_ccxt,
        http_client=http_client,
    )
    assert await bn_papi.cancel_all("ETH/USDT:USDT") == []
    await bn_papi.close()
    await http_client.aclose()
