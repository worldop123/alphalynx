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
} from "@alphalynx/sdk";
import type { WsConnectionState } from "@alphalynx/ui";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  type ReactElement,
  type ReactNode,
} from "react";
import { useAppStore } from "../../store/useAppStore";

interface ConsoleRealtimeContextValue {
  client: AlphaLynxRealtimeClient | null;
  apiClient: AlphaLynxApiClient;
  status: RealtimeConnectionStatus;
  latencyMs: number | null;
  wsBadgeState: WsConnectionState;
}

const ConsoleRealtimeContext = createContext<ConsoleRealtimeContextValue | null>(null);

export function ConsoleRealtimeProvider({ children }: { children: ReactNode }): ReactElement {
  const accessToken = useAppStore((s) => s.accessToken);
  const setSession = useAppStore((s) => s.setSession);
  const setTimezone = useAppStore((s) => s.setTimezone);
  const setLocale = useAppStore((s) => s.setLocale);
  const status = useRealtimeConnectionStore((s) => s.status);
  const latencyMs = useRealtimeConnectionStore((s) => s.latencyMs);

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
    if (!client) {
      return undefined;
    }
    const unsub = client.subscribeChannel("radar:opportunities", () => undefined);
    return () => {
      unsub();
      client.disconnect();
    };
  }, [client]);

  const wsBadgeState: WsConnectionState =
    status === "connected"
      ? "connected"
      : status === "connecting"
        ? "reconnecting"
        : "disconnected";

  const contextValue = useMemo<ConsoleRealtimeContextValue>(
    () => ({ client, apiClient, status, latencyMs, wsBadgeState }),
    [apiClient, client, latencyMs, status, wsBadgeState]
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
  channel: string | null | undefined
): RealtimeChannelState<T> {
  const { client } = useConsoleRealtime();
  return useRealtime<T>(channel, { client });
}
