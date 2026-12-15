"""tests/test_exchange_adapters.py — 交易所适配层、权限防提现探测与 Decimal 标准化测试。"""

from decimal import Decimal
from typing import Any

import pytest
from alphalynx_engine.exchange_adapters.ccxt_adapter import CCXTExchangeAdapter
from alphalynx_engine.exchange_adapters.models import parse_exchange_decimal
from alphalynx_shared.crypto.envelope import ExchangeSecretPayload
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType
from alphalynx_shared.exceptions import ExternalServiceError, WithdrawPermissionForbiddenError


class _MockCCXTClient:
    """模拟 CCXT Pro 客户端，用于离线验证适配层与权限校验逻辑。"""

    def __init__(
        self,
        *,
        okx_perm: str = "read_only,trade",
        binance_raw: dict[str, Any] | None = None,
    ) -> None:
        self._okx_perm = okx_perm
        self._binance_raw = binance_raw or {
            "enableReading": True,
            "enableSpotAndMarginTrading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
        }

    async def privateGetAccountConfig(self) -> dict[str, Any]:  # noqa: N802
        return {"data": [{"perm": self._okx_perm}]}

    async def sapiGetAccountApiRestrictions(self) -> dict[str, Any]:  # noqa: N802
        return self._binance_raw

    async def load_markets(self, _reload: bool = True) -> dict[str, Any]:
        return {
            "BTC/USDT": {
                "id": "BTC-USDT",
                "type": "spot",
                "spot": True,
                "base": "BTC",
                "quote": "USDT",
                "precision": {"price": 0.1, "amount": 0.0001},
                "limits": {"cost": {"min": 5}},
                "active": True,
            },
            "BTC/USDT:USDT": {
                "id": "BTC-USDT-SWAP",
                "type": "swap",
                "linear": True,
                "inverse": False,
                "base": "BTC",
                "quote": "USDT",
                "settle": "USDT",
                "contractSize": "0.01",
                "precision": {"price": 0.1, "amount": 1},
                "limits": {"cost": {"min": 5}, "leverage": {"max": 100}},
                "active": True,
            },
            "BTC-261225-100000-C": {
                "id": "BTC-261225-100000-C",
                "type": "option",
                "option": True,
                "base": "BTC",
                "quote": "USD",
                "precision": {"price": 0.0005, "amount": 0.1},
                "active": True,
            },
        }

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        return {
            "symbol": symbol,
            "last": "98123.45",
            "bid": "98123.00",
            "ask": "98124.00",
            "quoteVolume": "123456789.12",
            "markPrice": "98120.11",
            "info": {"fundingRate": "0.00015"},
            "timestamp": 1765640000000,
        }

    async def fetch_ohlcv(
        self, _symbol: str, *, timeframe: str = "1h", limit: int = 200
    ) -> list[list[Any]]:
        _ = (timeframe, limit)
        return [[1765640000000, "98000", "98500", "97900", "98200", "123.45"]]

    async def fetch_order_book(self, _symbol: str, *, limit: int = 20) -> dict[str, Any]:
        _ = limit
        return {
            "bids": [["98123", "1.5"]],
            "asks": [["98124", "2.0"]],
            "timestamp": 1765640000000,
            "nonce": 42,
        }

    async def fetch_balance(self) -> dict[str, Any]:
        return {
            "timestamp": 1765640000000,
            "free": {"USDT": "1000.5"},
            "used": {"USDT": "100.0"},
            "total": {"USDT": "1100.5"},
        }

    async def fetch_positions(self) -> list[dict[str, Any]]:
        return [
            {
                "symbol": "BTC/USDT:USDT",
                "side": "long",
                "contracts": "0.2",
                "entryPrice": "97000",
                "markPrice": "98000",
                "liquidationPrice": "85000",
                "leverage": "5",
                "unrealizedPnl": "200",
                "initialMargin": "3880",
                "timestamp": 1765640000000,
            }
        ]

    async def fetch_open_orders(self, _symbol: str | None = None) -> list[dict[str, Any]]:
        return [
            {
                "id": "ex-100",
                "clientOrderId": "cl-100",
                "symbol": "BTC/USDT:USDT",
                "side": "buy",
                "type": "limit",
                "status": "open",
                "price": "97500",
                "amount": "0.1",
                "filled": "0",
                "fee": {"cost": "0", "currency": "USDT"},
                "timestamp": 1765640000000,
            }
        ]

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: str,
        price: str | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        self.last_order_params = params  # type: ignore[attr-defined]
        return {
            "id": "ex-created-1",
            "clientOrderId": params.get("clientOrderId"),
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "status": "open",
            "price": price,
            "amount": amount,
            "filled": "0",
            "timestamp": 1765640000000,
        }

    async def cancel_order(self, _order_id: str, _symbol: str) -> dict[str, Any]:
        return {"id": _order_id, "status": "canceled"}

    async def close(self) -> None:
        return None


