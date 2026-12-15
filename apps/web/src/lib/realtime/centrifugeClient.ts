"use client";

import { AlphaLynxApiClient, resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import { Centrifuge } from "centrifuge";

export interface RealtimeMessageEnvelope {
  seq: number;
  channel: string;
  event_type: string;
  environment: string;
  is_simulated: boolean;
  event_ts_ms: number;
  published_ts_ms: number;
  payload: Record<string, unknown>;
}

/**
 * 浏览器端实时订阅客户端（基于 centrifuge-js，严禁轮询）。
 * 内置序列号断档检测（断档自动触发快照恢复回调）与端到端延迟统计。
 */
export class LynxRealtimeClient {
  private centrifuge: Centrifuge | null = null;
  private readonly seqByChannel = new Map<string, number>();

  public connect(options: {
    wsUrl: string;
    connectionToken: string;
    channels: string[];
    subscriptionTokens: Record<string, string>;
    onStateChange: (state: "connected" | "connecting" | "reconnecting" | "disconnected") => void;
    onMessage: (env: RealtimeMessageEnvelope, latencyMs: number) => void;
    onSeqGap: (channel: string, expectedSeq: number, actualSeq: number) => void;
  }): void {
    this.disconnect();
    options.onStateChange("connecting");

    const client = new Centrifuge(options.wsUrl, {
      token: options.connectionToken,
    });

    client.on("connected", () => {
      options.onStateChange("connected");
    });
    client.on("connecting", () => {
      options.onStateChange("reconnecting");
    });
    client.on("disconnected", () => {
      options.onStateChange("disconnected");
    });

    for (const channel of options.channels) {
      const subToken = options.subscriptionTokens[channel];
      const sub = client.newSubscription(channel, subToken ? { token: subToken } : undefined);
      sub.on("publication", (ctx) => {
        const data = ctx.data as RealtimeMessageEnvelope | undefined;
        if (!data || typeof data.seq !== "number") {
          return;
        }
        const prev = this.seqByChannel.get(channel) ?? 0;
        if (prev > 0 && data.seq > prev + 1) {
          options.onSeqGap(channel, prev + 1, data.seq);
        }
        this.seqByChannel.set(channel, data.seq);
        const latencyMs = Math.max(0, Date.now() - (data.published_ts_ms || Date.now()));
        options.onMessage(data, latencyMs);
      });
      sub.subscribe();
    }

    client.connect();
    this.centrifuge = client;
  }

  public disconnect(): void {
    if (this.centrifuge) {
      this.centrifuge.disconnect();
      this.centrifuge = null;
    }
    this.seqByChannel.clear();
  }
}

export function createBrowserApiClient(getToken: () => string | null): AlphaLynxApiClient {
  const baseUrl = resolveRuntimeApiOrigin();
  return new AlphaLynxApiClient({ baseUrl, getToken });
}
