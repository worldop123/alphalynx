"use client";

import { Badge, cn } from "@alphalynx/ui";
import { Shield } from "lucide-react";
import type { ReactElement } from "react";
import { MARKETING_COPY, TRADING_MODES_COMPARISON } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 7. 交易模式对比表：保守 / 稳健（默认推荐） / 均衡 / 激进，参数严格对齐 PROJECT_SPEC.md。
 */
export function TradingModesTable(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];

  return (
    <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="mb-8">
        <Badge variant="profit">Lynx Shield Discipline</Badge>
        <h2 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">{copy.modesTitle}</h2>
        <p className="mt-1.5 flex items-center gap-1.5 text-sm text-[var(--lynx-text-muted)]">
          <Shield className="h-4 w-4 text-[#16C784]" />
          <span>{copy.modesSub}</span>
        </p>
      </div>

      <div className="lynx-glass overflow-x-auto rounded-2xl p-2 sm:p-4">
        <table className="w-full min-w-[680px] border-collapse text-left text-xs sm:text-sm">
          <thead>
            <tr className="border-b border-[var(--lynx-glass-border)] text-[11px] uppercase tracking-wider text-[var(--lynx-text-muted)]">
              <th className="px-4 py-3">交易模式</th>
              <th className="px-4 py-3">最大杠杆</th>
              <th className="px-4 py-3">单笔风险上限</th>
              <th className="px-4 py-3">日亏损熔断</th>
              <th className="px-4 py-3">总回撤熔断</th>
              <th className="px-4 py-3">允许策略范围</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--lynx-glass-border)]">
            {TRADING_MODES_COMPARISON.map((row) => (
              <tr
                key={row.key}
                className={cn(
                  "transition-colors hover:bg-white/[0.03]",
                  row.recommended && "bg-[#00E5FF]/[0.06]"
                )}
              >
                <td className="px-4 py-3.5 font-bold">
                  <div className="flex items-center gap-2">
                    <span>{row.name}</span>
                    {row.recommended ? <Badge variant="cyan">默认推荐</Badge> : null}
                  </div>
                </td>
                <td className="lynx-mono-num px-4 py-3.5 font-semibold text-[#00E5FF]">
                  {row.maxLeverage}
                </td>
                <td className="lynx-mono-num px-4 py-3.5">{row.perTradeRisk}</td>
                <td className="lynx-mono-num px-4 py-3.5 text-amber-300">{row.dailyCircuit}</td>
                <td className="lynx-mono-num px-4 py-3.5 text-[#EA3943]">
                  {row.totalDrawdownCircuit}
                </td>
                <td className="px-4 py-3.5 text-xs text-[var(--lynx-text-muted)]">
                  {row.allowedStrategies}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
