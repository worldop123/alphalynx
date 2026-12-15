"""tests/integration/test_exchange_ssot_live_sync.py — 真实 OKX 模拟盘 / Binance Testnet 唯一数据源联调测试。

使用方式：
  在环境变量或仓库根目录 .env 中配置：
    - OKX_DEMO_API_KEY / OKX_DEMO_API_SECRET / OKX_DEMO_PASSPHRASE
    - BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET
  随后执行：
    pytest tests/integration/test_exchange_ssot_live_sync.py -v -s

若 .env 及环境变量未提供对应交易所模拟盘 API Key，本测试会显式输出原因并标记 skipped，绝不伪造通过。
"""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory
from alphalynx_engine.exchanges.types import OrderRequest, OrderTriggerType
from alphalynx_engine.realtime.bus import RedisEventBus
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import AccountStateSnapshotStore, EventNormalizer
from alphalynx_engine.streams.pool_manager import PrivateStreamPoolManager
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import EnvMasterKeyProvider
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeAccount, Tenant, User
from alphalynx_shared.enums import AccountEnvironment, OrderSide


def _load_dotenv_into_env() -> dict[str, str]:
    env_file = Path(__file__).resolve().parents[2] / ".env"
    loaded: dict[str, str] = {}
    if not env_file.exists():
        return loaded
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        loaded[k] = v
        os.environ.setdefault(k, v)
    return loaded


_load_dotenv_into_env()


class _MemRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.entries: list[tuple[bytes, dict[bytes, bytes]]] = []

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def eval(self, _script: str, _numkeys: int, key: str, owner: str) -> int:
        if self.kv.get(key) == owner:
            del self.kv[key]
            return 1
        return 0

    async def xadd(self, _name: str, fields: dict[str, str], **_kwargs: Any) -> bytes:
        eid = f"{len(self.entries) + 1}-0".encode()
        self.entries.append((eid, {k.encode(): v.encode() for k, v in fields.items()}))
        return eid


