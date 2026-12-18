"use client";

import {
  AlphaLynxApiClient,
  AlphaLynxRealtimeClient,
  resolveRuntimeApiOrigin,
  resolveRuntimeWsUrl,
  useRealtime,
  useRealtimeConnectionStore,
  type RealtimeChannelState,
  type RealtimeConnectionStatus,
  type RealtimeEnvelopeDto,
} from "@alphalynx/sdk";
import { asStr, type WsConnectionState } from "@alphalynx/ui";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import { useAppStore } from "../../store/useAppStore";

export interface ExchangeSyncHealthItem {
  account_id: string;
  exchange: string;
  env: string;
  label?: string | undefined;
  is_standby?: boolean | undefined;
  ws_status: string;
  last_msg_ts_ms?: number | undefined;
  last_reconcile_ts_ms?: number | undefined;
  last_error?: string | null | undefined;
}

interface ConsoleRealtimeContextValue {
  client: AlphaLynxRealtimeClient | null;
  apiClient: AlphaLynxApiClient;
  status: RealtimeConnectionStatus;
  latencyMs: number | null;
  wsBadgeState: WsConnectionState;
  wsStatusDetail: string | null;
  exchangeHealthList: ExchangeSyncHealthItem[];
  syncExchangeAccount: (accountId: string) => Promise<Record<string, unknown> | null>;
}

const ConsoleRealtimeContext = createContext<ConsoleRealtimeContextValue | null>(null);

export function computeExchangeLiveBadgeState(params: {
  status: RealtimeConnectionStatus;
  environment: string;
  exchangeHealthList: ExchangeSyncHealthItem[];
  nowTickMs: number;
}): { wsBadgeState: WsConnectionState; wsStatusDetail: string | null } {
  const { status, environment, exchangeHealthList, nowTickMs } = params;
  if (status === "disconnected") {
    return { wsBadgeState: "disconnected", wsStatusDetail: null };
  }
  if (status !== "connected") {
    return { wsBadgeState: "reconnecting", wsStatusDetail: null };
  }
  const exactEnvHealth =
    environment === "live"
      ? exchangeHealthList.filter((h) => h.env === "live")
      : exchangeHealthList.filter((h) => h.env === environment);
  const scopedHealth =
    exactEnvHealth.length > 0
      ? exactEnvHealth
      : environment === "live"
        ? exchangeHealthList.filter((h) => h.env === "live")
        : exchangeHealthList.filter((h) => h.env === "demo" || h.env === "testnet");
  const rawList = scopedHealth.length > 0 ? scopedHealth : exchangeHealthList;
  const primaryList = rawList.filter((h) => !h.is_standby);
  const checkList = primaryList.length > 0 ? primaryList : rawList;
  for (const h of checkList) {
    const st = (h.ws_status || "").toLowerCase();
    if (st === "invalid" || st === "disconnected" || st === "reconnecting") {
      const exName = h.exchange.toUpperCase();
      const envName = h.env === "live" ? "实盘" : "模拟盘";
      const lastTs = Math.max(h.last_msg_ts_ms || 0, h.last_reconcile_ts_ms || 0);
      const ageSec = lastTs > 0 ? Math.max(1, Math.round((nowTickMs - lastTs) / 1000)) : null;
      const staleHint = ageSec !== null ? ` · 数据停留在 ${String(ageSec)} 秒前` : "";
      if (st === "reconnecting") {
        return {
          wsBadgeState: "reconnecting",
          wsStatusDetail: `${exName} ${envName}连接中断，正在重连${staleHint}`,
        };
      }
      return {
        wsBadgeState: "disconnected",
        wsStatusDetail:
          st === "invalid"
            ? `${exName} ${envName} API Key 失效，请重新绑定`
            : `${exName} ${envName}连接中断${staleHint}`,
      };
    }
  }
  return { wsBadgeState: "connected", wsStatusDetail: null };
}

