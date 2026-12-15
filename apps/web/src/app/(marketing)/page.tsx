import type { Metadata } from "next";
import type { ReactElement } from "react";
import { AiCouncilFlowDemo } from "../../components/marketing/AiCouncilFlowDemo";
import { CoreBentoGrid } from "../../components/marketing/CoreBentoGrid";
import { EarnSchemesComparisonSection } from "../../components/marketing/EarnSchemesComparisonSection";
import { ExchangeMarquee } from "../../components/marketing/ExchangeMarquee";
import { FaqAccordion } from "../../components/marketing/FaqAccordion";
import { HeroSection } from "../../components/marketing/HeroSection";
import { LiveRadarPreviewSection } from "../../components/marketing/LiveRadarPreviewSection";
import { PricingSection } from "../../components/marketing/PricingSection";
import { SecuritySection } from "../../components/marketing/SecuritySection";
import { ShadowTransparencySection } from "../../components/marketing/ShadowTransparencySection";
import { StatsAndTestimonials } from "../../components/marketing/StatsAndTestimonials";
import { StrategyCarousel } from "../../components/marketing/StrategyCarousel";
import { TradingModesTable } from "../../components/marketing/TradingModesTable";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "AlphaLynx · 灵犀 | 洞见先机，纪律执行",
  description:
    "AI 多专家智囊团 + 全市场机会雷达 + Lynx Shield 硬核风控一票否决。非托管加密资产量化交易 SaaS 平台，支持模拟盘零门槛上手与 7×24 自动纪律执行。",
  openGraph: {
    title: "AlphaLynx · 灵犀 | 洞见先机，纪律执行",
    description: "See the Alpha. Trade with Discipline. 非托管 AI 量化交易 SaaS 平台",
    type: "website",
  },
};

/**
 * AlphaLynx · 灵犀 营销官网主落地页（SSG 静态生成 + 公开延迟雷达实时接入）。
 */
export default function MarketingHomePage(): ReactElement {
  return (
    <>
      <HeroSection />
      <LiveRadarPreviewSection />
      <ExchangeMarquee />
      <CoreBentoGrid />
      <EarnSchemesComparisonSection />
      <ShadowTransparencySection />
      <AiCouncilFlowDemo />
      <StrategyCarousel />
      <TradingModesTable />
      <SecuritySection />
      <PricingSection />
      <StatsAndTestimonials />
      <FaqAccordion />
    </>
  );
}
