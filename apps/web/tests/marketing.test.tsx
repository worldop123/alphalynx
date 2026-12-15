// @vitest-environment jsdom
import { UI_MESSAGES } from "@alphalynx/ui";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it } from "vitest";
import robots from "../src/app/robots";
import sitemap from "../src/app/sitemap";
import { AiCouncilFlowDemo } from "../src/components/marketing/AiCouncilFlowDemo";
import { CoreBentoGrid } from "../src/components/marketing/CoreBentoGrid";
import { EarnSchemesComparisonSection } from "../src/components/marketing/EarnSchemesComparisonSection";
import { ExchangeMarquee } from "../src/components/marketing/ExchangeMarquee";
import { FaqAccordion } from "../src/components/marketing/FaqAccordion";
import { HeroSection } from "../src/components/marketing/HeroSection";
import { LiveRadarPreviewSection } from "../src/components/marketing/LiveRadarPreviewSection";
import { MarketingFooter } from "../src/components/marketing/MarketingFooter";
import { MarketingNavbar } from "../src/components/marketing/MarketingNavbar";
import { PricingSection } from "../src/components/marketing/PricingSection";
import { SecuritySection } from "../src/components/marketing/SecuritySection";
import { ShadowTransparencySection } from "../src/components/marketing/ShadowTransparencySection";
import { StatsAndTestimonials } from "../src/components/marketing/StatsAndTestimonials";
import { StrategyCarousel } from "../src/components/marketing/StrategyCarousel";
import { TradingModesTable } from "../src/components/marketing/TradingModesTable";
import {
  BENTO_FEATURES,
  COUNCIL_STAGES,
  DEFAULT_PLATFORM_STATS,
  DEFAULT_TESTIMONIALS,
  EXCHANGES,
  FAQ_ITEMS,
  FORBIDDEN_MARKETING_TERMS,
  MARKETING_COPY,
  PRICING_TIERS,
  SECURITY_PILLARS,
  STRATEGY_CAROUSEL_ITEMS,
  TRADING_MODES_COMPARISON,
} from "../src/lib/marketing/content";
import { compileMdxContent, listMdxCollection, readMdxRaw, scanAllMdxText } from "../src/lib/marketing/mdx";

afterEach(() => {
  cleanup();
});

