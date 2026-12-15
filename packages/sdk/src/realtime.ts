import { Centrifuge, type PublicationContext, type Subscription } from "centrifuge";
import { useEffect, useState } from "react";
import { create } from "zustand";

import type { AlphaLynxApiClient } from "./client";
import type { ChannelSnapshotDto, RealtimeEnvelopeDto } from "./types";

export type RealtimeConnectionStatus = "disconnected" | "connecting" | "connected";

export interface RealtimeConnectionState {
  status: RealtimeConnectionStatus;
  latencyMs: number | null;
  lastEventTsMs: number | null;
  gapRecoveryCount: number;
  setStatus: (status: RealtimeConnectionStatus) => void;
  recordLatency: (latencyMs: number, eventTsMs: number) => void;
  incrementGapRecovery: () => void;
}

/**
 * 全局实时连接状态与端到端延迟 Store（驱动顶部“🟢 实时 · 120ms”状态栏）。
 */
export const useRealtimeConnectionStore = create<RealtimeConnectionState>((set) => ({
  status: "disconnected",
  latencyMs: null,
  lastEventTsMs: null,
  gapRecoveryCount: 0,
  setStatus: (status) => {
    set({ status });
  },
  recordLatency: (latencyMs, eventTsMs) => {
    set({ latencyMs: Math.max(0, Math.round(latencyMs)), lastEventTsMs: eventTsMs });
  },
  incrementGapRecovery: () => {
    set((prev) => ({ gapRecoveryCount: prev.gapRecoveryCount + 1 }));
  },
}));

export function formatRealtimeIndicator(
  state: Pick<RealtimeConnectionState, "status" | "latencyMs">
): string {
  if (state.status === "connected") {
    return state.latencyMs !== null ? `🟢 实时 · ${String(state.latencyMs)}ms` : "🟢 实时";
  }
  if (state.status === "connecting") {
    return "🟡 重连中";
  }
  return "🔴 已断开";
}

export interface ChannelSubscriptionLike {
  on(event: string, listener: (ctx: unknown) => void): void;
  subscribe(): void;
  unsubscribe(): void;
}

export interface CentrifugeLike {
  on(event: string, listener: (ctx: unknown) => void): void;
  connect(): void;
  disconnect(): void;
  getSubscription?(channel: string): ChannelSubscriptionLike | null | undefined;
  removeSubscription?(subscription: ChannelSubscriptionLike | null): void;
  newSubscription(
    channel: string,
    options?: { getToken?: () => Promise<string> }
  ): ChannelSubscriptionLike;
}

export interface AlphaLynxRealtimeClientOptions {
  wsUrl: string;
  apiClient: AlphaLynxApiClient;
  centrifugeFactory?:
    | ((wsUrl: string, getToken: () => Promise<string>) => CentrifugeLike)
    | undefined;
  scheduleFrame?: ((cb: () => void) => number) | undefined;
  cancelFrame?: ((handle: number) => void) | undefined;
}

interface ActiveChannelEntry<T> {
  sub: ChannelSubscriptionLike;
  listeners: Set<(state: RealtimeChannelState<T>) => void>;
  state: RealtimeChannelState<T>;
  recovering: boolean;
  mergeFn?: ((prev: T | null, incoming: T, envelope: RealtimeEnvelopeDto<T>) => T) | undefined;
}

export interface RealtimeChannelState<T> {
  data: T | null;
  seq: number;
  isLoading: boolean;
  isSimulated: boolean;
  error: Error | null;
  lastUpdatedTsMs: number | null;
}

/**
 * 基于 centrifuge-js 的多频道实时客户端：
 * 自动拉取快照 → 订阅增量 → 按 seq 严格合并 → 断档重拉 → rAF 批量渲染。
 */
export class AlphaLynxRealtimeClient {
  private readonly wsUrl: string;
  private readonly apiClient: AlphaLynxApiClient;
  private readonly centrifugeFactory: (
    wsUrl: string,
    getToken: () => Promise<string>
  ) => CentrifugeLike;
  private readonly scheduleFrame: (cb: () => void) => number;
  private readonly cancelFrame: (handle: number) => void;

  private client: CentrifugeLike | null = null;
  private disconnectGraceTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly entries = new Map<string, ActiveChannelEntry<unknown>>();
  private readonly boundSubscriptions = new WeakSet<ChannelSubscriptionLike>();
  private pendingRenderChannels = new Set<string>();
  private rafHandle: number | null = null;

