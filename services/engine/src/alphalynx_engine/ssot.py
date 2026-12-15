"""交易所唯一数据源（SSOT）核心账本工具：订单归因、多钱包归并、手续费折U与外部冲突检测。"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from alphalynx_shared.types import ZERO, to_utc_ms, utc_now

BOT_CID_PREFIX = "ALX"
TERMINAL_CID_PREFIX = "ALXT"

_BROKER_PREFIX_RE = re.compile(r"^x-[a-zA-Z0-9]+-")

OPEN_ORDER_STATUSES: frozenset[str] = frozenset(
    {
        "open",
        "live",
        "new",
        "submitted",
        "pending",
        "partially_filled",
        "partial",
        "untriggered",
        "effective",
    }
)

TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(
    {
        "filled",
        "closed",
        "canceled",
        "cancelled",
        "rejected",
        "expired",
        "order_failed",
        "effectively_canceled",
        "reconciled_closed",
        "pause",
    }
)

_STABLE_CURRENCIES: frozenset[str] = frozenset({"USDT", "USDC", "USD", "FDUSD", "BUSD", "TUSD"})


def normalize_symbol_key(symbol: str) -> str:
    """将 BTC-USDT-SWAP / BTCUSDT / BTC/USDT:USDT 归一化为可比对的标准键。"""
    s = (symbol or "").strip().upper()
    if not s:
        return ""
    if s.endswith("-SWAP"):
        s = s[:-5].replace("-", "/") + ":USDT"
    elif "-" in s and "/" not in s:
        s = s.replace("-", "/")
    elif "/" not in s and ":" not in s:
        for quote in ("USDT", "USDC", "FDUSD", "USD", "BTC", "ETH"):
            if s.endswith(quote) and len(s) > len(quote):
                base = s[: -len(quote)]
                s = f"{base}/{quote}"
                break
    return s


def symbol_match_key(symbol: str) -> str:
    """忽略永续后缀 `:USDT`，用于跨 Spot/Swap/REST/WS 归并定位交易对。"""
    norm = normalize_symbol_key(symbol)
    return norm.split(":", 1)[0]


def build_bot_client_order_id(bot_id: str, suffix: str | None = None) -> str:
    """生成符合 OKX(<=32 纯字母数字) 与 Binance Broker(x-tag- + <=36) 约束的机器人订单 ID。"""
    short_bot = (re.sub(r"[^a-zA-Z0-9]", "", bot_id)[:10] or "bot0000000").ljust(10, "0")
    rand = (re.sub(r"[^a-zA-Z0-9]", "", suffix or uuid.uuid4().hex)[:8] or uuid.uuid4().hex[:8])
    return f"{BOT_CID_PREFIX}{short_bot}{rand}"


def build_terminal_client_order_id(account_id: str, suffix: str | None = None) -> str:
    """生成交易终端专用规范 client_order_id（纯字母数字兼容 OKX/Binance）。"""
    short_acc = (re.sub(r"[^a-zA-Z0-9]", "", account_id)[:8] or "acct0000").ljust(8, "0")
    rand = (re.sub(r"[^a-zA-Z0-9]", "", suffix or uuid.uuid4().hex)[:8] or uuid.uuid4().hex[:8])
    return f"{TERMINAL_CID_PREFIX}{short_acc}{rand}"


@dataclass(frozen=True, slots=True)
class OrderAttribution:
    """订单来源精准归因结果。"""

    source_kind: str  # bot | terminal | external_manual
    is_manual: bool
    source_label: str
    bot_id: str | None = None
    bot_prefix: str | None = None


def strip_broker_prefix(client_order_id: str | None) -> str:
    cid = (client_order_id or "").strip()
    if not cid:
        return ""
    return _BROKER_PREFIX_RE.sub("", cid, count=1)


def classify_order_source(
    client_order_id: str | None,
    *,
    registered_engine_ids: set[str] | None = None,
    bot_id_by_prefix: dict[str, str] | None = None,
) -> OrderAttribution:
    """根据 client_order_id 前缀（兼容 x-{tag}-）精准区分机器人、终端与外部 App 手动订单。"""
    raw_cid = (client_order_id or "").strip()
    clean_cid = strip_broker_prefix(raw_cid)

    if clean_cid.startswith(("ALXT_", "ALXT", "term-")):
        return OrderAttribution(
            source_kind="terminal",
            is_manual=False,
            source_label="⚡ 交易终端",
        )

    if clean_cid.startswith(("ALX_", "ALX")):
        rest = clean_cid[4:] if clean_cid.startswith("ALX_") else clean_cid[3:]
        prefix = rest.split("_", 1)[0] if "_" in rest else rest[:10]
        matched_bot_id = (bot_id_by_prefix or {}).get(prefix)
        return OrderAttribution(
            source_kind="bot",
            is_manual=False,
            source_label="🤖 机器人",
            bot_id=matched_bot_id,
            bot_prefix=prefix,
        )

    if registered_engine_ids and (
        raw_cid in registered_engine_ids or clean_cid in registered_engine_ids
    ):
        return OrderAttribution(
            source_kind="bot",
            is_manual=False,
            source_label="🤖 机器人",
        )

    return OrderAttribution(
        source_kind="external_manual",
        is_manual=True,
        source_label="👤 外部手动",
    )


def normalize_fee_to_usdt(
    fee: Decimal,
    fee_currency: str | None,
    asset_prices_usdt: dict[str, Decimal] | None = None,
    *,
    fallback_trade_price: Decimal | None = None,
    symbol: str | None = None,
) -> Decimal:
    """将交易所实收手续费（含 BNB / OKB / 基础币扣费）精确折算为 USDT 绝对成本。"""
    abs_fee = abs(fee)
    if abs_fee <= ZERO:
        return ZERO
    ccy = (fee_currency or "USDT").strip().upper()
    if ccy in _STABLE_CURRENCIES:
        return abs_fee
    if asset_prices_usdt:
        px = asset_prices_usdt.get(ccy)
        if px is not None and px > ZERO:
            return abs_fee * px
    if fallback_trade_price is not None and fallback_trade_price > ZERO and symbol:
        base = symbol_match_key(symbol).split("/", 1)[0]
        if base == ccy:
            return abs_fee * fallback_trade_price
    return abs_fee


def normalize_order_dict(
    order: Any,
    *,
    registered_engine_ids: set[str] | None = None,
    bot_id_by_prefix: dict[str, str] | None = None,
    data_source: str = "",
    synced_at_ms: int | None = None,
) -> dict[str, Any]:
    """将 dataclass / dict 订单统一规范化并附上机器人 vs 外部手动归因标签。"""
    if hasattr(order, "__dict__") and not isinstance(order, dict):
        d = {
            k: getattr(order, k)
            for k in dir(order)
            if not k.startswith("_") and not callable(getattr(order, k))
        }
    elif isinstance(order, dict):
        d = dict(order)
    else:
        d = {}

    cid = d.get("client_order_id")
    attr = classify_order_source(
        str(cid) if cid else None,
        registered_engine_ids=registered_engine_ids,
        bot_id_by_prefix=bot_id_by_prefix,
    )
    status_val = str(d.get("status") or "open").strip().lower()
    if status_val == "live":
        status_val = "open"
    elif status_val == "new":
        status_val = "open"

    side_raw = d.get("side")
    side_str = side_raw.value if hasattr(side_raw, "value") else str(side_raw or "buy").lower()
    now_ms = synced_at_ms or to_utc_ms(utc_now())

    def _str_or_none(v: Any) -> str | None:
        if v is None or v == "":
            return None
        return str(v)

    return {
        "order_id": str(d.get("order_id") or ""),
        "client_order_id": _str_or_none(cid),
        "symbol": str(d.get("symbol") or ""),
        "side": side_str,
        "order_type": str(d.get("order_type") or "limit").lower(),
        "status": status_val,
        "amount": str(d.get("amount") or "0"),
        "filled": str(d.get("filled") or "0"),
        "remaining": _str_or_none(d.get("remaining")),
        "price": _str_or_none(d.get("price")),
        "average_price": _str_or_none(d.get("average_price")),
        "stop_price": _str_or_none(d.get("stop_price")),
        "is_algo": bool(d.get("is_algo") or (d.get("raw") or {}).get("is_algo")),
        "is_manual": attr.is_manual,
        "source_kind": attr.source_kind,
        "source_label": attr.source_label,
        "bot_id": attr.bot_id or _str_or_none(d.get("bot_id")),
        "data_source": data_source or _str_or_none(d.get("data_source")) or "exchange",
        "synced_at_ms": now_ms,
    }


def merge_open_orders_snapshot(
    existing: list[dict[str, Any]] | None,
    incoming_orders: list[Any],
    *,
    registered_engine_ids: set[str] | None = None,
    bot_id_by_prefix: dict[str, str] | None = None,
    data_source: str = "",
    synced_at_ms: int | None = None,
) -> list[dict[str, Any]]:
    """把增量 WS 订单更新实时合入活跃挂单快照：新单/部分成交保留，终态立即移除。"""
    now_ms = synced_at_ms or to_utc_ms(utc_now())
    by_id: dict[str, dict[str, Any]] = {}
    for row in existing or []:
        if not isinstance(row, dict):
            continue
        oid = str(row.get("order_id") or "")
        if oid:
            by_id[oid] = dict(row)

    for raw in incoming_orders:
        norm = normalize_order_dict(
            raw,
            registered_engine_ids=registered_engine_ids,
            bot_id_by_prefix=bot_id_by_prefix,
            data_source=data_source,
            synced_at_ms=now_ms,
        )
        oid = norm["order_id"]
        if not oid:
            continue
        st = norm["status"]
        if st in TERMINAL_ORDER_STATUSES:
            by_id.pop(oid, None)
        else:
            by_id[oid] = norm

    return list(by_id.values())


def merge_balance_delta(
    existing: Any,
    *,
    currency: str,
    delta: Decimal,
    synced_at_ms: int | None = None,
) -> dict[str, dict[str, str]]:
    """将 Spot balanceUpdate 充值/提现/划转增量事件安全叠加到现有余额映射。"""
    ccy = currency.strip().upper()
    out: dict[str, dict[str, str]] = {}
    if isinstance(existing, dict):
        for k, v in existing.items():
            if isinstance(v, dict):
                out[str(k).upper()] = {str(sk): str(sv) for sk, sv in v.items()}
    elif isinstance(existing, list):
        for item in existing:
            if isinstance(item, dict) and item.get("currency"):
                ck = str(item["currency"]).upper()
                out[ck] = {str(sk): str(sv) for sk, sv in item.items()}

    cur = out.get(ccy, {"currency": ccy, "free": "0", "used": "0", "total": "0"})
    new_free = max(ZERO, Decimal(str(cur.get("free") or "0")) + delta)
    used_d = Decimal(str(cur.get("used") or "0"))
    new_total = max(ZERO, new_free + used_d)
    out[ccy] = {
        "currency": ccy,
        "free": format(new_free, "f"),
        "used": format(used_d, "f"),
        "total": format(new_total, "f"),
        "synced_at_ms": str(synced_at_ms or to_utc_ms(utc_now())),
    }
    return out


def extract_usdt_equity_from_balances(balances: Any) -> Decimal:
    """从字典或列表结构的余额快照提取稳定币折算总额。"""
    total = ZERO
    if isinstance(balances, dict):
        for k, v in balances.items():
            if str(k).upper() in _STABLE_CURRENCIES and isinstance(v, dict):
                val = v.get("equity") or v.get("total") or "0"
                total += Decimal(str(val))
    elif isinstance(balances, list):
        for row in balances:
            if isinstance(row, dict) and str(row.get("currency") or "").upper() in _STABLE_CURRENCIES:
                val = row.get("equity") or row.get("usd_value") or row.get("total") or "0"
                total += Decimal(str(val))
    return total


@dataclass(frozen=True, slots=True)
class ExternalPositionConflict:
    """外部手动操作导致交易所真实持仓与机器人预期持仓发生冲突。"""

    bot_id: str
    symbol: str
    expected_signed_qty: Decimal
    exchange_signed_qty: Decimal
    clamped_signed_qty: Decimal
    conflict_kind: str  # externally_closed | externally_reduced | direction_flipped
    reason: str


def detect_bot_external_conflicts(
    *,
    bot_id: str,
    bot_positions: dict[str, Decimal],
    exchange_positions: list[dict[str, Any]],
) -> list[ExternalPositionConflict]:
    """检测同一交易对是否因外部 App 手动平仓/减仓/反向开仓而与机器人账本冲突。"""
    ex_by_sym: dict[str, Decimal] = {}
    for pos in exchange_positions:
        sym = symbol_match_key(str(pos.get("symbol") or ""))
        if not sym:
            continue
        if pos.get("signed_qty") is not None:
            signed = Decimal(str(pos["signed_qty"]))
        else:
            qty = abs(Decimal(str(pos.get("contracts") or pos.get("size") or "0")))
            side = str(pos.get("side") or "long").lower()
            signed = qty if side in {"long", "buy"} else -qty
        ex_by_sym[sym] = ex_by_sym.get(sym, ZERO) + signed

    conflicts: list[ExternalPositionConflict] = []
    for raw_sym, exp_qty in bot_positions.items():
        if exp_qty == ZERO:
            continue
        key = symbol_match_key(raw_sym)
        ex_qty = ex_by_sym.get(key, ZERO)

        if exp_qty > ZERO:
            if ex_qty <= ZERO:
                kind = "direction_flipped" if ex_qty < ZERO else "externally_closed"
                conflicts.append(
                    ExternalPositionConflict(
                        bot_id=bot_id,
                        symbol=raw_sym,
                        expected_signed_qty=exp_qty,
                        exchange_signed_qty=ex_qty,
                        clamped_signed_qty=ZERO,
                        conflict_kind=kind,
                        reason=f"外部操作导致 {raw_sym} 真实多头持仓变为 {ex_qty}（机器人预期 +{exp_qty}）",
                    )
                )
            elif ex_qty < exp_qty:
                conflicts.append(
                    ExternalPositionConflict(
                        bot_id=bot_id,
                        symbol=raw_sym,
                        expected_signed_qty=exp_qty,
                        exchange_signed_qty=ex_qty,
                        clamped_signed_qty=ex_qty,
                        conflict_kind="externally_reduced",
                        reason=f"外部手动减仓导致 {raw_sym} 交易所总持仓 {ex_qty} 小于机器人预期 +{exp_qty}",
                    )
                )
        elif exp_qty < ZERO:
            if ex_qty >= ZERO:
                kind = "direction_flipped" if ex_qty > ZERO else "externally_closed"
                conflicts.append(
                    ExternalPositionConflict(
                        bot_id=bot_id,
                        symbol=raw_sym,
                        expected_signed_qty=exp_qty,
                        exchange_signed_qty=ex_qty,
                        clamped_signed_qty=ZERO,
                        conflict_kind=kind,
                        reason=f"外部操作导致 {raw_sym} 真实空头持仓变为 {ex_qty}（机器人预期 {exp_qty}）",
                    )
                )
            elif ex_qty > exp_qty:
                conflicts.append(
                    ExternalPositionConflict(
                        bot_id=bot_id,
                        symbol=raw_sym,
                        expected_signed_qty=exp_qty,
                        exchange_signed_qty=ex_qty,
                        clamped_signed_qty=ex_qty,
                        conflict_kind="externally_reduced",
                        reason=f"外部手动平仓部分空单导致 {raw_sym} 交易所总持仓 {ex_qty} 小于机器人预期 {exp_qty}",
                    )
                )
    return conflicts


async def fetch_all_open_orders_compat(adapter: Any, symbol: str | None = None) -> list[Any]:
    """兼容真实 Adapter 与测试 Mock：优先拉取普通+条件全量挂单，非 list 时回退 fetch_open_orders。"""
    if hasattr(adapter, "fetch_all_open_orders"):
        res = await adapter.fetch_all_open_orders(symbol)
        if isinstance(res, list):
            return res
    res = await adapter.fetch_open_orders(symbol)
    return list(res) if isinstance(res, list) else []


async def fetch_all_wallets_compat(adapter: Any) -> list[Any]:
    """兼容真实 Adapter 与测试 Mock：全钱包扫描。"""
    if hasattr(adapter, "fetch_all_wallet_balances"):
        res = await adapter.fetch_all_wallet_balances()
        if isinstance(res, list):
            return res
    return []


async def fetch_account_bills_compat(
    adapter: Any, *, since: Any = None, limit: int = 100
) -> list[Any]:
    """兼容真实 Adapter 与测试 Mock：账户非交易流水查询。"""
    if hasattr(adapter, "fetch_account_bills"):
        res = await adapter.fetch_account_bills(since=since, limit=limit)
        if isinstance(res, list):
            return res
    return []

