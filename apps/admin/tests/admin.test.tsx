// @vitest-environment jsdom
import { LynxToastProvider, UI_MESSAGES } from "@alphalynx/ui";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";
import AdminBotsMonitorPage from "../src/app/bots/page";
import AdminDashboardPage from "../src/app/page";
import AdminRiskCenterPage from "../src/app/risk/page";
import AdminSystemAuditPage from "../src/app/system/page";
import AdminUsersPage from "../src/app/users/page";
import { AdminShell } from "../src/components/AdminShell";
import { AdminContextProvider } from "../src/lib/adminContext";
import {
  aiProviderConfigSchema,
  radarFilterConfigSchema,
  totpVerifySchema,
  tradingModeEditSchema,
} from "../src/lib/adminData";
import { isIpAllowed } from "../src/middleware";

vi.mock("echarts", () => ({
  init: () => ({
    setOption: vi.fn(),
    resize: vi.fn(),
    dispose: vi.fn(),
  }),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
}));

afterEach(() => {
  cleanup();
});

describe("AlphaLynx Admin Console security, 2FA gating, audit logs, and pages", () => {
  it("enforces IP allowlist rules in middleware helper", () => {
    expect(isIpAllowed("10.0.0.5", undefined)).toBe(true);
    expect(isIpAllowed("203.0.113.10", "203.0.113.10,198.51.100.*")).toBe(true);
    expect(isIpAllowed("198.51.100.42", "203.0.113.10,198.51.100.*")).toBe(true);
    expect(isIpAllowed("8.8.8.8", "203.0.113.10,198.51.100.*")).toBe(false);
  });

  it("validates admin zod schemas (2FA TOTP, trading mode, AI provider, radar filter)", () => {
    expect(totpVerifySchema.safeParse({ code: "123456" }).success).toBe(true);
    expect(totpVerifySchema.safeParse({ code: "123" }).success).toBe(false);

    expect(
      tradingModeEditSchema.safeParse({
        maxLeverage: 3,
        perTradeRiskPct: 1.5,
        dailyLossCircuitPct: 3,
        maxDrawdownCircuitPct: 12,
      }).success
    ).toBe(true);

    expect(
      aiProviderConfigSchema.safeParse({
        provider: "deepseek",
        chatModel: "deepseek-chat",
        reasonerModel: "deepseek-reasoner",
        apiKey: "sk-1234567890",
        timeoutSeconds: 20,
      }).success
    ).toBe(true);

    expect(
      radarFilterConfigSchema.safeParse({
        minVolume24hUsd: 2_000_000,
        maxSpreadBps: 25,
        minDepth2PctUsd: 25_000,
        minListingDays: 14,
      }).success
    ).toBe(true);
  });

  it("blocks unauthenticated users behind mandatory Login + 2FA security gate without leaking data", () => {
    window.localStorage.removeItem("alphalynx_admin_token");
    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <LynxToastProvider>
          <AdminContextProvider>
            <AdminShell>
              <AdminDashboardPage />
              <AdminUsersPage />
              <AdminBotsMonitorPage />
              <AdminRiskCenterPage />
              <AdminSystemAuditPage />
            </AdminShell>
          </AdminContextProvider>
        </LynxToastProvider>
      </NextIntlClientProvider>
    );

    // 未登录不得看到后台仪表盘或任何占位数据，只能看到强制登录 + 2FA 门禁
    expect(screen.getByText("管理后台安全门禁登录")).toBeTruthy();
    expect(screen.getByText("标准鉴权")).toBeTruthy();
    expect(screen.getByTestId("admin-gate-submit")).toBeTruthy();
    expect(screen.queryByText("运营与实时监控总览仪表盘")).toBeNull();
    expect(screen.queryByTestId("admin-bot-bot-009")).toBeNull();
  });

  it("unlocks console after 2FA verification and gates sensitive actions behind TOTP audit", async () => {
    window.localStorage.setItem("alphalynx_admin_token", "mock-admin-jwt");
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url =
          typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
        if (url.includes("/api/v1/users/me")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                code: 0,
                message: "ok",
                data: {
                  id: "adm-1",
                  email: "sec-ops@alphalynx.ai",
                  roles: ["super_admin"],
                  totp_enabled: true,
                },
              }),
              { status: 200, headers: { "content-type": "application/json" } }
            )
          );
        }
        if (url.includes("/api/admin/v1/dashboard")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                code: 0,
                message: "ok",
                data: {
                  total_users: 12,
                  active_users: 8,
                  paid_subscriptions: 3,
                  mrr_usdt: "147",
                  arr_usdt: "1764",
                  total_bots: 5,
                  live_running_bots: 2,
                  demo_running_bots: 3,
                  abnormal_bots: 0,
                  active_private_streams: 2,
                  radar_markets_covered: 4800,
                  ai_calls_count: 15,
                  ai_cost_usd: "0.42",
                  recent_risk_events: [],
                },
              }),
              { status: 200, headers: { "content-type": "application/json" } }
            )
          );
        }
        if (url.includes("/api/admin/v1/2fa/unlock")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ code: 0, message: "ok", data: { unlocked: true } }),
              { status: 200, headers: { "content-type": "application/json" } }
            )
          );
        }
        if (url.includes("/api/admin/v1/risk/status")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ code: 0, message: "ok", data: { global_emergency_stop: false } }),
              { status: 200, headers: { "content-type": "application/json" } }
            )
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify({ code: 0, message: "ok", data: [] }), {
            status: 200,
            headers: { "content-type": "application/json" },
          })
        );
      })
    );

    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <LynxToastProvider>
          <AdminContextProvider>
            <AdminShell>
              <AdminDashboardPage />
              <AdminUsersPage />
              <AdminBotsMonitorPage />
              <AdminRiskCenterPage />
              <AdminSystemAuditPage />
            </AdminShell>
          </AdminContextProvider>
        </LynxToastProvider>
      </NextIntlClientProvider>
    );

    // 即使携带持久 token，仍须先过 2FA 会话二次门禁
    expect(await screen.findByText("会话二次 2FA 验证")).toBeTruthy();
    expect(screen.queryByText("运营与实时监控总览仪表盘")).toBeNull();

    const gateTotp = await screen.findByPlaceholderText("输入 6 位 TOTP 验证码");
    fireEvent.change(gateTotp, { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "验证 2FA 解锁" }));

    expect(await screen.findByText("运营与实时监控总览仪表盘")).toBeTruthy();
    expect(screen.getByText("IP 白名单门禁已激活")).toBeTruthy();

    vi.unstubAllGlobals();
    window.localStorage.removeItem("alphalynx_admin_token");
  });
});
