"""单元测试：5 大新交易所与链上 DEX 适配器、统一保证金、SOR、费率优化及活期理财。"""

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import httpx
import pytest
from alphalynx_engine.exchanges.binance import BinanceAdapter
from alphalynx_engine.exchanges.bitget import BitgetAdapter
from alphalynx_engine.exchanges.bybit import BybitAdapter
from alphalynx_engine.exchanges.deribit import DeribitAdapter
from alphalynx_engine.exchanges.earn import EarnApiService
from alphalynx_engine.exchanges.endpoints import resolve_endpoints
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_engine.exchanges.gate import GateAdapter
from alphalynx_engine.exchanges.hyperliquid import (
    HyperliquidAdapter,
    validate_hyperliquid_agent_credentials,
)
from alphalynx_engine.exchanges.okx import OkxAdapter
from alphalynx_engine.exchanges.types import OrderBookLevel, OrderBookSnapshot
from alphalynx_engine.execution.router import ExecutionRouter
from alphalynx_engine.execution.shadow import ShadowMatchingEngine
from alphalynx_engine.execution.smart_routing import (
    FeeOptimizer,
    FillFeeRecord,
    SmartOrderRouter,
    VenueFeeSchedule,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, RiskPolicy
from alphalynx_engine.risk.shield import LynxShield, RiskTokenVerificationError
from alphalynx_shared.enums import (
    AccountEnvironment,
    OrderSide,
    OrderStatus,
    TradingMode,
)
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.types import utc_now


def test_e2_factory_registers_all_new_exchanges_and_endpoints() -> None:
    registered = set(ExchangeAdapterFactory.list_registered_exchanges())
    for ex in ("okx", "binance", "bybit", "bitget", "gate", "deribit", "hyperliquid"):
        assert ex in registered

    assert resolve_endpoints("bybit", AccountEnvironment.DEMO).rest_url == "https://api-demo.bybit.com"
    assert resolve_endpoints("bitget", AccountEnvironment.DEMO).headers["paptrading"] == "1"
    assert resolve_endpoints("gate", AccountEnvironment.TESTNET).rest_url.endswith("/api/v4")
    assert "test.deribit.com" in resolve_endpoints("deribit", AccountEnvironment.TESTNET).rest_url
    assert "testnet" in resolve_endpoints("hyperliquid", AccountEnvironment.TESTNET).rest_url


async def test_bybit_adapter_uta_permissions_margin_and_options() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.url.path == "/v5/user/query-api":
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "result": {
                        "readOnly": 0,
                        "ips": ["1.2.3.4"],
                        "permissions": {
                            "ContractTrade": ["Order", "Position"],
                            "Spot": ["SpotTrade"],
                            "Wallet": [],
                        },
                    },
                },
            )
        if request.url.path == "/v5/account/wallet-balance":
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "accountType": "UNIFIED",
                                "totalEquity": "10000",
                                "totalAvailableBalance": "7500",
                                "totalInitialMargin": "1500",
                                "totalMaintenanceMargin": "500",
                            }
                        ]
                    },
                },
            )
        if request.url.path == "/v5/market/tickers":
            return httpx.Response(
                200,
                json={
                    "retCode": 0,
                    "result": {
                        "list": [
                            {
                                "symbol": "BTC-27MAR26-100000-C",
                                "deliveryTime": "1774569600000",
                                "markPrice": "2500",
                                "bid1Price": "2480",
                                "ask1Price": "2520",
                                "openInterest": "120",
                                "delta": "0.35",
                                "gamma": "0.0002",
                                "theta": "-15.4",
                                "vega": "30.1",
                                "markIv": "0.58",
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404, json={})

    client = httpx.AsyncClient(
        base_url="https://api-demo.bybit.com",
        transport=httpx.MockTransport(handler),
    )
    adapter = BybitAdapter(
        env=AccountEnvironment.DEMO,
        api_key="bybit-demo-key",
        api_secret="bybit-demo-secret",  # noqa: S106
        http_client=client,
    )
    try:
        perms = await adapter.check_api_permissions()
        assert perms.read is True
        assert perms.trade is True
        assert perms.withdraw is False
        assert perms.ip_restricted is True
        assert "x-bapi-sign" in seen_headers[0]

        snap = await adapter.fetch_unified_margin_snapshot()
        assert snap.portfolio_margin_enabled is True
        assert snap.total_equity_usdt == Decimal("10000")
        assert snap.margin_ratio_pct == Decimal("5.0000")
        assert snap.liquidation_distance_pct == Decimal("95.0000")

        opts = await adapter.fetch_option_chain("BTC", expiry="27MAR26")
        assert len(opts) == 1
        assert opts[0].greeks.delta == Decimal("0.35")
        assert opts[0].strike == Decimal("100000")
    finally:
        await adapter.close()
        await client.aclose()


async def test_bitget_demo_header_gate_testnet_and_deribit_pm() -> None:
    bg_headers: list[dict[str, str]] = []

    def bg_handler(request: httpx.Request) -> httpx.Response:
        bg_headers.append(dict(request.headers))
        if request.url.path == "/api/v2/spot/account/info":
            return httpx.Response(
                200,
                json={"code": "00000", "data": {"authorities": ["trade"], "ips": ["9.9.9.9"]}},
            )
        return httpx.Response(
            200,
            json={
                "code": "00000",
                "data": [
                    {
                        "usdtEquity": "5000",
                        "available": "4200",
                        "locked": "500",
                        "crossedMargin": "250",
                        "crossedMarginRate": "0.05",
                    }
                ],
            },
        )

    bg_client = httpx.AsyncClient(
        base_url="https://api.bitget.com",
        transport=httpx.MockTransport(bg_handler),
    )
    bitget = BitgetAdapter(
        env=AccountEnvironment.DEMO,
        api_key="bg-key",
        api_secret="bg-sec",  # noqa: S106
        passphrase="bg-pp",  # noqa: S106
        http_client=bg_client,
    )
    try:
        perms = await bitget.check_api_permissions()
        assert perms.trade is True
        assert perms.withdraw is False
        assert bg_headers[0].get("paptrading") == "1"
        snap = await bitget.fetch_unified_margin_snapshot()
        assert snap.total_equity_usdt == Decimal("5000")
        assert snap.margin_ratio_pct == Decimal("5.0000")
    finally:
        await bitget.close()
        await bg_client.aclose()

    def gate_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/wallet/fee"):
            return httpx.Response(200, json={"maker_fee": "0.001", "taker_fee": "0.001"})
        if request.url.path.endswith("/futures/usdt/accounts"):
            return httpx.Response(
                200,
                json={
                    "total": "8000",
                    "available": "6000",
                    "order_margin": "400",
                    "position_margin": "800",
                    "in_dual_mode": False,
                },
            )
        return httpx.Response(
            200,
            json=[
                {
                    "name": "BTC_USDT-20260327-100000-C",
                    "expiration_time": 1774569600,
                    "strike_price": "100000",
                    "is_call": True,
                    "mark_price": "1800",
                }
            ],
        )

    gate_client = httpx.AsyncClient(
        base_url="https://api.gateio.ws/api/v4",
        transport=httpx.MockTransport(gate_handler),
    )
    gate = GateAdapter(
        env=AccountEnvironment.TESTNET,
        api_key="gt-key",
        api_secret="gt-sec",  # noqa: S106
        http_client=gate_client,
    )
    try:
        g_perms = await gate.check_api_permissions()
        assert g_perms.withdraw is False
        g_snap = await gate.fetch_unified_margin_snapshot()
        assert g_snap.account_mode == "futures_cross"
        assert g_snap.total_equity_usdt == Decimal("8000")
        assert g_snap.margin_ratio_pct == Decimal("5.0000")
        g_opts = await gate.fetch_option_chain("BTC", expiry="20260327")
        assert len(g_opts) == 1
        assert g_opts[0].option_type == "call"
    finally:
        await gate.close()
        await gate_client.aclose()

    def deribit_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method")
        if method == "public/auth":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "access_token": "deri-token",
                        "scope": "account:read trade:read_write",
                    }
                },
            )
        if method == "private/get_account_summary":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "portfolio_margining_enabled": True,
                        "equity": 12.5,
                        "available_funds": 9.5,
                        "initial_margin": 2.0,
                        "maintenance_margin": 1.0,
                    }
                },
            )
        if method == "private/simulate_portfolio":
            return httpx.Response(
                200,
                json={"result": {"projected_maintenance_margin": 1.25}},
            )
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "instrument_name": "BTC-27MAR26-100000-P",
                        "mark_price": 0.04,
                        "bid_price": 0.039,
                        "ask_price": 0.041,
                        "open_interest": 250,
                        "mark_iv": 55.2,
                        "greeks": {"delta": -0.28, "gamma": 0.001, "theta": -10, "vega": 22},
                    }
                ]
            },
        )

    deri_client = httpx.AsyncClient(
        base_url="https://test.deribit.com",
        transport=httpx.MockTransport(deribit_handler),
    )
    deribit = DeribitAdapter(
        env=AccountEnvironment.TESTNET,
        api_key="deri-id",
        api_secret="deri-sec",  # noqa: S106
        http_client=deri_client,
    )
    try:
        d_perms = await deribit.check_api_permissions()
        assert d_perms.read is True
        assert d_perms.trade is True
        assert d_perms.withdraw is False

        d_snap = await deribit.fetch_unified_margin_snapshot("BTC")
        assert d_snap.portfolio_margin_enabled is True
        assert d_snap.margin_ratio_pct == Decimal("8.0000")

        sim = await deribit.simulate_portfolio_margin(
            currency="BTC",
            simulated_positions={"BTC-27MAR26-100000-P": Decimal("1")},
        )
        assert sim["projected_maintenance_margin"] == 1.25

        d_opts = await deribit.fetch_option_chain("BTC", expiry="27MAR26")
        assert len(d_opts) == 1
        assert d_opts[0].greeks.delta == Decimal("-0.28")
    finally:
        await deribit.close()
        await deri_client.aclose()