export function ConsoleRealtimeProvider({ children }: { children: ReactNode }): ReactElement {
  const accessToken = useAppStore((s) => s.accessToken);
  const userId = useAppStore((s) => s.userId);
  const setSession = useAppStore((s) => s.setSession);
  const setTimezone = useAppStore((s) => s.setTimezone);
  const setLocale = useAppStore((s) => s.setLocale);
  const status = useRealtimeConnectionStore((s) => s.status);
  const latencyMs = useRealtimeConnectionStore((s) => s.latencyMs);
  const [healthMap, setHealthMap] = useState<Record<string, ExchangeSyncHealthItem>>({});
  const [nowTickMs, setNowTickMs] = useState<number>(() => Date.now());

  const refreshInFlightRef = useRef<Promise<string | null> | null>(null);

  const apiClient = useMemo(() => {
    const baseUrl = resolveRuntimeApiOrigin();
    return new AlphaLynxApiClient({
      baseUrl,
      getToken: () => useAppStore.getState().accessToken,
      onUnauthorized: async () => {
        if (typeof window === "undefined") {
          return null;
        }
        if (refreshInFlightRef.current) {
          return refreshInFlightRef.current;
        }
        const task = (async (): Promise<string | null> => {
          const rt = window.localStorage.getItem("alphalynx_refresh_token");
          if (!rt) {
            setSession(null);
            return null;
          }
          try {
            const plain = new AlphaLynxApiClient({ baseUrl });
            const res = await plain.refreshTokens(rt);
            const nextTok = res.data.access_token;
            if (nextTok) {
              if (res.data.refresh_token) {
                window.localStorage.setItem("alphalynx_refresh_token", res.data.refresh_token);
              }
              setSession(nextTok);
              return nextTok;
            }
          } catch {
            // refresh token invalid or expired
          }
          setSession(null);
          return null;
        })().finally(() => {
          refreshInFlightRef.current = null;
        });
        refreshInFlightRef.current = task;
        return task;
      },
    });
  }, [setSession]);

  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const stored = window.localStorage.getItem("alphalynx_access_token");
    if (stored && !useAppStore.getState().accessToken) {
      setSession(stored);
    }
  }, [setSession]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    let cancelled = false;
    void apiClient
      .getMe()
      .then((res) => {
        if (cancelled) {
          return;
        }
        const me = res.data as {
          id?: string;
          email?: string;
          roles?: string[];
          timezone?: string;
          locale?: "zh-CN" | "en" | "zh-TW";
        };
        if (me.id || me.email || Array.isArray(me.roles)) {
          setSession(
            accessToken,
            me.email ?? null,
            me.id,
            Array.isArray(me.roles) ? me.roles : undefined
          );
        }
        if (me.timezone) {
          setTimezone(me.timezone);
        }
        if (me.locale) {
          setLocale(me.locale);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient, setLocale, setSession, setTimezone]);

  const hasToken = Boolean(accessToken);

  const client = useMemo(() => {
    const wsUrl = resolveRuntimeWsUrl();
    if (!wsUrl || !hasToken) {
      return null;
    }
    return new AlphaLynxRealtimeClient({ wsUrl, apiClient });
  }, [hasToken, apiClient]);

  useEffect(() => {
    if (!accessToken) {
      setHealthMap({});
      return undefined;
    }
    let cancelled = false;
    void apiClient
      .listExchangeAccounts()
      .then((res) => {
        if (cancelled || !Array.isArray(res.data)) {
          return;
        }
        const next: Record<string, ExchangeSyncHealthItem> = {};
        for (const row of res.data) {
          const aid = asStr(row.id, "");
          if (!aid) continue;
          const accStatus = asStr(row.status, "active").toLowerCase();
          if (accStatus !== "active") continue;
          const sh = (row.sync_health ?? {}) as Record<string, unknown>;
          const envVal = asStr(row.env, "demo");
          if (envVal === "shadow") continue;
          const labelStr = row.label ? asStr(row.label) : "";
          const isStandby = labelStr.includes("待命");
          next[aid] = {
            account_id: aid,
            exchange: asStr(row.exchange, "okx"),
            env: envVal,
            ...(labelStr ? { label: labelStr } : {}),
            is_standby: isStandby,
            ws_status: asStr(sh.ws_status ?? row.status, "active"),
            last_msg_ts_ms: Number(sh.last_msg_ts_ms ?? 0),
            last_reconcile_ts_ms: Number(sh.last_reconcile_ts_ms ?? 0),
            last_error: sh.last_error ? asStr(sh.last_error) : null,
          };
        }
        setHealthMap(next);
        const healthArr = Object.values(next);
        const curEnv = useAppStore.getState().environment;
        if (curEnv === "shadow" && healthArr.length > 0) {
          if (healthArr.some((h) => h.env === "demo")) {
            useAppStore.getState().setEnvironment("demo");
          } else if (healthArr.some((h) => h.env === "testnet")) {
            useAppStore.getState().setEnvironment("testnet");
          }
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowTickMs(Date.now());
    }, 5000);
    return () => {
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (!client) {
      return undefined;
    }
    const unsubRadar = client.subscribeChannel("radar:opportunities", () => undefined);
    return () => {
      unsubRadar();
      client.disconnect();
    };
  }, [client]);

  useEffect(() => {
    if (!client) {
      return undefined;
    }
    const userCh = userId && userId !== "demo-user-001" ? `user:${userId}` : null;
    if (!userCh) {
      return undefined;
    }
    const unsubUser = client.subscribeChannel(userCh, (msg: unknown) => {
      const doc = (msg ?? {}) as Record<string, unknown>;
      const evType = asStr(doc.type ?? doc.event_type, "");
      const payload = (doc.payload ?? doc) as Record<string, unknown>;
      if (evType === "private_stream_status" || evType === "api_key_invalid") {
        const aid = asStr(payload.account_id ?? doc.account_id, "");
        if (!aid) return;
        setHealthMap((prev) => {
          const cur = prev[aid];
          if (!cur) return prev;
          return {
            ...prev,
            [aid]: {
              ...cur,
              account_id: aid,
              exchange: asStr(payload.exchange, cur.exchange),
              env: asStr(payload.env, cur.env),
              ws_status: evType === "api_key_invalid" ? "invalid" : asStr(payload.ws_status, "connected"),
              last_msg_ts_ms: Number(payload.last_msg_ts_ms ?? Date.now()),
              last_reconcile_ts_ms: Number(payload.last_reconcile_ts_ms ?? cur.last_reconcile_ts_ms ?? 0),
              last_error: payload.last_error
                ? asStr(payload.last_error)
                : payload.reason
                  ? asStr(payload.reason)
                  : null,
            },
          };
        });
      } else if (
        evType === "balance_update" ||
        evType === "position_update" ||
        evType === "order_update" ||
        evType === "manual_order_sync"
      ) {
        const aid = asStr(payload.account_id ?? doc.account_id, "");
        if (aid) {
          setHealthMap((prev) =>
            prev[aid]
              ? { ...prev, [aid]: { ...prev[aid], ws_status: "connected", last_msg_ts_ms: Date.now() } }
              : prev
          );
        }
      }
    });
    return () => {
      unsubUser();
    };
  }, [client, userId]);

  const syncExchangeAccount = useCallback(
    async (accountId: string): Promise<Record<string, unknown> | null> => {
      const res = await apiClient.syncExchangeAccount(accountId);
      const data = res.data;
      const snap = (data.snapshot ?? {}) as Record<string, unknown>;
      const h = (snap.health ?? null) as Record<string, unknown> | null;
      if (h) {
        setHealthMap((prev) => ({
          ...prev,
          [accountId]: {
            account_id: accountId,
            exchange: asStr(h.exchange, prev[accountId]?.exchange ?? "okx"),
            env: asStr(h.env, prev[accountId]?.env ?? "demo"),
            ws_status: asStr(h.ws_status, "connected"),
            last_msg_ts_ms: Number(h.last_msg_ts_ms ?? Date.now()),
            last_reconcile_ts_ms: Number(h.last_reconcile_ts_ms ?? Date.now()),
            last_error: h.last_error ? asStr(h.last_error) : null,
          },
        }));
      }
      return snap;
    },
    [apiClient]
  );

  const exchangeHealthList = useMemo(() => Object.values(healthMap), [healthMap]);

  const environment = useAppStore((s) => s.environment);

  const { wsBadgeState, wsStatusDetail } = useMemo(
    () =>
      computeExchangeLiveBadgeState({
        status,
        environment,
        exchangeHealthList,
        nowTickMs,
      }),
    [environment, exchangeHealthList, nowTickMs, status]
  );

  const contextValue = useMemo<ConsoleRealtimeContextValue>(
    () => ({
      client,
      apiClient,
      status,
      latencyMs,
      wsBadgeState,
      wsStatusDetail,
      exchangeHealthList,
      syncExchangeAccount,
    }),
    [
      apiClient,
      client,
      exchangeHealthList,
      latencyMs,
      status,
      syncExchangeAccount,
      wsBadgeState,
      wsStatusDetail,
    ]
  );

  return (
    <ConsoleRealtimeContext.Provider value={contextValue}>
      {children}
    </ConsoleRealtimeContext.Provider>
  );
}

const FALLBACK_CONSOLE_REALTIME: ConsoleRealtimeContextValue = {
  client: null,
  apiClient: new AlphaLynxApiClient({ baseUrl: "http://localhost:8000", getToken: () => null }),
  status: "disconnected",
  latencyMs: null,
  wsBadgeState: "disconnected",
  wsStatusDetail: null,
  exchangeHealthList: [],
  syncExchangeAccount: () => Promise.resolve(null),
};

export function useConsoleRealtime(): ConsoleRealtimeContextValue {
  const ctx = useContext(ConsoleRealtimeContext);
  if (ctx !== null) {
    return ctx;
  }
  return FALLBACK_CONSOLE_REALTIME;
}

/**
 * 控制台统一实时数据订阅 Hook：底层直接复用 @alphalynx/sdk 的 useRealtime（Centrifugo 增量 + 快照断档恢复）。
 */
export function useConsoleChannel<T = Record<string, unknown>>(
  channel: string | null | undefined,
  options?: {
    mergeFn?: (prev: T | null, incoming: T, envelope: RealtimeEnvelopeDto<T>) => T;
  }
): RealtimeChannelState<T> {
  const { client } = useConsoleRealtime();
  return useRealtime<T>(
    channel,
    options?.mergeFn ? { client, merge: options.mergeFn } : { client }
  );
}
