// @vitest-environment jsdom
import fs from "node:fs";
import path from "node:path";
import { UI_MESSAGES } from "@alphalynx/ui";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AccountsPage from "../src/app/(app)/accounts/page";
import BotsListPage from "../src/app/(app)/bots/page";
import AiCouncilAssistantPage from "../src/app/(app)/council/page";
import DashboardOverviewPage from "../src/app/(app)/dashboard/page";
import DataHubOverviewPage from "../src/app/(app)/datahub/page";
import StrategyHubPage from "../src/app/(app)/hub/page";
import RadarConsolePage from "../src/app/(app)/radar/page";
import RiskLabAndReplayPage from "../src/app/(app)/risk-lab/page";
import TemplatesAndPlaybooksPage from "../src/app/(app)/templates/page";
import VerifiableTrackRecordsPage from "../src/app/(app)/track-records/page";
import VaultsAndSchemesPage from "../src/app/(app)/vaults/page";
import { AppShell } from "../src/components/AppShell";
import { MESSAGES } from "../src/i18n/messages";
import {
  ALL_17_STRATEGIES,
  alertRuleSchema,
  backtestSchema,
  bindCredentialSchema,
  createBotSchema,
  preferencesSchema,
  securityPasswordSchema,
} from "../src/lib/console/data";
import { ConsoleRealtimeProvider } from "../src/lib/realtime/consoleContext";
import { useAppStore } from "../src/store/useAppStore";

vi.mock("echarts", () => ({
  init: () => ({
    setOption: vi.fn(),
    resize: vi.fn(),
    dispose: vi.fn(),
  }),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard",
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ symbol: "BTC-USDT-USDT", id: "bot-001", code: "spot_grid" }),
  useSearchParams: () => new URLSearchParams(),
}));

beforeEach(() => {
  useAppStore.setState({ environment: "demo", onboardingDone: true, unreadNotifications: 2 });
});

afterEach(() => {
  cleanup();
});

function walkFiles(dir: string): string[] {
  if (!fs.existsSync(dir)) {
    return [];
  }
  const results: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkFiles(full));
    } else if (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) {
      results.push(full);
    }
  }
  return results;
}

