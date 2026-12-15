import type { RealtimeEnvelopeDto } from "@alphalynx/sdk";
import { asStr } from "@alphalynx/ui";

export interface UserAccountStreamEntry {
  account_id: string;
  exchange: string;
  env: string;
  is_simulated?: boolean;
  balances?: Record<string, unknown>;
  positions?: Array<Record<string, unknown>>;
  open_orders?: Array<Record<string, unknown>>;
  pnl?: Record<string, unknown> | null;
}

export interface UserStreamSnapshot {
  accounts?: UserAccountStreamEntry[];
  user_summary?: Record<string, unknown> | null;
  last_event_ts_ms?: number;
  last_fill?: Record<string, unknown> | null;
}

function asObj(val: unknown): Record<string, unknown> | null {
  return val && typeof val === "object" && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

export function mergeUserStreamEvent(
  prev: UserStreamSnapshot | null,
  incoming: unknown,
  envelope?: RealtimeEnvelopeDto<UserStreamSnapshot>,
): UserStreamSnapshot {
  const incObj = asObj(incoming);
  if (!incObj) return prev ?? { accounts: [] };

  // 1. 全量结构化快照（来自 GET /snapshot 或聚合重算）
  if (Array.isArray(incObj.accounts)) {
    return {
      ...(prev ?? {}),
      ...incObj,
      accounts: incObj.accounts as UserAccountStreamEntry[],
      last_event_ts_ms: envelope?.event_ts_ms ?? Date.now(),
    };
  }

  // 2. 解包 StandardRealtimeEvent.model_dump()
  const evType = asStr(incObj.type ?? envelope?.event_type, "");
  const payload = asObj(incObj.payload) ?? incObj;
  const accId = asStr(payload.account_id ?? incObj.account_id, "");
  const exchange = asStr(payload.exchange ?? incObj.exchange, "okx");
  const env = asStr(payload.env ?? incObj.env, "demo");
  const baseState: UserStreamSnapshot = prev ? { ...prev } : { accounts: [] };
  const accounts = [...(baseState.accounts ?? [])];

  if (evType === "user_equity_update") {
    return {
      ...baseState,
      accounts,
      user_summary: payload,
      last_event_ts_ms: Number(envelope?.event_ts_ms ?? payload.computed_at_ms ?? Date.now()),
    };
  }

  const upsertAccount = (patcher: (existing: UserAccountStreamEntry) => UserAccountStreamEntry) => {
    if (!accId) return;
    const idx = accounts.findIndex((a) => a.account_id === accId);
    const existingAcc = idx >= 0 ? accounts[idx] : undefined;
    const current: UserAccountStreamEntry =
      existingAcc ?? {
        account_id: accId,
        exchange,
        env,
        is_simulated: env !== "live",
        balances: {},
        positions: [],
        open_orders: [],
        pnl: null,
      };
    const next = patcher(current);
    if (idx >= 0) accounts[idx] = next;
    else accounts.push(next);
  };

  if (evType === "pnl_update") {
    upsertAccount((acc) => {
      const nextPositions = Array.isArray(payload.positions)
        ? (payload.positions as Array<Record<string, unknown>>).map((np) => {
            const sym = asStr(np.symbol, "");
            const old = (acc.positions ?? []).find(
              (op) => asStr(op.symbol, "") === sym,
            );
            return old ? { ...old, ...np } : np;
          })
        : (acc.positions ?? []);
      return {
        ...acc,
        pnl: payload,
        positions: nextPositions,
      };
    });
  } else if (
    evType === "position_snapshot" ||
    evType === "position_reconciled" ||
    evType === "position_update"
  ) {
    upsertAccount((acc) => {
      const targetSym = asStr(payload.symbol, "");
      const list = Array.isArray(payload.positions)
        ? (payload.positions as Array<Record<string, unknown>>)
        : targetSym
          ? [
              ...(acc.positions ?? []).filter(
                (p) => asStr(p.symbol, "") !== targetSym,
              ),
              ...(Number(payload.contracts ?? payload.size ?? 0) !== 0 ? [payload] : []),
            ]
          : acc.positions ?? [];
      return { ...acc, positions: list };
    });
  } else if (evType === "balance_snapshot" || evType === "balance_update" || evType === "balance_reconciled") {
    upsertAccount((acc) => ({
      ...acc,
      balances: asObj(payload.balances) ?? payload,
    }));
  } else if (evType === "order_update" || evType === "manual_order_sync") {
    upsertAccount((acc) => {
      const orders = Array.isArray(payload.open_orders)
        ? (payload.open_orders as Array<Record<string, unknown>>)
        : (() => {
            const oid = asStr(payload.order_id ?? payload.id, "");
            const status = asStr(payload.status, "").toLowerCase();
            const filtered = (acc.open_orders ?? []).filter(
              (o) => asStr(o.order_id ?? o.id, "") !== oid,
            );
            if (oid && !["filled", "canceled", "cancelled", "rejected", "expired"].includes(status)) {
              filtered.unshift(payload);
            }
            return filtered;
          })();
      return { ...acc, open_orders: orders };
    });
  } else if (evType === "trade_fill") {
    return {
      ...baseState,
      accounts,
      last_fill: payload,
      last_event_ts_ms: envelope?.event_ts_ms ?? Date.now(),
    };
  }

  return {
    ...baseState,
    accounts,
    last_event_ts_ms: envelope?.event_ts_ms ?? Date.now(),
  };
}
