"use client";

import { Badge } from "@alphalynx/ui";
import { Quote } from "lucide-react";
import type { ReactElement } from "react";
import {
  DEFAULT_PLATFORM_STATS,
  DEFAULT_TESTIMONIALS,
  MARKETING_COPY,
  type ConfigurableStatItem,
  type ConfigurableTestimonial,
} from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 10. 平台统计条与用户评价区块（支持通过 props 注入后台配置数据，默认使用内置可配置占位数据）。
 */
export function StatsAndTestimonials({
  stats = DEFAULT_PLATFORM_STATS,
  testimonials = DEFAULT_TESTIMONIALS,
}: {
  stats?: ConfigurableStatItem[];
  testimonials?: ConfigurableTestimonial[];
}): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];

  return (
    <section className="mx-auto max-w-7xl space-y-14 px-4 py-14 sm:px-6 lg:px-8">
      {/* 后台可配置数据统计条 */}
      <div>
        <p className="mb-4 text-center text-xs font-semibold uppercase tracking-wider text-[var(--lynx-text-muted)]">
          {copy.statsTitle}
        </p>
        <div className="lynx-glass grid gap-4 rounded-2xl p-6 sm:grid-cols-2 lg:grid-cols-4">
          {stats.map((stat) => (
            <div key={stat.id} className="space-y-1 border-l-2 border-[#00E5FF]/50 pl-4">
              <div className="lynx-mono-num text-2xl font-black text-[#00E5FF] sm:text-3xl">
                {stat.value}
              </div>
              <div className="text-xs font-semibold">{stat.label}</div>
              <div className="text-[11px] text-[var(--lynx-text-muted)]">{stat.note}</div>
            </div>
          ))}
        </div>
      </div>

      {/* 后台可配置用户评价占位展示 */}
      <div>
        <div className="mb-6 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xl font-bold sm:text-2xl">{copy.testimonialsTitle}</h2>
          <Badge variant="default">后台 CMS 可配置文案</Badge>
        </div>

        <div className="grid gap-4 md:grid-cols-3">
          {testimonials.map((item) => (
            <div
              key={item.id}
              className="lynx-glass flex flex-col justify-between rounded-2xl p-5"
            >
              <div>
                <div className="mb-3 flex items-center justify-between">
                  <Quote className="h-4 w-4 text-[#7C3AED]" />
                  <Badge variant="purple">{item.tag}</Badge>
                </div>
                <p className="text-xs leading-relaxed text-slate-300">“{item.quote}”</p>
              </div>
              <div className="mt-4 border-t border-[var(--lynx-glass-border)] pt-3">
                <div className="text-xs font-bold">{item.author}</div>
                <div className="text-[11px] text-[var(--lynx-text-muted)]">{item.role}</div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
