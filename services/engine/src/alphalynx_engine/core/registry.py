"""策略自动发现注册中心：自动扫描并暴露策略清单与 Pydantic JSON Schema。"""

import importlib
import inspect
import pkgutil
from collections.abc import Callable
from typing import Any

from alphalynx_shared.enums import TradingMode
from alphalynx_shared.exceptions import NotFoundError

from alphalynx_engine.core.strategy import BaseStrategy


class StrategyRegistry:
    """线程/协程安全的策略插件注册表（支持装饰器与模块自动扫描）。"""

    def __init__(self) -> None:
        self._strategies: dict[str, type[BaseStrategy[Any]]] = {}

    def register(self, cls: type[BaseStrategy[Any]]) -> type[BaseStrategy[Any]]:
        """注册单个继承自 BaseStrategy 且声明 metadata 的策略类。"""
        if not issubclass(cls, BaseStrategy) or cls is BaseStrategy:
            raise TypeError(f"{cls.__name__} 必须继承 BaseStrategy")
        key = cls.metadata.key.strip()
        if not key:
            raise ValueError(f"{cls.__name__}.metadata.key 不能为空")
        self._strategies[key] = cls
        return cls

    def auto_discover(self, *package_names: str) -> list[str]:
        """自动扫描指定包及子模块中的所有 BaseStrategy 具体实现并完成注册。"""
        discovered: list[str] = []
        targets = package_names or ("alphalynx_engine.core.builtin_strategies",)
        for pkg_name in targets:
            mod = importlib.import_module(pkg_name)
            modules = [mod]
            if hasattr(mod, "__path__"):
                for mod_info in pkgutil.walk_packages(mod.__path__, prefix=f"{pkg_name}."):
                    modules.append(importlib.import_module(mod_info.name))

            for module in modules:
                for _, obj in inspect.getmembers(module, inspect.isclass):
                    if (
                        issubclass(obj, BaseStrategy)
                        and obj is not BaseStrategy
                        and not inspect.isabstract(obj)
                        and hasattr(obj, "metadata")
                    ):
                        self.register(obj)
                        discovered.append(obj.metadata.key)
        return sorted(set(discovered))

    def get_strategy_class(self, key: str) -> type[BaseStrategy[Any]]:
        cls = self._strategies.get(key)
        if cls is None:
            raise NotFoundError(f"未注册的策略标识: {key}")
        return cls

    def instantiate(self, key: str, params: dict[str, Any] | None = None) -> BaseStrategy[Any]:
        cls = self.get_strategy_class(key)
        return cls(params)

    def get_strategy_schema(self, key: str) -> dict[str, Any]:
        """返回指定策略的元数据与前端表单自动生成用 Pydantic JSON Schema。"""
        cls = self.get_strategy_class(key)
        return {
            **cls.metadata.to_dict(),
            "params_schema": cls.params_model.model_json_schema(),
            "default_params": cls.params_model().model_dump(mode="json"),
        }

    def list_strategies(self) -> list[dict[str, Any]]:
        """返回已注册策略清单及各自参数 Schema。"""
        return [self.get_strategy_schema(key) for key in sorted(self._strategies.keys())]

    def list_for_trading_mode(self, mode: TradingMode | str) -> list[str]:
        """返回允许在指定交易模式下运行的策略标识列表。"""
        target = mode if isinstance(mode, TradingMode) else TradingMode(mode.lower())
        return sorted(
            key
            for key, cls in self._strategies.items()
            if target in cls.metadata.allowed_trading_modes
        )


_DEFAULT_REGISTRY: StrategyRegistry | None = None


def get_strategy_registry() -> StrategyRegistry:
    """获取进程共享且已完成自动扫描的策略注册中心实例。"""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        reg = StrategyRegistry()
        reg.auto_discover(
            "alphalynx_engine.core.builtin_strategies",
            "alphalynx_engine.strategies",
        )
        _DEFAULT_REGISTRY = reg
    return _DEFAULT_REGISTRY


def register_strategy(
    cls: type[BaseStrategy[Any]],
) -> type[BaseStrategy[Any]]:
    """便捷策略注册装饰器。"""
    return get_strategy_registry().register(cls)


def list_registered_strategies() -> list[dict[str, Any]]:
    return get_strategy_registry().list_strategies()


def _noop_decorator() -> Callable[[type[BaseStrategy[Any]]], type[BaseStrategy[Any]]]:
    return register_strategy
