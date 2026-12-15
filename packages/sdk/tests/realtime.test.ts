import { describe, expect, it, vi } from "vitest";

import {
  AlphaLynxApiClient,
  AlphaLynxRealtimeClient,
  formatRealtimeIndicator,
  useRealtimeConnectionStore,
  type CentrifugeLike,
  type ChannelSubscriptionLike,
} from "../src/index";

class MockSubscription implements ChannelSubscriptionLike {
  private readonly handlers = new Map<string, Array<(ctx: unknown) => void>>();
  public unsubscribed = false;

  public on(event: string, listener: (ctx: unknown) => void): void {
    const arr = this.handlers.get(event) ?? [];
    arr.push(listener);
    this.handlers.set(event, arr);
  }

  public subscribe(): void {
    this.unsubscribed = false;
  }

  public unsubscribe(): void {
    this.unsubscribed = true;
  }

  public emit(event: string, ctx: unknown): void {
    for (const h of this.handlers.get(event) ?? []) {
      h(ctx);
    }
  }
}

class MockCentrifuge implements CentrifugeLike {
  private readonly handlers = new Map<string, Array<(ctx: unknown) => void>>();
  public readonly subs = new Map<string, MockSubscription>();

  public on(event: string, listener: (ctx: unknown) => void): void {
    const arr = this.handlers.get(event) ?? [];
    arr.push(listener);
    this.handlers.set(event, arr);
  }

  public connect(): void {
    for (const h of this.handlers.get("connected") ?? []) {
      h({});
    }
  }

  public disconnect(): void {
    for (const h of this.handlers.get("disconnected") ?? []) {
      h({});
    }
  }

  public newSubscription(channel: string): ChannelSubscriptionLike {
    const sub = new MockSubscription();
    this.subs.set(channel, sub);
    return sub;
  }
}

describe("AlphaLynxRealtimeClient", () => {
  it("fetches initial snapshot, batches updates via rAF, recovers on seq gap, and formats status", async () => {
    let snapshotSeq = 2;
    let snapshotLast = "70000";

    const fakeFetch = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (url.includes("/api/v1/realtime/snapshot")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              code: 0,
              message: "OK",
              data: {
                channel: "public:ticker.okx.BTC-USDT",
                seq: snapshotSeq,
                ts_ms: Date.now(),
                snapshot: { last: snapshotLast },
              },
            }),
            { status: 200 }
          )
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            code: 0,
            message: "OK",
            data: {
              connection_token: "conn-jwt",
              subscription_tokens: { "public:ticker.okx.BTC-USDT": "sub-jwt" },
              expires_in_seconds: 3600,
            },
          }),
          { status: 200 }
        )
      );
    });

    const apiClient = new AlphaLynxApiClient({
      baseUrl: "http://localhost:8000",
      fetchImpl: fakeFetch,
      getToken: () => "access-jwt",
    });

    const queuedCallbacks: Array<() => void> = [];
    const centrifugeMock = new MockCentrifuge();
    const rt = new AlphaLynxRealtimeClient({
      wsUrl: "ws://localhost:8000/connection/websocket",
      apiClient,
      centrifugeFactory: () => centrifugeMock,
      scheduleFrame: (cb) => {
        queuedCallbacks.push(cb);
        return queuedCallbacks.length;
      },
      cancelFrame: () => {
        queuedCallbacks.length = 0;
      },
    });
    const flushNextFrame = (): void => {
      const cb = queuedCallbacks.shift();
      cb?.();
    };

    const states: Array<{ last: string | undefined; seq: number }> = [];
    const unsubscribe = rt.subscribeChannel<{ last: string }>(
      "public:ticker.okx.BTC-USDT",
      (st) => {
        states.push({ last: st.data?.last, seq: st.seq });
      }
    );

    // 等待初始快照拉取并入队 rAF 回调
    await vi.waitFor(() => {
      expect(queuedCallbacks.length).toBeGreaterThan(0);
    });
    flushNextFrame();
    expect(states.at(-1)).toEqual({ last: "70000", seq: 2 });
    expect(useRealtimeConnectionStore.getState().status).toBe("connected");

    // 同一 rAF 帧内收到 seq=3 增量并合并刷新
    const sub = centrifugeMock.subs.get("public:ticker.okx.BTC-USDT");
    expect(sub).toBeDefined();
    sub?.emit("publication", {
      data: {
        seq: 3,
        channel: "public:ticker.okx.BTC-USDT",
        event_type: "ticker",
        environment: "live",
        is_simulated: false,
        event_ts_ms: Date.now() - 120,
        published_ts_ms: Date.now(),
        payload: { last: "70100" },
      },
    });
    flushNextFrame();
    expect(states.at(-1)).toEqual({ last: "70100", seq: 3 });

    const indicator = formatRealtimeIndicator(useRealtimeConnectionStore.getState());
    expect(indicator).toContain("🟢 实时");

    // 模拟 seq 断档 (3 -> 6)：自动触发 REST 快照恢复
    snapshotSeq = 6;
    snapshotLast = "70450";
    sub?.emit("publication", {
      data: {
        seq: 6,
        channel: "public:ticker.okx.BTC-USDT",
        event_type: "ticker",
        environment: "live",
        is_simulated: false,
        event_ts_ms: Date.now() - 80,
        published_ts_ms: Date.now(),
        payload: { last: "70450" },
      },
    });
    await vi.waitFor(() => {
      expect(useRealtimeConnectionStore.getState().gapRecoveryCount).toBe(1);
    });
    await vi.waitFor(() => {
      expect(fakeFetch).toHaveBeenCalledTimes(2);
    });
    flushNextFrame();
    flushNextFrame();
    expect(states.at(-1)).toEqual({ last: "70450", seq: 6 });

    // 卸载取消订阅
    unsubscribe();
    expect(sub?.unsubscribed).toBe(true);
    rt.disconnect();
    expect(useRealtimeConnectionStore.getState().status).toBe("disconnected");
  });
});
