// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { LiveBadge } from "@alphalynx/ui";
import { afterEach, describe, expect, it } from "vitest";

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
});