async def test_hyperliquid_agent_wallet_only_and_rejects_mnemonic() -> None:
    mnemonic = (
        "abandon ability able about above absent absorb abstract absurd abuse access accident"
    )
    with pytest.raises(ValidationError, match="助记词"):
        validate_hyperliquid_agent_credentials(
            wallet_address="0x1234567890abcdef1234567890abcdef12345678",
            agent_private_key=mnemonic,
        )

    with pytest.raises(ValidationError, match="助记词"):
        HyperliquidAdapter(
            env=AccountEnvironment.TESTNET,
            api_key="0x1234567890abcdef1234567890abcdef12345678",
            api_secret=mnemonic,  # noqa: S106
        )

    def hl_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        req_type = body.get("type")
        if req_type == "extraAgents":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "AlphaLynxAgent",
                        "address": "0xagent01",
                        "validUntil": 1893456000000,
                    }
                ],
            )
        return httpx.Response(
            200,
            json={
                "withdrawable": "3200.5",
                "marginSummary": {
                    "accountValue": "4000.5",
                    "totalMarginUsed": "600",
                },
                "crossMaintenanceMarginUsed": "200",
            },
        )

    hl_client = httpx.AsyncClient(
        base_url="https://api.hyperliquid-testnet.xyz",
        transport=httpx.MockTransport(hl_handler),
    )
    hl = HyperliquidAdapter(
        env=AccountEnvironment.TESTNET,
        api_key="0x1234567890abcdef1234567890abcdef12345678",
        api_secret="0xdeadbeef1234567890abcdef",  # noqa: S106
        http_client=hl_client,
    )
    try:
        perms = await hl.check_api_permissions()
        assert perms.read is True
        assert perms.trade is True
        assert perms.withdraw is False

        snap = await hl.fetch_unified_margin_snapshot()
        assert snap.exchange == "hyperliquid"
        assert snap.total_equity_usdt == Decimal("4000.5")
        assert snap.margin_ratio_pct == Decimal("4.9994")
    finally:
        await hl.close()
        await hl_client.aclose()


