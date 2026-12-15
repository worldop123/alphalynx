"use client";

import { Badge, Button, cn } from "@alphalynx/ui";
import { AlertCircle, ChevronLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import { useState, type ReactElement } from "react";
import { MARKETING_COPY, STRATEGY_CAROUSEL_ITEMS } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 6. 策略展示轮播组件：展示原理、适用行情、风险等级，并强制标注“历史回测不代表未来收益”。
 */
export function StrategyCarousel(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];
  const [startIdx, setStartIdx] = useState(0);

  const visibleCount = 3;
  const total = STRATEGY_CAROUSEL_ITEMS.length;
  const visibleItems = Array.from({ length: visibleCount }, (_, offset) => {
    const idx = (startIdx + offset) % total;
    return STRATEGY_CAROUSEL_ITEMS[idx];
  }).filter((item): item is (typeof STRATEGY_CAROUSEL_ITEMS)[number] => item !== undefined);

  return (
    <section id="strategies" className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <Badge variant="cyan">Event-Driven Strategy Matrix</Badge>
          <h2 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">
            {copy.strategiesTitle}
          </h2>
          <p className="mt-1.5 flex items-center gap-1.5 text-xs text-amber-300">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            <span>{copy.strategiesDisclaimer}</span>
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            aria-label="Previous strategy"
            onClick={() => {
              setStartIdx((prev) => (prev - 1 + total) % total);
            }}
          >
            <ChevronLeft className="h-4 w-4" />
          </Button>
          <Button
            variant="outline"
            size="sm"
            aria-label="Next strategy"
            onClick={() => {
              setStartIdx((prev) => (prev + 1) % total);
            }}
          >
            <ChevronRight className="h-4 w-4" />
          </Button>
          <Link
            href="/strategies"
            className="ml-1 rounded-lg border border-[var(--lynx-glass-border)] px-3 py-1.5 text-xs font-medium hover:border-[#00E5FF]"
          >
            查看全部策略
          </Link>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        {visibleItems.map((strat) => (
          <div
            key={strat.code}
            className="lynx-glass flex flex-col justify-between rounded-2xl p-5 transition-colors hover:border-[#00E5FF]/50"
          >
            <div>
              <div className="flex items-center justify-between gap-2">
                <Badge variant="purple">{strat.category}</Badge>
                <Badge
                  variant={
                    strat.riskLevel === "低"
                      ? "profit"
                      : strat.riskLevel === "中"
                        ? "cyan"
                        : "warning"
                  }
                >
                  风险等级：{strat.riskLevel}
                </Badge>
              </div>
              <h3 className="mt-3 text-base font-bold">{strat.name}</h3>
              <p className="mt-1 text-xs text-[#00E5FF]">适用行情：{strat.regime}</p>
              <p className="mt-2.5 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                {strat.principle}
              </p>
            </div>

            <div className="mt-5 space-y-3 border-t border-[var(--lynx-glass-border)] pt-4">
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="rounded-lg bg-black/25 p-2">
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">样本回测收益</div>
                  <div className="lynx-mono-num text-sm font-bold text-[#16C784]">
                    {strat.sampleReturnPct}
                  </div>
                </div>
                <div className="rounded-lg bg-black/25 p-2">
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">最大回撤</div>
                  <div className="lynx-mono-num text-sm font-bold text-[#EA3943]">
                    {strat.sampleMaxDdPct}
                  </div>
                </div>
                <div className="rounded-lg bg-black/25 p-2">
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">夏普比率</div>
                  <div className="lynx-mono-num text-sm font-bold text-[var(--lynx-text)]">
                    {strat.sampleSharpe}
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--lynx-text-muted)]">
                <span>支持模式：{strat.recommendedModes.join(" / ")}</span>
                <span className={cn("text-amber-300/90")}>历史回测不代表未来收益</span>
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
