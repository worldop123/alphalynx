"""私有账户 WebSocket 数据流管理：每绑定 Key 独立长连接、手动操作同步与 REST 校对。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from alphalynx_shared.crypto.envelope import (
    EncryptedEnvelope,
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.enums import AccountEnvironment, ExchangeId
from alphalynx_shared.logging import bind_log_context, get_logger
from alphalynx_shared.types import to_utc_ms, utc_now

from alphalynx_engine.exchange_adapters.base import ExchangeAdapter
from alphalynx_engine.exchange_adapters.ccxt_adapter import CCXTExchangeAdapter
from alphalynx_engine.exchange_adapters.models import NormalizedOrder
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker, channel_for_user

logger = get_logger(__name__)

AdapterFactory = Callable[[ExchangeId, AccountEnvironment, ExchangeSecretPayload], ExchangeAdapter]


def _default_adapter_factory(
    exchange_id: ExchangeId,
    environment: AccountEnvironment,
    payload: ExchangeSecretPayload,
) -> ExchangeAdapter:
    return CCXTExchangeAdapter(
        exchange_id=exchange_id,
        environment=environment,
        credentials=payload,
    )


@dataclass(slots=True)
class CredentialStreamSpec:
    """单个绑定 API Key 的私有流启动参数。"""

    credential_id: str
    tenant_id: str
    user_id: str
    exchange: ExchangeId
    environment: AccountEnvironment
    encrypted_envelope: EncryptedEnvelope
    engine_client_order_ids: set[str] = field(default_factory=set)


class PrivateKeyStreamWorker:
    """单个 API Key 的专属私有数据流执行器（实盘与模拟盘均维持独立长连接）。"""

    def __init__(
        self,
        *,
        spec: CredentialStreamSpec,
        cipher: EnvelopeCipher,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
        adapter_factory: AdapterFactory | None = None,
        reconcile_interval_seconds: float = 60.0,
    ) -> None:
        self._spec = spec
        self._cipher = cipher
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._adapter_factory = adapter_factory or _default_adapter_factory
        self._reconcile_interval = reconcile_interval_seconds
        self._adapter: ExchangeAdapter | None = None

    def register_engine_order_id(self, client_order_id: str) -> None:
        """登记平台机器人发起的 client_order_id，用于区分交易所 App 手动操作。"""
        self._spec.engine_client_order_ids.add(client_order_id)

    def is_manual_order(self, order: NormalizedOrder) -> bool:
        """判断订单是否来自用户在交易所 App/网页端的手动操作。"""
        if not order.client_order_id:
            return True
        return order.client_order_id not in self._spec.engine_client_order_ids

    async def _ensure_adapter(self) -> ExchangeAdapter:
        if self._adapter is not None:
            return self._adapter
        aad = build_credential_aad(
            tenant_id=self._spec.tenant_id,
            user_id=self._spec.user_id,
            credential_id=self._spec.credential_id,
        )
        # 仅在内存短暂解密构造适配器，绝不落盘或记录日志
        secret_payload = await self._cipher.decrypt_secret(self._spec.encrypted_envelope, aad=aad)
        self._adapter = self._adapter_factory(
            self._spec.exchange,
            self._spec.environment,
            secret_payload,
        )
        return self._adapter

    async def _publish_user_event(
        self,
        *,
        event_type: str,
        event_ts_ms: int,
        payload: object,
    ) -> None:
        env = await self._seq_tracker.build_envelope(
            channel=channel_for_user(self._spec.user_id),
            event_type=event_type,
            environment=self._spec.environment,
            event_ts_ms=event_ts_ms,
            payload=payload,
        )
        await self._bus.publish(env)

    async def publish_initial_snapshot(self) -> None:
        """建立私有流时先通过 REST 拉取余额、持仓、挂单初始快照。"""
        adapter = await self._ensure_adapter()
        balances, positions, open_orders = await asyncio.gather(
            adapter.fetch_balances(),
            adapter.fetch_positions(),
            adapter.fetch_open_orders(),
        )
        now_ms = to_utc_ms(utc_now())

        await self._publish_user_event(
            event_type="balance_snapshot",
            event_ts_ms=now_ms,
            payload={
                "credential_id": self._spec.credential_id,
                "exchange": self._spec.exchange.value,
                "balances": balances,
            },
        )
        await self._publish_user_event(
            event_type="position_snapshot",
            event_ts_ms=now_ms,
            payload={
                "credential_id": self._spec.credential_id,
                "exchange": self._spec.exchange.value,
                "positions": positions,
            },
        )
        await self._publish_orders_with_manual_detection(open_orders, is_snapshot=True)

    async def _publish_orders_with_manual_detection(
        self,
        orders: list[NormalizedOrder],
        *,
        is_snapshot: bool = False,
    ) -> None:
        for order in orders:
            manual = self.is_manual_order(order)
            event_type = (
                "manual_order_sync"
                if manual and not is_snapshot
                else ("order_snapshot" if is_snapshot else "order_update")
            )
            await self._publish_user_event(
                event_type=event_type,
                event_ts_ms=order.event_ts_ms or to_utc_ms(utc_now()),
                payload={
                    "credential_id": self._spec.credential_id,
                    "is_manual_sync": manual,
                    "order": order,
                },
            )

    async def poll_ws_orders_once(self) -> int:
        """消费一帧私有 WS 订单流并实时识别用户手动操作。"""
        adapter = await self._ensure_adapter()
        orders = await adapter.watch_orders()
        await self._publish_orders_with_manual_detection(orders, is_snapshot=False)
        return len(orders)

    async def poll_ws_balances_once(self) -> int:
        """消费一帧私有 WS 资产余额变化流。"""
        adapter = await self._ensure_adapter()
        balances = await adapter.watch_balances()
        await self._publish_user_event(
            event_type="balance_update",
            event_ts_ms=to_utc_ms(utc_now()),
            payload={
                "credential_id": self._spec.credential_id,
                "exchange": self._spec.exchange.value,
                "balances": balances,
            },
        )
        return len(balances)

    async def poll_ws_positions_once(self) -> int:
        """消费一帧私有 WS 持仓变化流。"""
        adapter = await self._ensure_adapter()
        positions = await adapter.watch_positions()
        await self._publish_user_event(
            event_type="position_update",
            event_ts_ms=to_utc_ms(utc_now()),
            payload={
                "credential_id": self._spec.credential_id,
                "exchange": self._spec.exchange.value,
                "positions": positions,
            },
        )
        return len(positions)

    async def reconcile_once(self, *, since_ms: int | None = None) -> None:
        """低频定时 REST 校对，防止 WS 极端丢包导致账本状态漂移。"""
        adapter = await self._ensure_adapter()
        balances, positions, recent_orders = await asyncio.gather(
            adapter.fetch_balances(),
            adapter.fetch_positions(),
            adapter.fetch_recent_trades(since_ms=since_ms),
        )
        now_ms = to_utc_ms(utc_now())
        await self._publish_user_event(
            event_type="balance_reconciled",
            event_ts_ms=now_ms,
            payload={"credential_id": self._spec.credential_id, "balances": balances},
        )
        await self._publish_user_event(
            event_type="position_reconciled",
            event_ts_ms=now_ms,
            payload={"credential_id": self._spec.credential_id, "positions": positions},
        )
        await self._publish_orders_with_manual_detection(recent_orders, is_snapshot=False)

    async def run(self, stop_event: asyncio.Event) -> None:
        """启动并持续维持单个绑定 Key 的私有 WS 长连接与定时校对。"""
        with bind_log_context(user_id=self._spec.user_id):
            await self.publish_initial_snapshot()
            logger.info(
                "private_stream_started",
                credential_id=self._spec.credential_id,
                exchange=self._spec.exchange.value,
                environment=self._spec.environment.value,
            )

            async def _ws_loop(name: str, step: Callable[[], Awaitable[int]]) -> None:
                attempt = 0
                while not stop_event.is_set():
                    try:
                        await step()
                        attempt = 0
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        attempt += 1
                        delay = min(15.0, 0.5 * (2 ** min(attempt - 1, 5)))
                        logger.warning(
                            "private_ws_stream_reconnecting",
                            stream=name,
                            credential_id=self._spec.credential_id,
                            attempt=attempt,
                            error_type=type(exc).__name__,
                        )
                        await asyncio.sleep(delay)

            async def _reconcile_loop() -> None:
                while not stop_event.is_set():
                    await asyncio.sleep(self._reconcile_interval)
                    if stop_event.is_set():
                        break
                    try:
                        await self.reconcile_once()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "private_rest_reconcile_failed",
                            credential_id=self._spec.credential_id,
                            error_type=type(exc).__name__,
                        )

            try:
                await asyncio.gather(
                    _ws_loop("orders", self.poll_ws_orders_once),
                    _ws_loop("balances", self.poll_ws_balances_once),
                    _ws_loop("positions", self.poll_ws_positions_once),
                    _reconcile_loop(),
                )
            finally:
                if self._adapter is not None:
                    await self._adapter.close()


class PrivateStreamManager:
    """多租户私有流调度器：确保每个已绑定的实盘/模拟盘 API Key 各自独立运行。"""

    def __init__(
        self,
        *,
        cipher: EnvelopeCipher,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
        adapter_factory: AdapterFactory | None = None,
    ) -> None:
        self._cipher = cipher
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._adapter_factory = adapter_factory
        self._workers: dict[
            str, tuple[PrivateKeyStreamWorker, asyncio.Event, asyncio.Task[None]]
        ] = {}

    @property
    def active_credential_ids(self) -> tuple[str, ...]:
        return tuple(self._workers.keys())

    async def start_stream(self, spec: CredentialStreamSpec) -> None:
        """为指定 API Key 启动私有流（若已运行则幂等跳过）。"""
        if spec.credential_id in self._workers:
            return
        stop_event = asyncio.Event()
        worker = PrivateKeyStreamWorker(
            spec=spec,
            cipher=self._cipher,
            bus=self._bus,
            seq_tracker=self._seq_tracker,
            adapter_factory=self._adapter_factory,
        )
        task = asyncio.create_task(
            worker.run(stop_event),
            name=f"private-stream-{spec.credential_id}",
        )
        self._workers[spec.credential_id] = (worker, stop_event, task)

    async def stop_stream(self, credential_id: str) -> None:
        """优雅停止指定 API Key 的私有流。"""
        entry = self._workers.pop(credential_id, None)
        if entry is None:
            return
        _worker, stop_event, task = entry
        stop_event.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def stop_all(self) -> None:
        """停机清理全部私有流任务。"""
        for cred_id in list(self._workers.keys()):
            await self.stop_stream(cred_id)