describe("AlphaLynx (app) console architecture, zod forms, and components", () => {
  it("enforces zero browser polling across all (app) console pages", () => {
    const appDir = path.resolve(__dirname, "../src/app/(app)");
    const files = walkFiles(appDir);
    expect(files.length).toBeGreaterThanOrEqual(10);
    for (const file of files) {
      const code = fs.readFileSync(file, "utf-8");
      expect(code).not.toContain("setInterval(");
    }
  });

  it("includes all 17 strategies with paramSchema and allowedModes", () => {
    expect(ALL_17_STRATEGIES.length).toBe(17);
    for (const s of ALL_17_STRATEGIES) {
      expect(s.paramSchema.length).toBeGreaterThanOrEqual(1);
      expect(s.allowedModes.length).toBeGreaterThanOrEqual(1);
    }
  });

  it("validates all console forms with zod schemas", () => {
    expect(
      bindCredentialSchema.safeParse({
        exchange: "okx",
        env: "demo",
        label: "OKX Demo",
        apiKey: "1234567890abcdef",
        apiSecret: "secret1234567890",
        confirmNoWithdraw: true,
      }).success
    ).toBe(true);
    expect(
      bindCredentialSchema.safeParse({
        exchange: "okx",
        env: "live",
        label: "x",
        apiKey: "short",
        apiSecret: "short",
        confirmNoWithdraw: false,
      }).success
    ).toBe(false);

    expect(
      createBotSchema.safeParse({
        accountId: "acc-1",
        marketType: "linear_perp",
        tradingMode: "steady",
        strategyCode: "trend_following",
        symbol: "BTC/USDT:USDT",
        allocatedCapitalUsdt: 500,
        acceptRiskAck: true,
      }).success
    ).toBe(true);

    expect(
      backtestSchema.safeParse({
        exchange: "okx",
        symbol: "BTC/USDT:USDT",
        strategyCode: "spot_grid",
        timeframe: "15m",
        days: 180,
        initialCapitalUsdt: 10000,
        feeRateBps: 5,
        slippageBps: 2,
      }).success
    ).toBe(true);

    expect(
      alertRuleSchema.safeParse({
        symbol: "BTC/USDT",
        condition: "score_gt",
        threshold: 85,
        channel: "web_push",
      }).success
    ).toBe(true);

    expect(
      securityPasswordSchema.safeParse({
        currentPassword: "OldPassword123",
        newPassword: "NewStrongPassword99",
        confirmPassword: "Mismatch",
      }).success
    ).toBe(false);

    expect(
      preferencesSchema.safeParse({
        timezone: "Asia/Shanghai",
        locale: "zh-CN",
        notifyOrders: true,
        notifyRisk: true,
        notifyRadar: true,
        notifyDigest: false,
      }).success
    ).toBe(true);
  });

  it("renders AppShell with permanent LiveBadge, DemoRibbon, Live/Demo toggle, and OnboardingTour", () => {
    useAppStore.setState({ onboardingDone: false });

    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <ConsoleRealtimeProvider>
          <AppShell>
            <div>Console Body</div>
          </AppShell>
        </ConsoleRealtimeProvider>
      </NextIntlClientProvider>
    );

    expect(screen.getByTestId("lynx-live-badge")).toBeTruthy();
    expect(screen.getByTestId("lynx-demo-ribbon")).toBeTruthy();
    expect(screen.getByTestId("onboarding-tour")).toBeTruthy();

    fireEvent.click(screen.getByText("先逛逛，跳过引导"));
    expect(screen.queryByTestId("onboarding-tour")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "实盘" }));
    expect(screen.queryByTestId("lynx-demo-ribbon")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "模拟盘" }));
    expect(screen.getByTestId("lynx-demo-ribbon")).toBeTruthy();
  });

  it("renders Dashboard, Radar, Accounts, Bots, and Strategy Hub pages interactively", () => {
    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <ConsoleRealtimeProvider>
          <DashboardOverviewPage />
          <RadarConsolePage />
          <AccountsPage />
          <BotsListPage />
          <StrategyHubPage />
        </ConsoleRealtimeProvider>
      </NextIntlClientProvider>
    );

    expect(screen.getByText("资产与机器人总览")).toBeTruthy();
    expect(screen.getByText("目前还没有持仓")).toBeTruthy();
    expect(screen.getByTestId("radar-virtual-table")).toBeTruthy();
    expect(screen.getByText("交易所账户与安全授权")).toBeTruthy();
    expect(screen.getByText("我的交易机器人")).toBeTruthy();
    expect(screen.getByText("Lynx Hub · 策略广场（共 17 套同构策略）")).toBeTruthy();
  });

  it("aligns zh-CN/en/zh-TW translation keys cleanly and renders console modules", () => {
    const zhKeys = Object.keys(MESSAGES["zh-CN"]).sort();
    const enKeys = Object.keys(MESSAGES.en).sort();
    const twKeys = Object.keys(MESSAGES["zh-TW"]).sort();
    expect(zhKeys).toEqual(enKeys);
    expect(zhKeys).toEqual(twKeys);
    for (const k of zhKeys) {
      expect(MESSAGES["zh-CN"][k as keyof typeof MESSAGES["zh-CN"]].trim().length).toBeGreaterThan(0);
      expect(MESSAGES.en[k as keyof typeof MESSAGES["en"]].trim().length).toBeGreaterThan(0);
      expect(MESSAGES["zh-TW"][k as keyof typeof MESSAGES["zh-TW"]].trim().length).toBeGreaterThan(0);
    }

    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <ConsoleRealtimeProvider>
          <VaultsAndSchemesPage />
          <TemplatesAndPlaybooksPage />
          <RiskLabAndReplayPage />
          <DataHubOverviewPage />
          <VerifiableTrackRecordsPage />
          <AiCouncilAssistantPage />
        </ConsoleRealtimeProvider>
      </NextIntlClientProvider>
    );

    expect(screen.getByText(MESSAGES["zh-CN"].vaultsTitle)).toBeTruthy();
    expect(screen.getByText(MESSAGES["zh-CN"].templatesTitle)).toBeTruthy();
    expect(screen.getByText(MESSAGES["zh-CN"].riskLabTitle)).toBeTruthy();
    expect(screen.getByText(MESSAGES["zh-CN"].dataHubTitle)).toBeTruthy();
    expect(screen.getByText(MESSAGES["zh-CN"].trackRecordTitle)).toBeTruthy();
  });
});
