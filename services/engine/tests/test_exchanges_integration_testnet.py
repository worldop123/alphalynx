"""services/engine/tests/test_exchanges_integration_testnet.py — 交易所官方模拟/测试网可选集成测试。

默认跳过；如需真实联调测试网，请设置环境变量：
- ALPHALYNX_RUN_TESTNET_INTEGRATION=1
- OKX_DEMO_API_KEY / OKX_DEMO_API_SECRET / OKX_DEMO_PASSPHRASE
- BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET
"""

import os

import pytest
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_shared.enums import AccountEnvironment

_RUN_INTEGRATION = os.getenv("ALPHALYNX_RUN_TESTNET_INTEGRATION") == "1"


@pytest.mark.skipif(
    not _RUN_INTEGRATION,
    reason="默认跳过真实交易所测试网联调；设置 ALPHALYNX_RUN_TESTNET_INTEGRATION=1 后启用",
)
async def test_okx_demo_integration_smoke() -> None:
    api_key = os.getenv("OKX_DEMO_API_KEY")
    api_secret = os.getenv("OKX_DEMO_API_SECRET")
    passphrase = os.getenv("OKX_DEMO_PASSPHRASE")
    if not (api_key and api_secret and passphrase):
        pytest.skip("未提供 OKX_DEMO_API_KEY / SECRET / PASSPHRASE")

    adapter = ExchangeAdapterFactory.create(
        "okx",
        env=AccountEnvironment.DEMO,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
    )
    try:
        perm = await adapter.check_api_permissions()
        assert perm.read is True
        assert perm.withdraw is False
        ticker = await adapter.fetch_ticker("BTC/USDT")
        assert ticker.last is not None
        await adapter.fetch_balance()
    finally:
        await adapter.close()


@pytest.mark.skipif(
    not _RUN_INTEGRATION,
    reason="默认跳过真实交易所测试网联调；设置 ALPHALYNX_RUN_TESTNET_INTEGRATION=1 后启用",
)
async def test_binance_testnet_integration_smoke() -> None:
    api_key = os.getenv("BINANCE_TESTNET_API_KEY")
    api_secret = os.getenv("BINANCE_TESTNET_API_SECRET")
    if not (api_key and api_secret):
        pytest.skip("未提供 BINANCE_TESTNET_API_KEY / SECRET")

    adapter = ExchangeAdapterFactory.create(
        "binance",
        env=AccountEnvironment.TESTNET,
        api_key=api_key,
        api_secret=api_secret,
    )
    try:
        perm = await adapter.check_api_permissions()
        assert perm.read is True
        assert perm.withdraw is False
        markets = await adapter.load_markets()
        assert "BTC/USDT" in markets
    finally:
        await adapter.close()