async def test_okx_and_binance_unified_margin_snapshots() -> None:
    def okx_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v5/account/config":
            return httpx.Response(
                200, json={"code": "0", "data": [{"acctLv": "4", "posMode": "net_mode"}]}
            )
        return httpx.Response(
            200,
            json={
                "code": "0",
                "data": [
                    {
                        "totalEq": "20000",
                        "availEq": "16000",
                        "imr": "2500",
                        "mmr": "1000",
                        "mgnRatio": "10.0",
                        "uTime": "1730000000000",
                    }
                ],
            },
        )

    okx_client = httpx.AsyncClient(
        base_url="https://www.okx.com",
        transport=httpx.MockTransport(okx_handler),
    )
    okx = OkxAdapter(
        env=AccountEnvironment.DEMO,
        api_key="okx-k",
        api_secret="okx-s",  # noqa: S106
        passphrase="okx-p",  # noqa: S106
        http_client=okx_client,
    )
    try:
        okx_snap = await okx.fetch_unified_margin_snapshot()
        assert okx_snap.portfolio_margin_enabled is True
        assert okx_snap.total_equity_usdt == Decimal("20000")
        assert okx_snap.liquidation_distance_pct == Decimal("90.0000")
    finally:
        await okx.close()
        await okx_client.aclose()

    def bn_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "accountEquity": "15000",
                "virtualMaxWithdrawAmount": "12000",
                "accountInitialMargin": "2000",
                "accountMaintMargin": "600",
                "uniMMR": "5.0",
                "updateTime": 1730000000000,
            },
        )

    bn_client = httpx.AsyncClient(
        base_url="https://papi.binance.com",
        transport=httpx.MockTransport(bn_handler),
    )
    bn = BinanceAdapter(
        env=AccountEnvironment.LIVE,
        use_papi=True,
        api_key="bn-k",
        api_secret="bn-s",  # noqa: S106
        http_client=bn_client,
    )
    try:
        bn_snap = await bn.fetch_unified_margin_snapshot()
        assert bn_snap.account_mode == "portfolio_margin"
        assert bn_snap.total_equity_usdt == Decimal("15000")
        assert bn_snap.liquidation_distance_pct == Decimal("80.0000")
    finally:
        await bn.close()
        await bn_client.aclose()


