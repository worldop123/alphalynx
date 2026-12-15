"""交易所能力注册表（第一批 OKX/Binance，预留 Bybit/Bitget/Gate 等扩展）。"""

from dataclasses import dataclass

from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType


@dataclass(frozen=True, slots=True)
class ExchangeCapability:
    """单个交易所支持的环境、品种与 CCXT 类名定义。"""

    exchange_id: ExchangeId
    ccxt_id: str
    is_tier1: bool
    supports_passphrase: bool
    supported_markets: tuple[MarketType, ...]
    supported_environments: tuple[AccountEnvironment, ...]
    supports_stp: bool  # 是否支持交易所原生防自成交（Self-Trade Prevention）


EXCHANGE_CAPABILITIES: dict[ExchangeId, ExchangeCapability] = {
    ExchangeId.OKX: ExchangeCapability(
        exchange_id=ExchangeId.OKX,
        ccxt_id="okx",
        is_tier1=True,
        supports_passphrase=True,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
            MarketType.DELIVERY,
            MarketType.OPTION,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.DEMO,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.BINANCE: ExchangeCapability(
        exchange_id=ExchangeId.BINANCE,
        ccxt_id="binance",
        is_tier1=True,
        supports_passphrase=False,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
            MarketType.DELIVERY,
            MarketType.OPTION,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.TESTNET,
            AccountEnvironment.DEMO,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.BYBIT: ExchangeCapability(
        exchange_id=ExchangeId.BYBIT,
        ccxt_id="bybit",
        is_tier1=False,
        supports_passphrase=False,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
            MarketType.DELIVERY,
            MarketType.OPTION,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.DEMO,
            AccountEnvironment.TESTNET,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.BITGET: ExchangeCapability(
        exchange_id=ExchangeId.BITGET,
        ccxt_id="bitget",
        is_tier1=False,
        supports_passphrase=True,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.DEMO,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.GATE: ExchangeCapability(
        exchange_id=ExchangeId.GATE,
        ccxt_id="gate",
        is_tier1=False,
        supports_passphrase=False,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
            MarketType.DELIVERY,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.TESTNET,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.HTX: ExchangeCapability(
        exchange_id=ExchangeId.HTX,
        ccxt_id="htx",
        is_tier1=False,
        supports_passphrase=False,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.TESTNET,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=False,
    ),
    ExchangeId.KUCOIN: ExchangeCapability(
        exchange_id=ExchangeId.KUCOIN,
        ccxt_id="kucoin",
        is_tier1=False,
        supports_passphrase=True,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.TESTNET,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.DERIBIT: ExchangeCapability(
        exchange_id=ExchangeId.DERIBIT,
        ccxt_id="deribit",
        is_tier1=False,
        supports_passphrase=False,
        supported_markets=(
            MarketType.LINEAR_PERP,
            MarketType.INVERSE_PERP,
            MarketType.DELIVERY,
            MarketType.OPTION,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.TESTNET,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=True,
    ),
    ExchangeId.HYPERLIQUID: ExchangeCapability(
        exchange_id=ExchangeId.HYPERLIQUID,
        ccxt_id="hyperliquid",
        is_tier1=False,
        supports_passphrase=False,
        supported_markets=(
            MarketType.SPOT,
            MarketType.LINEAR_PERP,
        ),
        supported_environments=(
            AccountEnvironment.LIVE,
            AccountEnvironment.TESTNET,
            AccountEnvironment.SHADOW,
        ),
        supports_stp=False,
    ),
}


def get_exchange_capability(exchange_id: ExchangeId) -> ExchangeCapability:
    """获取指定交易所的能力注册配置。"""
    cap = EXCHANGE_CAPABILITIES.get(exchange_id)
    if cap is None:
        raise ValueError(f"尚未支持的交易所: {exchange_id}")
    return cap
