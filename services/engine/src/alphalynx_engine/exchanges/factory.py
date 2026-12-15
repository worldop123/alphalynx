"""交易所适配器工厂与插件注册机制。

新增交易所只需定义一个继承 ExchangeAdapter 的类并用 @register_exchange_adapter 装饰即可接入。
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.exceptions import ValidationError

from alphalynx_engine.exchanges.base import ExchangeAdapter
from alphalynx_engine.exchanges.binance import BinanceAdapter
from alphalynx_engine.exchanges.bitget import BitgetAdapter
from alphalynx_engine.exchanges.bybit import BybitAdapter
from alphalynx_engine.exchanges.ccxt_adapter import CcxtAdapter
from alphalynx_engine.exchanges.deribit import DeribitAdapter
from alphalynx_engine.exchanges.gate import GateAdapter
from alphalynx_engine.exchanges.hyperliquid import HyperliquidAdapter
from alphalynx_engine.exchanges.okx import OkxAdapter

if TYPE_CHECKING:
    from alphalynx_shared.db.models import ExchangeAccount

    from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor


_ADAPTER_REGISTRY: dict[str, type[ExchangeAdapter]] = {}

# 默认通过 CCXT 通用适配器开箱即用的扩展交易所列表
_DEFAULT_CCXT_EXCHANGES = (
    "htx",
    "kucoin",
)


def register_exchange_adapter(
    *exchange_names: str,
) -> Callable[[type[ExchangeAdapter]], type[ExchangeAdapter]]:
    """插件注册装饰器：将交易所标识绑定到对应的 ExchangeAdapter 实现类。"""

    def _decorator(cls: type[ExchangeAdapter]) -> type[ExchangeAdapter]:
        if not issubclass(cls, ExchangeAdapter):
            raise TypeError(f"{cls.__name__} 必须继承 ExchangeAdapter")
        for name in exchange_names:
            norm = name.strip().lower()
            if not norm:
                raise ValueError("注册交易所名称不能为空")
            _ADAPTER_REGISTRY[norm] = cls
        return cls

    return _decorator


register_exchange_adapter("okx")(OkxAdapter)
register_exchange_adapter("binance")(BinanceAdapter)
register_exchange_adapter("bybit")(BybitAdapter)
register_exchange_adapter("bitget")(BitgetAdapter)
register_exchange_adapter("gate")(GateAdapter)
register_exchange_adapter("deribit")(DeribitAdapter)
register_exchange_adapter("hyperliquid")(HyperliquidAdapter)
register_exchange_adapter(*_DEFAULT_CCXT_EXCHANGES)(CcxtAdapter)


class ExchangeAdapterFactory:
    """交易所适配器统一构建工厂。"""

    @staticmethod
    def list_registered_exchanges() -> tuple[str, ...]:
        """返回当前已注册的全部交易所名称列表。"""
        return tuple(sorted(_ADAPTER_REGISTRY.keys()))

    @staticmethod
    def get_adapter_class(exchange: str) -> type[ExchangeAdapter]:
        """按交易所标识查找已注册的适配器类。"""
        norm = exchange.strip().lower()
        adapter_cls = _ADAPTER_REGISTRY.get(norm)
        if adapter_cls is None:
            raise ValidationError(f"尚未注册交易所适配器: {norm}")
        return adapter_cls

    @classmethod
    def create(
        cls,
        exchange: str,
        *,
        env: AccountEnvironment | str = AccountEnvironment.DEMO,
        api_key: str | None = None,
        api_secret: str | None = None,
        passphrase: str | None = None,
        **kwargs: Any,
    ) -> ExchangeAdapter:
        """创建指定交易所与运行环境的适配器实例。"""
        norm = exchange.strip().lower()
        adapter_cls = cls.get_adapter_class(norm)

        init_kwargs: dict[str, Any] = {
            "env": env,
            "api_key": api_key,
            "api_secret": api_secret,
            **kwargs,
        }
        if passphrase is not None:
            init_kwargs["passphrase"] = passphrase
        if adapter_cls is CcxtAdapter:
            init_kwargs["exchange"] = norm

        return adapter_cls(**init_kwargs)

    @classmethod
    async def from_encrypted_account(
        cls,
        account: "ExchangeAccount",
        *,
        decryptor: "EngineAccountDecryptor",
        trace_id: str = "",
        bot_id: str | None = None,
        **kwargs: Any,
    ) -> ExchangeAdapter:
        """由 engine 专属解密器解封 ExchangeAccount 凭证并构造可交易适配器。"""
        secret_payload = await decryptor.decrypt_account(account)
        return cls.create(
            account.exchange,
            env=account.env,
            api_key=secret_payload.api_key,
            api_secret=secret_payload.api_secret,
            passphrase=secret_payload.passphrase,
            trace_id=trace_id,
            user_id=str(account.user_id),
            bot_id=bot_id,
            **kwargs,
        )
