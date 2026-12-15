import type { Metadata } from "next";
import type { ReactElement } from "react";
import { FaqAccordion } from "../../../components/marketing/FaqAccordion";
import { PricingSection } from "../../../components/marketing/PricingSection";
import { TradingModesTable } from "../../../components/marketing/TradingModesTable";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "订阅定价方案",
  description: "Free、Pro、Elite、Team 四档透明定价，支持按月或按年付费，永久提供模拟盘免费体验。",
};

export default function PricingPage(): ReactElement {
  return (
    <div className="pt-6">
      <PricingSection />
      <TradingModesTable />
      <FaqAccordion />
    </div>
  );
}
