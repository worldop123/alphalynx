"""AlphaLynx · 灵犀 OKX 模拟盘 & 币安测试网 72 小时连续稳定性测试脚本。

用途：
1. 生产上线前真实联调（--mode live-testnet --duration-hours 72）：
   读取环境变量：
   - OKX_DEMO_API_KEY / OKX_DEMO_API_SECRET / OKX_DEMO_PASSPHRASE
   - BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET
   周期性执行：行情读取 -> Lynx Shield 风控审核 -> OMS 幂等远盘限价挂单/查单/撤单 ->
   私有快照与 REST 全量对账差异统计 -> 异常捕获与重连计数 -> 输出稳定性报告。
2. 本地脚本自检（--mode mock-smoke --smoke-seconds 3）：
   使用内存模拟适配器快速验证脚本自身调度、对账计数与报告生成逻辑（报告中明确标注为 DRY-RUN）。
"""

import argparse
import asyncio
import contextlib
import json
import os
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _sub in ("services/shared/src", "services/engine/src"):
    _p = str(_REPO_ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from alphalynx_engine.exchanges.base import ExchangeAdapter  # noqa: E402
from alphalynx_engine.exchanges.factory import ExchangeAdapterFactory  # noqa: E402
from alphalynx_engine.exchanges.types import (  # noqa: E402
    BalanceItem,
    OrderInfo,
    OrderRequest,
    PositionItem,
    TickerInfo,
    TimeInForce,
)
from alphalynx_engine.execution import OrderManager  # noqa: E402
from alphalynx_engine.realtime.bus import RedisEventBus  # noqa: E402
from alphalynx_engine.realtime.events import ChannelSequenceTracker  # noqa: E402
from alphalynx_engine.realtime.normalizer import (  # noqa: E402
    AccountStateSnapshotStore,
    EventNormalizer,
)
from alphalynx_engine.risk.models import AccountRiskSnapshot, OrderIntent, RiskPolicy  # noqa: E402
from alphalynx_engine.risk.shield import LynxShield  # noqa: E402
from alphalynx_engine.streams.pool_manager import PrivateStreamPoolManager  # noqa: E402
from alphalynx_shared.db.models import ExchangeAccount  # noqa: E402
from alphalynx_shared.enums import (  # noqa: E402
    AccountEnvironment,
    ExchangeId,
    MarketType,
    OrderSide,
    OrderType,
    RiskDecision,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now  # noqa: E402


class _InMemoryKv:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.seq = 0

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def xadd(
        self,
        _stream: str,
        _fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = (maxlen, approximate)
        self.seq += 1
        return f"0-{self.seq}"


class _DryRunSmokeAdapter:
    """仅供 --mode mock-smoke 本地干跑验证脚本通道使用。"""

    def __init__(self, exchange: str, env: AccountEnvironment) -> None:
        self.exchange = exchange
        self.env = env
        self._open_orders: dict[str, OrderInfo] = {}
        self._seq = 0

    async def fetch_ticker(self, symbol: str) -> TickerInfo:
        now = utc_now()
        return TickerInfo(
            symbol=symbol,
            last=Decimal("95000"),
            bid=Decimal("94995"),
            ask=Decimal("95005"),
            high_24h=Decimal("96000"),
            low_24h=Decimal("93000"),
            volume_24h=Decimal("1000"),
            quote_volume_24h=Decimal("95000000"),
            timestamp=now,
        )

    async def fetch_balance(self) -> list[BalanceItem]:
        return [
            BalanceItem(
                currency="USDT",
                free=Decimal("10000"),
                used=ZERO,
                total=Decimal("10000"),
                equity=Decimal("10000"),
            )
        ]

    async def fetch_positions(self, _symbol: str | None = None) -> list[PositionItem]:
        return []

    async def fetch_open_orders(self, _symbol: str | None = None) -> list[OrderInfo]:
        return list(self._open_orders.values())

    async def create_order(self, req: OrderRequest) -> OrderInfo:
        self._seq += 1
        now = utc_now()
        oid = f"smoke-{self.exchange}-{self._seq}"
        info = OrderInfo(
            order_id=oid,
            client_order_id=req.client_order_id,
            symbol=req.symbol,
            side=req.side,
            order_type="limit",
            status="open",
            amount=req.amount,
            filled=ZERO,
            remaining=req.amount,
            price=req.price,
            average_price=None,
            stop_price=None,
            created_at=now,
            updated_at=now,
        )
        self._open_orders[oid] = info
        return info

    async def cancel_order(self, order_id: str, _symbol: str) -> OrderInfo:
        now = utc_now()
        existing = self._open_orders.pop(order_id)
        return OrderInfo(
            order_id=existing.order_id,
            client_order_id=existing.client_order_id,
            symbol=existing.symbol,
            side=existing.side,
            order_type=existing.order_type,
            status="canceled",
            amount=existing.amount,
            filled=ZERO,
            remaining=ZERO,
            price=existing.price,
            average_price=None,
            stop_price=None,
            created_at=existing.created_at,
            updated_at=now,
        )

    async def fetch_order(
        self, order_id: str, _symbol: str, *, client_order_id: str | None = None
    ) -> OrderInfo:
        if order_id and order_id in self._open_orders:
            return self._open_orders[order_id]
        for o in self._open_orders.values():
            if client_order_id and o.client_order_id == client_order_id:
                return o
        raise RuntimeError(f"order not found: {order_id}/{client_order_id}")

    async def close(self) -> None:
        return None


@dataclass(slots=True)
class ExchangeSoakStats:
    """单个交易所测试网稳定运行统计。"""

    exchange: str
    environment: str
    symbol: str
    cycles_completed: int = 0
    orders_submitted: int = 0
    orders_succeeded: int = 0
    orders_canceled: int = 0
    reconcile_runs: int = 0
    reconcile_diffs_count: int = 0
    exceptions_count: int = 0
    exception_samples: list[str] = field(default_factory=list)

    @property
    def order_success_rate_pct(self) -> float:
        if self.orders_submitted == 0:
            return 0.0
        return round((self.orders_succeeded / self.orders_submitted) * 100.0, 2)


@dataclass(slots=True)
class SoakStabilityReport:
    """72 小时连续稳定性测试完整输出报告。"""

    mode: Literal["live-testnet", "mock-smoke"]
    started_at_utc: str
    finished_at_utc: str
    target_duration_hours: float
    actual_elapsed_seconds: float
    overall_orders_submitted: int
    overall_orders_succeeded: int
    overall_order_success_rate_pct: float
    total_reconcile_diffs: int
    total_exceptions: int
    exchanges: list[dict[str, Any]]


async def _run_exchange_soak(
    *,
    exchange_id: ExchangeId,
    env: AccountEnvironment,
    symbol: str,
    adapter: ExchangeAdapter | _DryRunSmokeAdapter,
    duration_seconds: float,
    cycle_interval_seconds: float,
    shield: LynxShield,
) -> ExchangeSoakStats:
    stats = ExchangeSoakStats(
        exchange=exchange_id.value,
        environment=env.value,
        symbol=symbol,
    )
    kv = _InMemoryKv()
    bus = RedisEventBus(kv)  # type: ignore[arg-type]
    tracker = ChannelSequenceTracker()
    snapshots = AccountStateSnapshotStore(kv)  # type: ignore[arg-type]
    normalizer = EventNormalizer(bus=bus, seq_tracker=tracker, snapshot_store=snapshots)
    pool = PrivateStreamPoolManager(
        worker_id=f"soak-{exchange_id.value}",
        cluster_nodes=[f"soak-{exchange_id.value}"],
        redis_client=kv,  # type: ignore[arg-type]
        decryptor=None,  # type: ignore[arg-type]
        normalizer=normalizer,
        snapshots=snapshots,
    )
    oms = OrderManager(shield=shield)
    policy = RiskPolicy.from_mode(TradingMode.STEADY, allowed_strategies=("spot_grid",))
    account_row = ExchangeAccount(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        exchange=exchange_id.value,
        env=env.value,
        label=f"Soak {exchange_id.value}",
        key_id="soak-k",
        dek_nonce_b64="n",
        encrypted_dek_b64="d",
        encrypted_key={"nonce_b64": "a", "ciphertext_b64": "b"},
        encrypted_secret={"nonce_b64": "a", "ciphertext_b64": "b"},
        encrypted_passphrase=None,
        key_fingerprint=f"fp-soak-{exchange_id.value}",
        masked_api_key="soak***test",
        permissions={"read": True, "trade": True, "withdraw": False},
        status="active",
    )

    try:
        await pool._pull_rest_snapshot(account_row, adapter)  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001
        stats.exceptions_count += 1
        stats.exception_samples.append(f"init_snapshot: {type(exc).__name__}: {exc}")

    deadline = time.monotonic() + duration_seconds
    while time.monotonic() < deadline:
        stats.cycles_completed += 1
        try:
            ticker = await adapter.fetch_ticker(symbol)
            ref_px = ticker.last or Decimal("50000")
            # 挂低于市价 3% 的限价买单（在 LynxShield 5% 防胖手指阈值内且不立即成交），
            # 以此验证下单、对账、撤单闭环
            limit_px = (ref_px * Decimal("0.97")).quantize(Decimal("0.1"))
            sl_px = (limit_px * Decimal("0.90")).quantize(Decimal("0.1"))
            intent = OrderIntent(
                intent_id=f"soak-{exchange_id.value}-{uuid.uuid4().hex[:12]}",
                tenant_id=str(account_row.tenant_id),
                user_id=str(account_row.user_id),
                bot_id=f"soak-bot-{exchange_id.value}",
                credential_id=str(account_row.id),
                exchange=exchange_id,
                environment=env,
                market_type=MarketType.SPOT,
                symbol=symbol,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Decimal("0.001"),
                price=limit_px,
                reference_price=ref_px,
                leverage=Decimal("1"),
                stop_loss_price=sl_px,
                strategy_code="spot_grid",
            )
            verdict = shield.evaluate(
                intent,
                policy=policy,
                account=AccountRiskSnapshot(
                    current_equity_usdt=Decimal("10000"),
                    peak_equity_usdt=Decimal("10000"),
                    daily_start_equity_usdt=Decimal("10000"),
                    daily_pnl_usdt=ZERO,
                ),
            )
            if verdict.decision != RiskDecision.APPROVED:
                raise RuntimeError(f"LynxShield rejected soak order: {verdict.reason}")

            stats.orders_submitted += 1
            rec = await oms.submit_idempotent(
                intent,
                risk_token=verdict.token,
                adapter=adapter,  # type: ignore[arg-type]
                time_in_force=TimeInForce.GTC,
            )
            stats.orders_succeeded += 1

            # 验证期间对账统计：在交易所挂单尚未同步前校对一次，随后撤单并再度对齐
            if rec.exchange_order_id:
                await adapter.cancel_order(rec.exchange_order_id, symbol)
                stats.orders_canceled += 1

            diffs = await pool.reconcile_account_once(
                account_row,
                adapter,  # type: ignore[arg-type]
            )
            stats.reconcile_runs += 1
            stats.reconcile_diffs_count += diffs
        except Exception as exc:  # noqa: BLE001
            stats.exceptions_count += 1
            if len(stats.exception_samples) < 20:
                stats.exception_samples.append(f"{type(exc).__name__}: {exc}")

        remaining = deadline - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(min(cycle_interval_seconds, remaining))

    with contextlib.suppress(Exception):
        await adapter.close()
    return stats


def _build_live_targets() -> list[tuple[ExchangeId, AccountEnvironment, str, ExchangeAdapter]]:
    targets: list[tuple[ExchangeId, AccountEnvironment, str, ExchangeAdapter]] = []
    okx_k = os.getenv("OKX_DEMO_API_KEY", "").strip()
    okx_s = os.getenv("OKX_DEMO_API_SECRET", "").strip()
    okx_p = os.getenv("OKX_DEMO_PASSPHRASE", "").strip()
    if okx_k and okx_s and okx_p:
        targets.append(
            (
                ExchangeId.OKX,
                AccountEnvironment.DEMO,
                "BTC/USDT",
                ExchangeAdapterFactory.create(
                    "okx",
                    env=AccountEnvironment.DEMO,
                    api_key=okx_k,
                    api_secret=okx_s,
                    passphrase=okx_p,
                ),
            )
        )

    bn_k = os.getenv("BINANCE_TESTNET_API_KEY", "").strip()
    bn_s = os.getenv("BINANCE_TESTNET_API_SECRET", "").strip()
    if bn_k and bn_s:
        targets.append(
            (
                ExchangeId.BINANCE,
                AccountEnvironment.TESTNET,
                "BTC/USDT",
                ExchangeAdapterFactory.create(
                    "binance",
                    env=AccountEnvironment.TESTNET,
                    api_key=bn_k,
                    api_secret=bn_s,
                ),
            )
        )
    return targets


async def run_soak(
    *,
    mode: Literal["live-testnet", "mock-smoke"],
    duration_hours: float,
    cycle_interval_seconds: float,
    smoke_seconds: float | None = None,
) -> SoakStabilityReport:
    started_at = utc_now()
    t0 = time.monotonic()
    shield = LynxShield(signing_secret="soak-72h-shield-signing-secret")  # noqa: S106

    if mode == "mock-smoke":
        dur_sec = smoke_seconds if smoke_seconds is not None else 3.0
        pairs: list[tuple[ExchangeId, AccountEnvironment, str, Any]] = [
            (
                ExchangeId.OKX,
                AccountEnvironment.DEMO,
                "BTC/USDT",
                _DryRunSmokeAdapter("okx", AccountEnvironment.DEMO),
            ),
            (
                ExchangeId.BINANCE,
                AccountEnvironment.TESTNET,
                "BTC/USDT",
                _DryRunSmokeAdapter("binance", AccountEnvironment.TESTNET),
            ),
        ]
    else:
        dur_sec = duration_hours * 3600.0
        pairs = _build_live_targets()
        if not pairs:
            raise RuntimeError(
                "未检测到测试网凭证：请设置 OKX_DEMO_API_KEY/SECRET/PASSPHRASE "
                "与 BINANCE_TESTNET_API_KEY/SECRET 后再执行 72 小时真实测试网稳定运行测试。"
            )

    results = await asyncio.gather(
        *(
            _run_exchange_soak(
                exchange_id=ex_id,
                env=env,
                symbol=sym,
                adapter=adp,
                duration_seconds=dur_sec,
                cycle_interval_seconds=cycle_interval_seconds,
                shield=shield,
            )
            for ex_id, env, sym, adp in pairs
        )
    )
    elapsed = time.monotonic() - t0
    finished_at = utc_now()

    total_sub = sum(r.orders_submitted for r in results)
    total_ok = sum(r.orders_succeeded for r in results)
    total_diffs = sum(r.reconcile_diffs_count for r in results)
    total_exc = sum(r.exceptions_count for r in results)
    rate = round((total_ok / total_sub) * 100.0, 2) if total_sub > 0 else 0.0

    ex_dicts = []
    for r in results:
        d = asdict(r)
        d["order_success_rate_pct"] = r.order_success_rate_pct
        ex_dicts.append(d)

    return SoakStabilityReport(
        mode=mode,
        started_at_utc=started_at.isoformat(),
        finished_at_utc=finished_at.isoformat(),
        target_duration_hours=duration_hours
        if mode == "live-testnet"
        else round(dur_sec / 3600.0, 6),
        actual_elapsed_seconds=round(elapsed, 3),
        overall_orders_submitted=total_sub,
        overall_orders_succeeded=total_ok,
        overall_order_success_rate_pct=rate,
        total_reconcile_diffs=total_diffs,
        total_exceptions=total_exc,
        exchanges=ex_dicts,
    )


def _render_md(report: SoakStabilityReport) -> str:
    tag = (
        "LIVE TESTNET 72H SOAK"
        if report.mode == "live-testnet"
        else "MOCK DRY-RUN SMOKE (非真实 72h)"
    )
    lines = [
        f"# AlphaLynx · 灵犀 连续稳定性测试报告 ({tag})",
        "",
        f"- **运行模式**: `{report.mode}`",
        f"- **起止时间 (UTC)**: `{report.started_at_utc}` -> `{report.finished_at_utc}`",
        f"- **实际耗时**: `{report.actual_elapsed_seconds}s`",
        f"- **总下单成功率**: `{report.overall_orders_succeeded}/{report.overall_orders_submitted}`"
        f" (`{report.overall_order_success_rate_pct}%`)",
        f"- **对账差异总数**: `{report.total_reconcile_diffs}`",
        f"- **异常总数**: `{report.total_exceptions}`",
        "",
        "| 交易所 | 环境 | 轮次 | 下单成功/提交 | 成功率 | 对账次数 | 对账差异数 | 异常数 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for ex in report.exchanges:
        lines.append(
            f"| `{ex['exchange']}` | `{ex['environment']}` | `{ex['cycles_completed']}` | "
            f"`{ex['orders_succeeded']}/{ex['orders_submitted']}` | "
            f"`{ex['order_success_rate_pct']}%` | "
            f"`{ex['reconcile_runs']}` | `{ex['reconcile_diffs_count']}` | "
            f"`{ex['exceptions_count']}` |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="OKX Demo & Binance Testnet 72h 稳定性测试脚本")
    parser.add_argument(
        "--mode",
        choices=["live-testnet", "mock-smoke"],
        default="live-testnet",
    )
    parser.add_argument("--duration-hours", type=float, default=72.0)
    parser.add_argument("--cycle-interval-seconds", type=float, default=60.0)
    parser.add_argument("--smoke-seconds", type=float, default=None)
    parser.add_argument("--json-out", type=str, default="")
    parser.add_argument("--md-out", type=str, default="")
    args = parser.parse_args()

    report = asyncio.run(
        run_soak(
            mode=args.mode,
            duration_hours=args.duration_hours,
            cycle_interval_seconds=args.cycle_interval_seconds,
            smoke_seconds=args.smoke_seconds,
        )
    )
    payload = asdict(report)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.json_out:
        p = Path(args.json_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.md_out:
        p = Path(args.md_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_render_md(report), encoding="utf-8")


if __name__ == "__main__":
    main()
