"""交易所官方 live / demo / testnet REST、WS 地址与请求头路由表（依据 docs/exchanges.md）。"""

from dataclasses import dataclass, field

from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.exceptions import ValidationError


@dataclass(slots=True, frozen=True)
class ExchangeEndpointSpec:
    """单个交易所业务线在特定环境下的 REST/WS 与强制请求头配置。"""

    exchange: str
    env: AccountEnvironment
    business_line: str
    rest_url: str
    public_ws_url: str
    private_ws_url: str | None = None
    business_ws_url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


# 与 docs/exchanges.md 严格一一对应
EXCHANGE_ENDPOINTS: dict[tuple[str, AccountEnvironment, str], ExchangeEndpointSpec] = {
    # --- OKX (API v5 统一账户) ---
    ("okx", AccountEnvironment.LIVE, "default"): ExchangeEndpointSpec(
        exchange="okx",
        env=AccountEnvironment.LIVE,
        business_line="default",
        rest_url="https://www.okx.com",
        public_ws_url="wss://ws.okx.com/ws/v5/public",
        private_ws_url="wss://ws.okx.com/ws/v5/private",
        business_ws_url="wss://ws.okx.com/ws/v5/business",
    ),
    ("okx", AccountEnvironment.DEMO, "default"): ExchangeEndpointSpec(
        exchange="okx",
        env=AccountEnvironment.DEMO,
        business_line="default",
        rest_url="https://www.okx.com",
        public_ws_url="wss://wspap.okx.com/ws/v5/public",
        private_ws_url="wss://wspap.okx.com/ws/v5/private",
        business_ws_url="wss://wspap.okx.com/ws/v5/business",
        headers={"x-simulated-trading": "1"},
    ),
    # --- Binance Spot (/api) ---
    ("binance", AccountEnvironment.LIVE, "spot"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.LIVE,
        business_line="spot",
        rest_url="https://api.binance.com",
        public_ws_url="wss://stream.binance.com:9443",
        private_ws_url="wss://stream.binance.com:9443",
    ),
    ("binance", AccountEnvironment.DEMO, "spot"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.DEMO,
        business_line="spot",
        rest_url="https://demo-api.binance.com",
        public_ws_url="wss://demo-stream.binance.com",
        private_ws_url="wss://demo-stream.binance.com",
    ),
    ("binance", AccountEnvironment.TESTNET, "spot"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.TESTNET,
        business_line="spot",
        rest_url="https://testnet.binance.vision",
        public_ws_url="wss://stream.testnet.vision",
        private_ws_url="wss://stream.testnet.vision",
    ),
    # --- Binance USD-M Futures (/fapi) ---
    ("binance", AccountEnvironment.LIVE, "usdm"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.LIVE,
        business_line="usdm",
        rest_url="https://fapi.binance.com",
        public_ws_url="wss://fstream.binance.com",
        private_ws_url="wss://fstream.binance.com",
    ),
    ("binance", AccountEnvironment.DEMO, "usdm"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.DEMO,
        business_line="usdm",
        rest_url="https://demo-fapi.binance.com",
        public_ws_url="wss://demo-fstream.binance.com",
        private_ws_url="wss://demo-fstream.binance.com",
    ),
    ("binance", AccountEnvironment.TESTNET, "usdm"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.TESTNET,
        business_line="usdm",
        rest_url="https://testnet.binancefuture.com",
        public_ws_url="wss://fstream.binancefuture.com",
        private_ws_url="wss://fstream.binancefuture.com",
    ),
    # --- Binance COIN-M Futures (/dapi) ---
    ("binance", AccountEnvironment.LIVE, "coinm"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.LIVE,
        business_line="coinm",
        rest_url="https://dapi.binance.com",
        public_ws_url="wss://dstream.binance.com",
        private_ws_url="wss://dstream.binance.com",
    ),
    ("binance", AccountEnvironment.DEMO, "coinm"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.DEMO,
        business_line="coinm",
        rest_url="https://demo-dapi.binance.com",
        public_ws_url="wss://demo-dstream.binance.com",
        private_ws_url="wss://demo-dstream.binance.com",
    ),
    ("binance", AccountEnvironment.TESTNET, "coinm"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.TESTNET,
        business_line="coinm",
        rest_url="https://testnet.binancefuture.com",
        public_ws_url="wss://dstream.binancefuture.com",
        private_ws_url="wss://dstream.binancefuture.com",
    ),
    # --- Binance European Options (/eapi) ---
    ("binance", AccountEnvironment.LIVE, "eapi"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.LIVE,
        business_line="eapi",
        rest_url="https://eapi.binance.com",
        public_ws_url="wss://nbstream.binance.com/eoptions",
        private_ws_url="wss://nbstream.binance.com/eoptions",
    ),
    ("binance", AccountEnvironment.DEMO, "eapi"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.DEMO,
        business_line="eapi",
        rest_url="https://testnet.binancefuture.com",
        public_ws_url="wss://fstream.binancefuture.com",
        private_ws_url="wss://fstream.binancefuture.com",
    ),
    ("binance", AccountEnvironment.TESTNET, "eapi"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.TESTNET,
        business_line="eapi",
        rest_url="https://testnet.binancefuture.com",
        public_ws_url="wss://fstream.binancefuture.com",
        private_ws_url="wss://fstream.binancefuture.com",
    ),
    # --- Binance Portfolio Margin (/papi) ---
    ("binance", AccountEnvironment.LIVE, "papi"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.LIVE,
        business_line="papi",
        rest_url="https://papi.binance.com",
        public_ws_url="wss://fstream.binance.com/pm",
        private_ws_url="wss://fstream.binance.com/pm",
    ),
    ("binance", AccountEnvironment.DEMO, "papi"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.DEMO,
        business_line="papi",
        rest_url="https://testnet.binancefuture.com",
        public_ws_url="wss://fstream.binancefuture.com",
        private_ws_url="wss://fstream.binancefuture.com",
    ),
    ("binance", AccountEnvironment.TESTNET, "papi"): ExchangeEndpointSpec(
        exchange="binance",
        env=AccountEnvironment.TESTNET,
        business_line="papi",
        rest_url="https://testnet.binancefuture.com",
        public_ws_url="wss://fstream.binancefuture.com",
        private_ws_url="wss://fstream.binancefuture.com",
    ),
    # --- Bybit (V5 UTA) ---
    ("bybit", AccountEnvironment.LIVE, "default"): ExchangeEndpointSpec(
        exchange="bybit",
        env=AccountEnvironment.LIVE,
        business_line="default",
        rest_url="https://api.bybit.com",
        public_ws_url="wss://stream.bybit.com/v5/public/linear",
        private_ws_url="wss://stream.bybit.com/v5/private",
    ),
    ("bybit", AccountEnvironment.DEMO, "default"): ExchangeEndpointSpec(
        exchange="bybit",
        env=AccountEnvironment.DEMO,
        business_line="default",
        rest_url="https://api-demo.bybit.com",
        public_ws_url="wss://stream.bybit.com/v5/public/linear",
        private_ws_url="wss://stream-demo.bybit.com/v5/private",
    ),
    ("bybit", AccountEnvironment.TESTNET, "default"): ExchangeEndpointSpec(
        exchange="bybit",
        env=AccountEnvironment.TESTNET,
        business_line="default",
        rest_url="https://api-testnet.bybit.com",
        public_ws_url="wss://stream-testnet.bybit.com/v5/public/linear",
        private_ws_url="wss://stream-testnet.bybit.com/v5/private",
    ),
    # --- Bitget (API v2) ---
    ("bitget", AccountEnvironment.LIVE, "default"): ExchangeEndpointSpec(
        exchange="bitget",
        env=AccountEnvironment.LIVE,
        business_line="default",
        rest_url="https://api.bitget.com",
        public_ws_url="wss://ws.bitget.com/v2/ws/public",
        private_ws_url="wss://ws.bitget.com/v2/ws/private",
    ),
    ("bitget", AccountEnvironment.DEMO, "default"): ExchangeEndpointSpec(
        exchange="bitget",
        env=AccountEnvironment.DEMO,
        business_line="default",
        rest_url="https://api.bitget.com",
        public_ws_url="wss://wspap.bitget.com/v2/ws/public",
        private_ws_url="wss://wspap.bitget.com/v2/ws/private",
        headers={"paptrading": "1"},
    ),
    # --- Deribit (API v2) ---
    ("deribit", AccountEnvironment.LIVE, "default"): ExchangeEndpointSpec(
        exchange="deribit",
        env=AccountEnvironment.LIVE,
        business_line="default",
        rest_url="https://www.deribit.com/api/v2",
        public_ws_url="wss://www.deribit.com/ws/api/v2",
        private_ws_url="wss://www.deribit.com/ws/api/v2",
    ),
    ("deribit", AccountEnvironment.TESTNET, "default"): ExchangeEndpointSpec(
        exchange="deribit",
        env=AccountEnvironment.TESTNET,
        business_line="default",
        rest_url="https://test.deribit.com/api/v2",
        public_ws_url="wss://test.deribit.com/ws/api/v2",
        private_ws_url="wss://test.deribit.com/ws/api/v2",
    ),
    # --- Gate.io (API v4) ---
    ("gate", AccountEnvironment.LIVE, "default"): ExchangeEndpointSpec(
        exchange="gate",
        env=AccountEnvironment.LIVE,
        business_line="default",
        rest_url="https://api.gateio.ws/api/v4",
        public_ws_url="wss://api.gateio.ws/ws/v4/",
        private_ws_url="wss://api.gateio.ws/ws/v4/",
    ),
    ("gate", AccountEnvironment.TESTNET, "default"): ExchangeEndpointSpec(
        exchange="gate",
        env=AccountEnvironment.TESTNET,
        business_line="default",
        rest_url="https://fx-api-testnet.gateio.ws/api/v4",
        public_ws_url="wss://fx-ws-testnet.gateio.ws/v4/ws/usdt",
        private_ws_url="wss://fx-ws-testnet.gateio.ws/v4/ws/usdt",
    ),
    # --- Hyperliquid (链上永续 DEX) ---
    ("hyperliquid", AccountEnvironment.LIVE, "default"): ExchangeEndpointSpec(
        exchange="hyperliquid",
        env=AccountEnvironment.LIVE,
        business_line="default",
        rest_url="https://api.hyperliquid.xyz",
        public_ws_url="wss://api.hyperliquid.xyz/ws",
        private_ws_url="wss://api.hyperliquid.xyz/ws",
    ),
    ("hyperliquid", AccountEnvironment.TESTNET, "default"): ExchangeEndpointSpec(
        exchange="hyperliquid",
        env=AccountEnvironment.TESTNET,
        business_line="default",
        rest_url="https://api.hyperliquid-testnet.xyz",
        public_ws_url="wss://api.hyperliquid-testnet.xyz/ws",
        private_ws_url="wss://api.hyperliquid-testnet.xyz/ws",
    ),
}


def resolve_endpoints(
    exchange: str,
    env: AccountEnvironment | str,
    *,
    business_line: str = "default",
) -> ExchangeEndpointSpec:
    """根据交易所、环境与业务线解析官方 REST / WebSocket 地址及必传请求头。"""
    norm_ex = exchange.strip().lower()
    norm_env = (
        env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.strip().lower())
    )
    norm_line = business_line.strip().lower()

    if norm_ex == "binance" and norm_line == "default":
        norm_line = "spot"

    spec = EXCHANGE_ENDPOINTS.get((norm_ex, norm_env, norm_line))
    if spec is None:
        raise ValidationError(
            f"交易所 {norm_ex} 未配置环境 {norm_env.value} (line={norm_line}) 的官方端点"
        )
    return spec