def test_parse_exchange_decimal() -> None:
    assert parse_exchange_decimal("0.00012345") == Decimal("0.00012345")
    assert parse_exchange_decimal(100.25) == Decimal("100.25")
    with pytest.raises(ValueError):
        parse_exchange_decimal("NaN")


async def test_okx_permission_rejects_withdraw_and_allows_trade() -> None:
    creds = ExchangeSecretPayload(api_key="okx-key", api_secret="okx-secret", passphrase="p")

    safe_adapter = CCXTExchangeAdapter(
        ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        credentials=creds,
        ccxt_client=_MockCCXTClient(okx_perm="read_only,trade"),
    )
    report = await safe_adapter.inspect_api_permissions()
    assert report.can_read is True
    assert report.can_trade is True
    assert report.can_withdraw is False

    unsafe_adapter = CCXTExchangeAdapter(
        ExchangeId.OKX,
        environment=AccountEnvironment.LIVE,
        credentials=creds,
        ccxt_client=_MockCCXTClient(okx_perm="read_only,trade,withdraw"),
    )
    with pytest.raises(WithdrawPermissionForbiddenError):
        await unsafe_adapter.inspect_api_permissions()


async def test_binance_permission_rejects_withdraw_and_missing_field() -> None:
    creds = ExchangeSecretPayload(api_key="bn-key", api_secret="bn-secret")

    unsafe = CCXTExchangeAdapter(
        ExchangeId.BINANCE,
        environment=AccountEnvironment.LIVE,
        credentials=creds,
        ccxt_client=_MockCCXTClient(
            binance_raw={
                "enableReading": True,
                "enableSpotAndMarginTrading": True,
                "enableWithdrawals": True,
            }
        ),
    )
    with pytest.raises(WithdrawPermissionForbiddenError):
        await unsafe.inspect_api_permissions()

    missing_field = CCXTExchangeAdapter(
        ExchangeId.BINANCE,
        environment=AccountEnvironment.LIVE,
        credentials=creds,
        ccxt_client=_MockCCXTClient(binance_raw={"enableReading": True}),
    )
    with pytest.raises(ExternalServiceError):
        await missing_field.inspect_api_permissions()


async def test_load_instruments_and_fetch_ticker_returns_decimals() -> None:
    adapter = CCXTExchangeAdapter(
        ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        ccxt_client=_MockCCXTClient(),
    )
    spot = await adapter.load_instruments(market_type=MarketType.SPOT)
    assert len(spot) == 1
    assert spot[0].tick_size == Decimal("0.1")

    options = await adapter.load_instruments(market_type=MarketType.OPTION)
    assert len(options) == 1
    assert options[0].market_type == MarketType.OPTION

    ticker = await adapter.fetch_ticker("BTC/USDT:USDT")
    assert ticker.last_price == Decimal("98123.45")
    assert ticker.funding_rate == Decimal("0.00015")
    assert isinstance(ticker.last_price, Decimal)

    klines = await adapter.fetch_ohlcv("BTC/USDT:USDT", "1h")
    assert klines[0].close == Decimal("98200")
    book = await adapter.fetch_orderbook("BTC/USDT:USDT")
    assert book.bids[0].price == Decimal("98123")
    bals = await adapter.fetch_balances()
    assert bals[0].total == Decimal("1100.5")
    pos = await adapter.fetch_positions()
    assert pos[0].unrealized_pnl == Decimal("200")
    open_ords = await adapter.fetch_open_orders()
    assert open_ords[0].exchange_order_id == "ex-100"

    mock_client = _MockCCXTClient()
    order_adapter = CCXTExchangeAdapter(
        ExchangeId.OKX,
        environment=AccountEnvironment.DEMO,
        ccxt_client=mock_client,
    )
    from alphalynx_shared.enums import OrderSide, OrderType

    placed = await order_adapter.place_order(
        symbol="BTC/USDT:USDT",
        side=OrderSide.BUY,
        order_type=OrderType.POST_ONLY,
        quantity=Decimal("0.05"),
        price=Decimal("97000"),
        client_order_id="cl-stp-1",
    )
    assert placed.exchange_order_id == "ex-created-1"
    assert mock_client.last_order_params["stpMode"] == "cancel_taker"  # type: ignore[attr-defined]
    assert await order_adapter.cancel_order(symbol="BTC/USDT:USDT", order_id="ex-created-1") is True
