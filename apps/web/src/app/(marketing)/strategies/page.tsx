import { Badge } from "@alphalynx/ui";
import { AlertCircle, ArrowRight } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactElement } from "react";
import { StrategyCarousel } from "../../../components/marketing/StrategyCarousel";
import { TradingModesTable } from "../../../components/marketing/TradingModesTable";
import { STRATEGY_CAROUSEL_ITEMS } from "../../../lib/marketing/content";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "策略矩阵与风控模式",
  description:
    "探索 AlphaLynx 事件驱动量化策略库（回测与实盘共享接口），涵盖网格、趋势跟踪、资金费率套利、智能定投与 AI 状态切换。",
};

export default function StrategiesPage(): ReactElement {
  return (
    <div className="mx-auto max-w-7xl px-4 py-12 sm:px-6 lg:px-8">
      <div className="mb-10 max-w-3xl">
        <Badge variant="cyan">Strategy Library</Badge>
        <h1 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">
          回测与实盘同构的全场景量化策略库
        </h1>
        <p className="mt-3 text-sm leading-relaxed text-[var(--lynx-text-muted)]">
          所有策略基于同一套事件驱动 BaseStrategy 接口编写，参数经 Pydantic Schema 校验。上线前必须经过 Lynx Lab 回测与模拟盘门槛核验，并在运行期受 Lynx Shield 实时风控保护。
        </p>
        <div className="mt-4 inline-flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-300">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span>历史回测不代表未来收益；任何策略均可能因极端市场波动产生本金回撤。</span>
        </div>
      </div>

      <StrategyCarousel />

      <div className="mt-10 grid gap-4 md:grid-cols-2">
        {STRATEGY_CAROUSEL_ITEMS.map((item) => (
          <div key={item.code} className="lynx-glass rounded-2xl p-5">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-base font-bold">{item.name}</h2>
              <Badge variant="purple">{item.category}</Badge>
            </div>
            <p className="mt-2 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
              {item.principle}
            </p>
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--lynx-glass-border)] pt-3 text-xs">
              <span className="text-[#00E5FF]">适用行情：{item.regime}</span>
              <Link
                href="/register"
                className="inline-flex items-center gap-1 font-semibold text-[#16C784] hover:underline"
              >
                <span>用模拟盘试跑</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </div>
          </div>
        ))}
      </div>

      <div className="mt-8">
        <TradingModesTable />
      </div>
    </div>
  );
}