  public constructor(options: AlphaLynxRealtimeClientOptions) {
    this.wsUrl = options.wsUrl;
    this.apiClient = options.apiClient;
    this.centrifugeFactory =
      options.centrifugeFactory ??
      ((url, getToken) =>
        new Centrifuge(url, {
          getToken,
          minReconnectDelay: 500,
          maxReconnectDelay: 4000,
          timeout: 10000,
        }));
    this.scheduleFrame =
      options.scheduleFrame ??
      ((cb) =>
        typeof globalThis.requestAnimationFrame === "function"
          ? globalThis.requestAnimationFrame(cb)
          : (setTimeout(cb, 16) as unknown as number));
    this.cancelFrame =
      options.cancelFrame ??
      ((handle) => {
        if (typeof globalThis.cancelAnimationFrame === "function") {
          globalThis.cancelAnimationFrame(handle);
        } else {
          clearTimeout(handle);
        }
      });
  }

  private ensureConnected(): CentrifugeLike {
    if (this.client !== null) {
      return this.client;
    }
    useRealtimeConnectionStore.getState().setStatus("connecting");
    const c = this.centrifugeFactory(this.wsUrl, async () => {
      const res = await this.apiClient.issueRealtimeToken([]);
      return res.data.connection_token;
    });
    c.on("connecting", () => {
      if (this.disconnectGraceTimer !== null) {
        clearTimeout(this.disconnectGraceTimer);
        this.disconnectGraceTimer = null;
      }
      useRealtimeConnectionStore.getState().setStatus("connecting");
    });
    c.on("connected", () => {
      if (this.disconnectGraceTimer !== null) {
        clearTimeout(this.disconnectGraceTimer);
        this.disconnectGraceTimer = null;
      }
      useRealtimeConnectionStore.getState().setStatus("connected");
    });
    c.on("disconnected", () => {
      if (this.disconnectGraceTimer !== null) {
        clearTimeout(this.disconnectGraceTimer);
      }
      useRealtimeConnectionStore.getState().setStatus("connecting");
      this.disconnectGraceTimer = setTimeout(() => {
        this.disconnectGraceTimer = null;
        useRealtimeConnectionStore.getState().setStatus("disconnected");
      }, 3500);
    });
    c.connect();
    this.client = c;
    return c;
  }

  public subscribeChannel<T>(
    channel: string,
    listener: (state: RealtimeChannelState<T>) => void,
    mergeFn?: (prev: T | null, incoming: T, envelope: RealtimeEnvelopeDto<T>) => T
  ): () => void {
    const existing = this.entries.get(channel) as ActiveChannelEntry<T> | undefined;
    if (existing !== undefined) {
      if (mergeFn !== undefined) {
        existing.mergeFn = mergeFn;
      }
      existing.listeners.add(listener);
      listener(existing.state);
      return () => {
        this.unsubscribeListener(channel, listener as (s: RealtimeChannelState<unknown>) => void);
      };
    }

    const client = this.ensureConnected();
    const sub =
      client.getSubscription?.(channel) ??
      client.newSubscription(channel, {
        getToken: async () => {
          const res = await this.apiClient.issueRealtimeToken([channel]);
          return res.data.subscription_tokens[channel] ?? "";
        },
      });
    const initialEntry: ActiveChannelEntry<T> = {
      sub,
      listeners: new Set([listener]),
      state: {
        data: null,
        seq: 0,
        isLoading: true,
        isSimulated: false,
        error: null,
        lastUpdatedTsMs: null,
      },
      recovering: false,
      mergeFn,
    };
    this.entries.set(channel, initialEntry as ActiveChannelEntry<unknown>);
    listener(initialEntry.state);

    // 1. 先拉取首屏快照
    void this.fetchSnapshotAndApply(channel);

    // 2. 订阅实时增量并按 seq 合并（每个底层 Subscription 实例仅绑定一次监听，避免切页复用造成监听堆积）
    if (!this.boundSubscriptions.has(sub)) {
      this.boundSubscriptions.add(sub);
      sub.on("publication", (rawCtx) => {
        const ctx = rawCtx as PublicationContext;
        const env = ctx.data as RealtimeEnvelopeDto<T> | undefined;
        if (!env || typeof env.seq !== "number") {
          return;
        }
        const active = this.entries.get(channel) as ActiveChannelEntry<T> | undefined;
        this.handleEnvelope<T>(channel, env, active?.mergeFn);
      });
    }
    sub.subscribe();

    return () => {
      this.unsubscribeListener(channel, listener as (s: RealtimeChannelState<unknown>) => void);
    };
  }