async def test_smart_order_router_fee_optimizer_and_lynx_shield_enforced() -> None:
    class _FakeVenueAdapter:
        def __init__(self, exchange: str, book: OrderBookSnapshot) -> None:
            self.exchange = exchange
            self._book = book
            self.created_orders: list[Any] = []

        async def fetch_order_book(self, symbol: str, *, limit: int = 20) -> OrderBookSnapshot:
            _ = (symbol, limit)
            return self._book

        async def place_order(self, **kwargs: Any) -> dict[str, Any]:
            self.created_orders.append(kwargs)
            return {"order_id": "sor-ord-01", "status": "filled"}

    now = utc_now()
    # OKX 盘口更深且手续费有抵扣，Binance 盘口较薄滑点高，Bybit 余额不足（不得跨所转账被排除）
    okx_book = OrderBookSnapshot(
        symbol="BTC/USDT",
        bids=(OrderBookLevel(Decimal("99990"), Decimal("2")),),
        asks=(OrderBookLevel(Decimal("100000"), Decimal("5")),),
        timestamp=now,
    )
    bn_book = OrderBookSnapshot(
        symbol="BTC/USDT",
        bids=(OrderBookLevel(Decimal("99980"), Decimal("2")),),
        asks=(
            OrderBookLevel(Decimal("100000"), Decimal("0.5")),
            OrderBookLevel(Decimal("100200"), Decimal("2")),
        ),
        timestamp=now,
    )
    bybit_book = OrderBookSnapshot(
        symbol="BTC/USDT",
        bids=(OrderBookLevel(Decimal("99995"), Decimal("2")),),
        asks=(OrderBookLevel(Decimal("99998"), Decimal("5")),),
        timestamp=now,
    )

    okx_venue = _FakeVenueAdapter("okx", okx_book)
    sor = SmartOrderRouter()
    plan = await sor.evaluate_best_route(
        symbol="BTC/USDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        adapters_with_fees=[
            (
                okx_venue,
                VenueFeeSchedule(
                    exchange="okx",
                    taker_fee_bps=Decimal("5"),
                    platform_token_discount_active=True,
                    platform_token_discount_pct=Decimal("20"),
                ),
                Decimal("150000"),
            ),
            (
                _FakeVenueAdapter("binance", bn_book),
                VenueFeeSchedule(exchange="binance", taker_fee_bps=Decimal("5")),
                Decimal("150000"),
            ),
            (
                _FakeVenueAdapter("bybit", bybit_book),
                VenueFeeSchedule(exchange="bybit", taker_fee_bps=Decimal("4")),
                Decimal("1000"),  # 余额不足，自动跳过避免跨所划转
            ),
        ],
    )
    assert plan.selected_exchange == "okx"
    assert plan.estimated_savings_usdt > Decimal("0")
    bybit_q = [q for q in plan.all_quotes if q.exchange == "bybit"][0]
    assert bybit_q.eligible is False

    # 强制经 Lynx Shield 验签才可执行；直接复用 EarnApiService 的 post-redemption OrderIntent
    def okx_earn_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v5/account/config":
            return httpx.Response(
                200,
                json={"code": "0", "data": [{"acctLv": "2", "perm": "read_only,trade"}]},
            )
        return httpx.Response(200, json={"code": "0", "data": [{"ordId": "redeem-99"}]})

    okx_client = httpx.AsyncClient(
        base_url="https://www.okx.com",
        transport=httpx.MockTransport(okx_earn_handler),
    )
    okx_real = OkxAdapter(
        env=AccountEnvironment.DEMO,
        api_key="okx-k",
        api_secret="okx-s",  # noqa: S106
        passphrase="okx-p",  # noqa: S106
        http_client=okx_client,
    )
    try:
        earn_svc = EarnApiService()
        redeem_res, intent = await earn_svc.redeem_and_prepare_order_intent(
            okx_real,
            tenant_id="t1",
            user_id="u1",
            bot_id="b1",
            credential_id="c1",
            symbol="BTC/USDT",
            side=OrderSide.BUY,
            redeem_usdt=Decimal("500"),
            order_quantity=Decimal("0.005"),
            reference_price=Decimal("100000"),
            stop_loss_price=Decimal("95000"),
        )
        assert redeem_res.mode == "executed"
        assert redeem_res.order_ref == "redeem-99"

        shield = LynxShield(signing_secret="shield-signing-secret-at-least-32-bytes")
        policy = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("earn_backed_grid",))
        acct = AccountRiskSnapshot(
            current_equity_usdt=Decimal("100000"),
            peak_equity_usdt=Decimal("100000"),
            daily_start_equity_usdt=Decimal("100000"),
            daily_pnl_usdt=Decimal("0"),
        )
        eval_res = shield.evaluate(intent, policy=policy, account=acct)
        assert eval_res.token is not None

        exec_router = ExecutionRouter(shield=shield, shadow_engine=ShadowMatchingEngine())
        # 篡改令牌必被拦截
        with pytest.raises(RiskTokenVerificationError):
            bad_intent = replace(intent, quantity=Decimal("5"))
            await sor.execute_routed_order(
                execution_router=exec_router,
                intent=bad_intent,
                risk_token=eval_res.token,
                adapter=okx_venue,
            )

        # 合法令牌通过影子/真实路由执行
        shadow_intent = replace(intent, environment=AccountEnvironment.SHADOW)
        eval_shadow = shield.evaluate(shadow_intent, policy=policy, account=acct)
        assert eval_shadow.token is not None
        res = await sor.execute_routed_order(
            execution_router=exec_router,
            intent=shadow_intent,
            risk_token=eval_shadow.token,
            adapter=okx_venue,
        )
        assert res.status == OrderStatus.FILLED
    finally:
        await okx_real.close()
        await okx_client.aclose()

    # FeeOptimizer 测试
    opt = FeeOptimizer()
    fee_rep = opt.analyze(
        schedule=VenueFeeSchedule(
            exchange="binance",
            vip_tier="VIP0",
            maker_fee_bps=Decimal("2.0"),
            taker_fee_bps=Decimal("5.0"),
            platform_token_discount_active=False,
            thirty_day_volume_usdt=Decimal("600000"),
        ),
        fills=[
            FillFeeRecord("binance", False, Decimal("50000"), Decimal("25")),
            FillFeeRecord("binance", True, Decimal("10000"), Decimal("2")),
        ],
        account_equity_usdt=Decimal("1000"),
        high_fee_equity_threshold_pct=Decimal("1.5"),
    )
    assert fee_rep.recommend_maker_first is True
    assert fee_rep.platform_token_reminder is not None
    assert "BNB" in fee_rep.platform_token_reminder
    assert fee_rep.next_vip_tier == "VIP1"
    assert fee_rep.vip_progress_pct == Decimal("60.00")
    assert fee_rep.high_fee_alert is True