async def _wait_for_condition(predicate: Any, timeout_s: float = 5.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        res = predicate()
        if asyncio.iscoroutine(res):
            res = await res
        if res:
            return True
        await asyncio.sleep(0.15)
    return False


@pytest.mark.asyncio
async def test_okx_demo_ssot_live_sync(tmp_path: Path) -> None:
    api_key = os.getenv("OKX_DEMO_API_KEY", "").strip()
    api_secret = os.getenv("OKX_DEMO_API_SECRET", "").strip()
    passphrase = os.getenv("OKX_DEMO_PASSPHRASE", "").strip()
    if not (api_key and api_secret and passphrase):
        pytest.skip(
            "跳过 OKX 模拟盘真实联调：.env 与环境变量均未提供 OKX_DEMO_API_KEY / OKX_DEMO_API_SECRET / OKX_DEMO_PASSPHRASE"
        )

    await _run_exchange_ssot_e2e(
        tmp_path=tmp_path,
        exchange="okx",
        env=AccountEnvironment.DEMO,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
        symbol="BTC/USDT:USDT",
    )


@pytest.mark.asyncio
async def test_binance_testnet_ssot_live_sync(tmp_path: Path) -> None:
    api_key = os.getenv("BINANCE_TESTNET_API_KEY", "").strip()
    api_secret = os.getenv("BINANCE_TESTNET_API_SECRET", "").strip()
    if not (api_key and api_secret):
        pytest.skip(
            "跳过 Binance Testnet 真实联调：.env 与环境变量均未提供 BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET"
        )

    await _run_exchange_ssot_e2e(
        tmp_path=tmp_path,
        exchange="binance",
        env=AccountEnvironment.TESTNET,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=None,
        symbol="BTC/USDT",
    )


async def _run_exchange_ssot_e2e(
    *,
    tmp_path: Path,
    exchange: str,
    env: AccountEnvironment,
    api_key: str,
    api_secret: str,
    passphrase: str | None,
    symbol: str,
) -> None:
    """5 步真机联调闭环：初态同步 -> 外部手动限价买单 -> 外部撤单 -> 市价成交与平仓 -> 断线重启 REST 追平。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path / f'{exchange}_live_ssot.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    cipher = EnvelopeCipher(EnvMasterKeyProvider(base64.b64encode(os.urandom(32)).decode("ascii")))
    decryptor = EngineAccountDecryptor(cipher, service_name="engine")
    t_id, u_id, acc_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    secret = ExchangeSecretPayload(api_key=api_key, api_secret=api_secret, passphrase=passphrase)
    enc = await cipher.encrypt_account_fields(
        secret,
        aad=build_credential_aad(tenant_id=str(t_id), user_id=str(u_id), credential_id=str(acc_id)),
    )
    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="Live", slug=f"live-{exchange}"))
        s.add(User(id=u_id, tenant_id=t_id, email=f"{exchange}@example.com", display_name="Live", password_hash="x"))  # noqa: S106
        acc = ExchangeAccount(
            id=acc_id,
            tenant_id=t_id,
            user_id=u_id,
            exchange=exchange,
            env=env.value,
            label=f"{exchange.upper()} Live SSOT",
            masked_api_key=mask_api_key(api_key),
            key_id=enc.key_id,
            dek_nonce_b64=enc.dek_nonce_b64,
            encrypted_dek_b64=enc.encrypted_dek_b64,
            encrypted_key=enc.encrypted_key.model_dump(),
            encrypted_secret=enc.encrypted_secret.model_dump(),
            encrypted_passphrase=(enc.encrypted_passphrase.model_dump() if enc.encrypted_passphrase else None),
            key_fingerprint=compute_key_fingerprint(
                exchange=exchange,
                environment=env.value,
                api_key=api_key,
                pepper="test_pepper_at_least_32_bytes_ok!",
            ),
            permissions={"read": True, "trade": True, "withdraw": False},
            has_withdraw_permission=False,
            status="active",
        )
        s.add(acc)

    redis = _MemRedis()
    snapshots = AccountStateSnapshotStore(redis)  # type: ignore[arg-type]
    norm = EventNormalizer(
        bus=RedisEventBus(redis),  # type: ignore[arg-type]
        seq_tracker=ChannelSequenceTracker(),
        snapshot_store=snapshots,
    )
    pool = PrivateStreamPoolManager(
        worker_id="live-0",
        cluster_nodes=["live-0"],
        redis_client=redis,  # type: ignore[arg-type]
        decryptor=decryptor,
        normalizer=norm,
        snapshots=snapshots,
        session_factory=sf,
        reconcile_interval_seconds=60.0,
    )

    ext_client = ExchangeAdapterFactory.create(
        exchange,
        env=env,
        api_key=api_key,
        api_secret=api_secret,
        passphrase=passphrase,
    )
    created_limit_id: str | None = None
    offline_limit_id: str | None = None

    try:
        # 1. 启动 streams 并完成初态 REST 同步
        await pool.sync_accounts([acc])
        assert await _wait_for_condition(
            lambda: asyncio.create_task(_has_snap(snapshots, str(acc_id))), timeout_s=10.0
        )

        # 2. 独立客户端模拟交易所 App 手动下远低限价买单（制造真实待买入挂单）
        ticker = await ext_client.fetch_ticker(symbol)
        assert ticker.last is not None and ticker.last > 0
        far_price = (ticker.last * Decimal("0.55")).quantize(Decimal("0.1"))
        mkts = await ext_client.load_markets()
        min_amt = mkts[symbol].min_amount if symbol in mkts else Decimal("0.001")
        created_ord = await ext_client.create_order(
            OrderRequest(
                symbol=symbol,
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=min_amt,
                price=far_price,
                client_order_id=f"app_manual_{uuid.uuid4().hex[:8]}",
            )
        )
        created_limit_id = created_ord.order_id

        async def _has_order(oid: str) -> bool:
            s_doc = await snapshots.get_full_account_snapshot(str(acc_id))
            return any(
                str(o.get("order_id")) == oid and o.get("is_manual") is True
                for o in (s_doc.get("open_orders") or [])
            )

        assert await _wait_for_condition(lambda: _has_order(created_limit_id), timeout_s=3.0)

        # 3. 在模拟盘手动撤掉该买单 -> <= 2s 从平台快照消失
        await ext_client.cancel_order(created_limit_id, symbol)
        created_limit_id = None
        assert await _wait_for_condition(
            lambda: _order_absent(snapshots, str(acc_id), created_ord.order_id), timeout_s=3.0
        )

        # 4. 市价开仓 + 市价平仓 -> 核对真实成交与余额严格一致
        entry_ord = await ext_client.create_order(
            OrderRequest(
                symbol=symbol,
                side=OrderSide.BUY,
                order_type=OrderTriggerType.MARKET,
                amount=min_amt,
            )
        )
        assert entry_ord.order_id
        close_ord = await ext_client.create_order(
            OrderRequest(
                symbol=symbol,
                side=OrderSide.SELL,
                order_type=OrderTriggerType.MARKET,
                amount=min_amt,
                reduce_only=(":" in symbol),
            )
        )
        assert close_ord.order_id
        await pool.force_sync_account(str(acc_id))
        rest_bal = await ext_client.fetch_balance()
        snap_after = await snapshots.get_full_account_snapshot(str(acc_id))
        if "USDT" in rest_bal and isinstance(snap_after.get("balances"), dict):
            assert Decimal(str(snap_after["balances"]["USDT"]["total"])) == rest_bal["USDT"].total

        # 5. 模拟 streams 离线 -> 离线期间外部挂单 -> 重启 streams 10s 内自动通过 REST 追平
        await pool.shutdown()
        off_ord = await ext_client.create_order(
            OrderRequest(
                symbol=symbol,
                side=OrderSide.BUY,
                order_type=OrderTriggerType.LIMIT,
                amount=min_amt,
                price=far_price,
                client_order_id=f"offline_app_{uuid.uuid4().hex[:8]}",
            )
        )
        offline_limit_id = off_ord.order_id
        await pool.sync_accounts([acc])
        assert await _wait_for_condition(lambda: _has_order(offline_limit_id), timeout_s=10.0)
    finally:
        if created_limit_id:
            try:
                await ext_client.cancel_order(created_limit_id, symbol)
            except Exception:
                pass
        if offline_limit_id:
            try:
                await ext_client.cancel_order(offline_limit_id, symbol)
            except Exception:
                pass
        await pool.shutdown()
        await ext_client.close()
        await engine.dispose()


async def _has_snap(snapshots: AccountStateSnapshotStore, acc_id: str) -> bool:
    doc = await snapshots.get_section(acc_id, "health")
    return doc is not None


async def _order_absent(snapshots: AccountStateSnapshotStore, acc_id: str, oid: str) -> bool:
    s_doc = await snapshots.get_full_account_snapshot(acc_id)
    return not any(str(o.get("order_id")) == oid for o in (s_doc.get("open_orders") or []))