  private async fetchSnapshotAndApply(channel: string): Promise<void> {
    const entry = this.entries.get(channel);
    if (!entry) {
      return;
    }
    try {
      const snapRes = await this.apiClient.getRealtimeSnapshot(channel);
      const snap: ChannelSnapshotDto = snapRes.data;
      const curr = this.entries.get(channel);
      if (!curr) {
        return;
      }
      if (snap.seq >= curr.state.seq || curr.state.data === null) {
        curr.state = {
          ...curr.state,
          data: snap.snapshot,
          seq: snap.seq,
          isLoading: false,
          error: null,
          lastUpdatedTsMs: snap.ts_ms,
        };
        this.scheduleBatchRender(channel);
      }
    } catch (err) {
      const curr = this.entries.get(channel);
      if (curr) {
        curr.state = {
          ...curr.state,
          isLoading: false,
          error: err instanceof Error ? err : new Error(String(err)),
        };
        this.scheduleBatchRender(channel);
      }
    }
  }

  public handleEnvelope<T>(
    channel: string,
    env: RealtimeEnvelopeDto<T>,
    mergeFn?: (prev: T | null, incoming: T, envelope: RealtimeEnvelopeDto<T>) => T
  ): void {
    const entry = this.entries.get(channel) as ActiveChannelEntry<T> | undefined;
    if (!entry) {
      return;
    }
    if (entry.state.seq > 0 && env.seq <= entry.state.seq) {
      return;
    }
    if (entry.state.seq > 0 && env.seq > entry.state.seq + 1 && !entry.recovering) {
      entry.recovering = true;
      useRealtimeConnectionStore.getState().incrementGapRecovery();
      void this.fetchSnapshotAndApply(channel).finally(() => {
        const latest = this.entries.get(channel);
        if (latest) {
          latest.recovering = false;
        }
      });
    }

    const nowMs = Date.now();
    if (typeof env.event_ts_ms === "number" && env.event_ts_ms > 0) {
      useRealtimeConnectionStore.getState().recordLatency(nowMs - env.event_ts_ms, env.event_ts_ms);
    }

    const nextData = mergeFn ? mergeFn(entry.state.data, env.payload, env) : env.payload;
    entry.state = {
      data: nextData,
      seq: env.seq,
      isLoading: false,
      isSimulated: env.is_simulated,
      error: null,
      lastUpdatedTsMs: nowMs,
    };
    this.scheduleBatchRender(channel);
  }

  private scheduleBatchRender(channel: string): void {
    this.pendingRenderChannels.add(channel);
    if (this.rafHandle !== null) {
      return;
    }
    this.rafHandle = this.scheduleFrame(() => {
      this.rafHandle = null;
      this.flushRenderQueue();
    });
  }

  public flushRenderQueue(): void {
    const channels = Array.from(this.pendingRenderChannels);
    this.pendingRenderChannels.clear();
    for (const ch of channels) {
      const entry = this.entries.get(ch);
      if (!entry) {
        continue;
      }
      for (const listener of entry.listeners) {
        listener(entry.state);
      }
    }
  }

  private unsubscribeListener(
    channel: string,
    listener: (state: RealtimeChannelState<unknown>) => void
  ): void {
    const entry = this.entries.get(channel);
    if (!entry) {
      return;
    }
    entry.listeners.delete(listener);
    if (entry.listeners.size === 0) {
      entry.sub.unsubscribe();
      this.client?.removeSubscription?.(entry.sub);
      this.entries.delete(channel);
    }
  }

  public disconnect(): void {
    if (this.disconnectGraceTimer !== null) {
      clearTimeout(this.disconnectGraceTimer);
      this.disconnectGraceTimer = null;
    }
    if (this.rafHandle !== null) {
      this.cancelFrame(this.rafHandle);
      this.rafHandle = null;
    }
    for (const entry of this.entries.values()) {
      entry.sub.unsubscribe();
    }
    this.entries.clear();
    this.pendingRenderChannels.clear();
    if (this.client !== null) {
      this.client.disconnect();
      this.client = null;
    }
    useRealtimeConnectionStore.getState().setStatus("disconnected");
  }
}

export interface UseRealtimeOptions<T> {
  client: AlphaLynxRealtimeClient | null;
  merge?: ((prev: T | null, incoming: T, envelope: RealtimeEnvelopeDto<T>) => T) | undefined;
}

/**
 * React Hook：自动拉取首屏快照、订阅 Centrifugo 增量、seq 断档重拉、rAF 批量更新、卸载自动退订。
 */
export function useRealtime<T = Record<string, unknown>>(
  channel: string | null | undefined,
  options: UseRealtimeOptions<T>
): RealtimeChannelState<T> {
  const { client, merge } = options;
  const [state, setState] = useState<RealtimeChannelState<T>>({
    data: null,
    seq: 0,
    isLoading: Boolean(channel && client),
    isSimulated: false,
    error: null,
    lastUpdatedTsMs: null,
  });

  useEffect(() => {
    if (!channel || !client) {
      return;
    }
    return client.subscribeChannel<T>(channel, setState, merge);
  }, [channel, client, merge]);

  return state;
}

export type { Subscription };