async def test_earn_api_graceful_downgrade_when_unsupported_or_no_permission() -> None:
    earn_svc = EarnApiService()

    def hl_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(200, json=[])

    hl_client = httpx.AsyncClient(
        base_url="https://api.hyperliquid-testnet.xyz",
        transport=httpx.MockTransport(hl_handler),
    )
    hl = HyperliquidAdapter(
        env=AccountEnvironment.TESTNET,
        api_key="0x1234567890abcdef1234567890abcdef12345678",
        api_secret="0xdeadbeef1234567890abcdef",  # noqa: S106
        http_client=hl_client,
    )
    try:
        res = await earn_svc.execute_earn_action(
            hl,
            action="subscribe",
            asset="USDT",
            amount=Decimal("1000"),
        )
        assert res.mode == "reminder_only"
        assert res.success is False
        assert "1000 USDT" in res.message
    finally:
        await hl.close()
        await hl_client.aclose()

    def okx_ro_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200, json={"code": "0", "data": [{"acctLv": "2", "perm": "read_only"}]}
        )

    okx_client = httpx.AsyncClient(
        base_url="https://www.okx.com",
        transport=httpx.MockTransport(okx_ro_handler),
    )
    okx_ro = OkxAdapter(
        env=AccountEnvironment.DEMO,
        api_key="okx-k",
        api_secret="okx-s",  # noqa: S106
        passphrase="okx-p",  # noqa: S106
        http_client=okx_client,
    )
    try:
        res_ro = await earn_svc.execute_earn_action(
            okx_ro,
            action="subscribe",
            asset="USDT",
            amount=Decimal("2000"),
        )
        assert res_ro.mode == "reminder_only"
        assert res_ro.estimated_annual_yield_usdt == Decimal("90.00")
    finally:
        await okx_ro.close()
        await okx_client.aclose()