describe("AlphaLynx marketing compliance, SEO, MDX, and sections", () => {
  it("never contains forbidden guarantee words in copy or MDX content", () => {
    const corpus = [
      JSON.stringify(MARKETING_COPY),
      JSON.stringify(BENTO_FEATURES),
      JSON.stringify(COUNCIL_STAGES),
      JSON.stringify(STRATEGY_CAROUSEL_ITEMS),
      JSON.stringify(TRADING_MODES_COMPARISON),
      JSON.stringify(SECURITY_PILLARS),
      JSON.stringify(PRICING_TIERS),
      JSON.stringify(DEFAULT_PLATFORM_STATS),
      JSON.stringify(DEFAULT_TESTIMONIALS),
      JSON.stringify(FAQ_ITEMS),
      ...scanAllMdxText(),
    ].join("\n");

    for (const badTerm of FORBIDDEN_MARKETING_TERMS) {
      expect(corpus).not.toContain(badTerm);
    }
  });

  it("generates complete sitemap and robots rules covering all public routes", () => {
    const entries = sitemap();
    const urls = entries.map((e) => e.url);
    for (const expectedPath of [
      "/pricing",
      "/strategies",
      "/security",
      "/about",
      "/docs",
      "/docs/quickstart",
      "/blog",
      "/blog/introducing-alphalynx-v1",
      "/legal/terms",
      "/legal/privacy",
      "/legal/risk",
      "/status",
    ]) {
      expect(urls.some((u) => u.endsWith(expectedPath))).toBe(true);
    }

    const r = robots();
    expect(r.sitemap).toContain("/sitemap.xml");
  });

  it("parses and compiles MDX docs and blog entries", async () => {
    const docs = listMdxCollection("docs");
    const posts = listMdxCollection("blog");
    expect(docs.length).toBeGreaterThanOrEqual(4);
    expect(posts.length).toBeGreaterThanOrEqual(3);

    const entry = readMdxRaw("docs", "quickstart");
    expect(entry).not.toBeNull();
    if (entry) {
      const el = await compileMdxContent(entry.rawContent);
      expect(el).toBeTruthy();
    }
  });

  it("renders Hero, Live Radar Preview, Exchanges, Bento, AI Council, and Security with required labels", () => {
    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <MarketingNavbar />
        <HeroSection />
        <LiveRadarPreviewSection />
        <ExchangeMarquee />
        <CoreBentoGrid />
        <AiCouncilFlowDemo />
        <SecuritySection />
        <StatsAndTestimonials />
        <MarketingFooter />
      </NextIntlClientProvider>
    );

    expect(screen.getByText("洞见先机，纪律执行")).toBeTruthy();
    expect(screen.getByTestId("hero-demo-dashboard").textContent).toContain("演示数据");
    expect(screen.getByText("免费用模拟盘开始")).toBeTruthy();
    expect(screen.getByText("Lynx Radar · 实时机会雷达预览")).toBeTruthy();

    for (const ex of EXCHANGES) {
      expect(screen.getAllByText(ex.name).length).toBeGreaterThanOrEqual(1);
    }

    expect(screen.getByTestId("marketing-risk-warning")).toBeTruthy();
    expect(screen.getByText("用户服务协议")).toBeTruthy();
    expect(screen.getByText("隐私保护政策")).toBeTruthy();
    expect(screen.getByText("数字资产量化风险告知书")).toBeTruthy();
  });

  it("supports StrategyCarousel rotation, TradingModesTable exact specs, Pricing toggle, and FAQ accordion", () => {
    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <StrategyCarousel />
        <TradingModesTable />
        <PricingSection />
        <FaqAccordion />
      </NextIntlClientProvider>
    );

    expect(screen.getAllByText(/历史回测不代表未来收益/).length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByRole("button", { name: "Next strategy" }));

    expect(screen.getByText("1x")).toBeTruthy();
    expect(screen.getByText("3x")).toBeTruthy();
    expect(screen.getByText("5x")).toBeTruthy();
    expect(screen.getByText("10x")).toBeTruthy();

    expect(screen.getByTestId("pricing-card-pro").textContent).toContain("$39");
    fireEvent.click(screen.getByText("按月付费"));
    expect(screen.getByTestId("pricing-card-pro").textContent).toContain("$49");

    const secondFaq = screen.getByText(FAQ_ITEMS[1]?.question ?? "");
    fireEvent.click(secondFaq);
    expect(screen.getByText(FAQ_ITEMS[1]?.answer ?? "")).toBeTruthy();
  });

  it("renders 8-Earn-Schemes comparison, Shadow Transparency, and Hyperliquid in ExchangeMarquee", () => {
    render(
      <NextIntlClientProvider locale="zh-CN" messages={UI_MESSAGES["zh-CN"]}>
        <EarnSchemesComparisonSection />
        <ShadowTransparencySection />
        <ExchangeMarquee />
      </NextIntlClientProvider>
    );

    expect(screen.getByText("8 大全谱系赚U方案矩阵")).toBeTruthy();
    expect(screen.getByText("L0 零杠杆固收宝")).toBeTruthy();
    expect(screen.getByText("官方影子盘透明度看板")).toBeTruthy();
    expect(screen.getAllByText("Hyperliquid").length).toBeGreaterThanOrEqual(1);

    const renderedText = document.body.textContent || "";
    for (const badTerm of FORBIDDEN_MARKETING_TERMS) {
      expect(renderedText).not.toContain(badTerm);
    }
  });
});
