// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { LiveBadge } from "@alphalynx/ui";
import { afterEach, describe, expect, it } from "vitest";
import { computeExchangeLiveBadgeState } from "../src/lib/realtime/consoleContext";

afterEach(() => {
  cleanup();
});

describe("SSOT honest realtime status and source badges", () => {
  it("renders honest red/amber alert message on LiveBadge when exchange private stream disconnects", () => {
    const { rerender } = render(
      <LiveBadge
        state="disconnected"
        latencyMs={12}
        labelOverride="OKX 模拟盘连接中断 · 数据停留在 18 秒前"
      />
    );
    const badge = screen.getByTestId("lynx-live-badge");
    expect(badge.textContent).toContain("OKX 模拟盘连接中断 · 数据停留在 18 秒前");
    expect(badge.className).toContain("text-[#EA3943]");
    expect(badge.textContent).not.toBe("实时");

    rerender(
      <LiveBadge
        state="reconnecting"
        latencyMs={12}
        labelOverride="BINANCE 模拟盘连接中断，正在重连 · 数据停留在 5 秒前"
      />
    );
    expect(badge.textContent).toContain("正在重连 · 数据停留在 5 秒前");
    expect(badge.className).toContain("text-amber-400");
  });

  it("shows green Live status only when both platform and exchange streams are healthy", () => {
    render(<LiveBadge state="connected" latencyMs={24} />);
    const badge = screen.getByTestId("lynx-live-badge");
    expect(badge.className).toContain("text-[#16C784]");
    expect(badge.textContent).toContain("24ms");
  });

  it("keeps LiveBadge green when primary OKX live/demo is connected while standby placeholders reconnect, and alerts immediately if OKX itself drops", () => {
    const healthyLive = computeExchangeLiveBadgeState({
      status: "connected",
      environment: "live",
      nowTickMs: 1_700_000_010_000,
      exchangeHealthList: [
        { account_id: "okx-live", exchange: "okx", env: "live", label: "OKX 实盘主账户", ws_status: "connected", is_standby: false },
        { account_id: "bn-standby", exchange: "binance", env: "live", label: "Binance Live 实盘（仅加密托管待命）", ws_status: "reconnecting", is_standby: true },
      ],
    });
    expect(healthyLive.wsBadgeState).toBe("connected");
    expect(healthyLive.wsStatusDetail).toBeNull();

    const droppedLive = computeExchangeLiveBadgeState({
      status: "connected",
      environment: "live",
      nowTickMs: 1_700_000_010_000,
      exchangeHealthList: [
        { account_id: "okx-live", exchange: "okx", env: "live", label: "OKX 实盘主账户", ws_status: "reconnecting", last_msg_ts_ms: 1_700_000_000_000, is_standby: false },
      ],
    });
    expect(droppedLive.wsBadgeState).toBe("reconnecting");
    expect(droppedLive.wsStatusDetail).toContain("OKX 实盘连接中断");
  });
});
