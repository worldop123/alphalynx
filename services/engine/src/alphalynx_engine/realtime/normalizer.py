"""全链路实时数据标准化层与账户状态 Redis 快照存储。

所有交易所的公共行情与私有账户事件均标准化为统一模型：
(type, exchange, env, account_id, symbol, payload, exchange_ts, recv_ts, seq)
并同步维护账户余额/持仓/挂单 Redis 最新快照，支撑首屏加载与断档恢复。
"""

import json
from typing import Any

from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import to_utc_ms, utc_now
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import (
    ChannelSequenceTracker,
    RealtimeEnvelope,
    serialize_decimal_payload,
)


def account_snapshot_key(account_id: str, section: str) -> str:
    """生成账户状态快照 Redis Key（balances / positions / open_orders / pnl）。"""
    return f"account:snapshot:{account_id}:{section}"


def channel_snapshot_key(channel: str) -> str:
    """生成通用频道最新快照 Redis Key（用于全频道首屏恢复）。"""
    return f"realtime:snapshot:{channel}"


class StandardRealtimeEvent(BaseModel):
    """全平台统一实时事件格式（公共与私有流共享）。"""

    type: str = Field(min_length=1)
    exchange: str = Field(min_length=1)
    env: str = Field(min_length=1)
    account_id: str | None = None
    symbol: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    exchange_ts: int = Field(ge=0)
    recv_ts: int = Field(ge=0)
    seq: int = Field(ge=1)
    channel: str = Field(min_length=1)
    user_id: str | None = None
    bot_id: str | None = None
    is_simulated: bool = False


class AccountStateSnapshotStore:
    """账户最新状态快照管理（余额、持仓、挂单、实时盈亏），存储于 Redis。"""

    def __init__(self, redis_client: Redis, *, ttl_seconds: int = 86400) -> None:
        self._redis = redis_client
        self._ttl = ttl_seconds

    async def set_section(
        self,
        account_id: str,
        section: str,
        data: Any,
        *,
        seq: int | None = None,
        exchange_ts: int | None = None,
    ) -> dict[str, Any]:
        """更新账户某一状态分区（balances / positions / open_orders / pnl）。"""
        now_ms = to_utc_ms(utc_now())
        doc: dict[str, Any] = {
            "account_id": account_id,
            "section": section,
            "seq": seq or 0,
            "exchange_ts": exchange_ts or now_ms,
            "updated_at_ms": now_ms,
            "data": serialize_decimal_payload(data),
        }
        await self._redis.set(
            account_snapshot_key(account_id, section),
            json.dumps(doc, separators=(",", ":")),
            ex=self._ttl,
        )
        return doc

    async def get_section(self, account_id: str, section: str) -> dict[str, Any] | None:
        raw = await self._redis.get(account_snapshot_key(account_id, section))
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None

    async def get_full_account_snapshot(self, account_id: str) -> dict[str, Any]:
        """一次性聚合获取账户余额、持仓、挂单、盈亏全量快照。"""
        balances = await self.get_section(account_id, "balances")
        positions = await self.get_section(account_id, "positions")
        open_orders = await self.get_section(account_id, "open_orders")
        pnl = await self.get_section(account_id, "pnl")
        return {
            "account_id": account_id,
            "balances": balances.get("data") if balances else [],
            "positions": positions.get("data") if positions else [],
            "open_orders": open_orders.get("data") if open_orders else [],
            "pnl": pnl.get("data") if pnl else None,
        }

    async def set_channel_snapshot(
        self,
        channel: str,
        *,
        seq: int,
        payload: Any,
        ts_ms: int | None = None,
    ) -> None:
        """同步维护按 Centrifugo 频道索引的最新快照（供断档恢复与首屏直读）。"""
        doc = {
            "channel": channel,
            "seq": seq,
            "ts_ms": ts_ms or to_utc_ms(utc_now()),
            "data": serialize_decimal_payload(payload),
        }
        await self._redis.set(
            channel_snapshot_key(channel),
            json.dumps(doc, separators=(",", ":")),
            ex=self._ttl,
        )

    async def get_channel_snapshot(self, channel: str) -> dict[str, Any] | None:
        raw = await self._redis.get(channel_snapshot_key(channel))
        if raw is None:
            return None
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None


class EventNormalizer:
    """将各交易所公共与私有流消息标准化为 StandardRealtimeEvent 并写入 Redis Streams。"""

    def __init__(
        self,
        *,
        bus: RedisEventBus,
        seq_tracker: ChannelSequenceTracker,
        snapshot_store: AccountStateSnapshotStore | None = None,
    ) -> None:
        self._bus = bus
        self._seq_tracker = seq_tracker
        self._snapshots = snapshot_store

    async def emit(
        self,
        *,
        event_type: str,
        exchange: str,
        env: AccountEnvironment | str,
        channel: str,
        payload: Any,
        exchange_ts: int | None = None,
        account_id: str | None = None,
        symbol: str | None = None,
        user_id: str | None = None,
        bot_id: str | None = None,
        snapshot_section: str | None = None,
        snapshot_data: Any | None = None,
    ) -> StandardRealtimeEvent:
        """分配单调递增 seq、生成标准事件并推送至 Redis Streams（同时更新快照）。"""
        norm_env = (
            env if isinstance(env, AccountEnvironment) else AccountEnvironment(env.strip().lower())
        )
        recv_ts = to_utc_ms(utc_now())
        ex_ts = exchange_ts if exchange_ts is not None else recv_ts
        seq = await self._seq_tracker.next_seq(channel)

        serialized = serialize_decimal_payload(payload)
        if not isinstance(serialized, dict):
            serialized = {"value": serialized}

        std = StandardRealtimeEvent(
            type=event_type,
            exchange=exchange.strip().lower(),
            env=norm_env.value,
            account_id=account_id,
            symbol=symbol,
            payload=serialized,
            exchange_ts=ex_ts,
            recv_ts=recv_ts,
            seq=seq,
            channel=channel,
            user_id=user_id,
            bot_id=bot_id,
            is_simulated=(norm_env != AccountEnvironment.LIVE),
        )

        envelope = RealtimeEnvelope(
            seq=seq,
            channel=channel,
            event_type=event_type,
            environment=norm_env,
            is_simulated=std.is_simulated,
            event_ts_ms=ex_ts,
            published_ts_ms=recv_ts,
            payload=std.model_dump(),
        )
        await self._bus.publish(envelope)

        if self._snapshots is not None:
            if account_id is not None and snapshot_section is not None:
                await self._snapshots.set_section(
                    account_id,
                    snapshot_section,
                    snapshot_data if snapshot_data is not None else serialized,
                    seq=seq,
                    exchange_ts=ex_ts,
                )
            await self._snapshots.set_channel_snapshot(
                channel,
                seq=seq,
                payload=serialized,
                ts_ms=recv_ts,
            )
        return std
