"use client";

import { Badge, cn } from "@alphalynx/ui";
import { Check } from "lucide-react";
import Link from "next/link";
import { useState, type ReactElement } from "react";
import { MARKETING_COPY, PRICING_TIERS } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 9. 订阅定价区块：月付/年付切换，Free / Pro（突出推荐档）/ Elite / Team 四档。
 */
export function PricingSection(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];
  const [annual, setAnnual] = useState(true);

  return (
    <section id="pricing" className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="mb-10 flex flex-col items-center text-center">
        <Badge variant="cyan">Flexible Plans</Badge>
        <h2 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">{copy.pricingTitle}</h2>
        <p className="mt-2 max-w-xl text-sm text-[var(--lynx-text-muted)]">{copy.pricingSub}</p>

        <div className="lynx-glass mt-6 inline-flex items-center gap-1 rounded-xl p-1">
          <button
            type="button"
            onClick={() => {
              setAnnual(false);
            }}
            className={cn(
              "rounded-lg px-4 py-1.5 text-xs font-semibold transition-colors",
              !annual
                ? "bg-[#00E5FF] text-[#0A0B0F]"
                : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
            )}
          >
            {copy.monthly}
          </button>
          <button
            type="button"
            onClick={() => {
              setAnnual(true);
            }}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-lg px-4 py-1.5 text-xs font-semibold transition-colors",
              annual
                ? "bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] text-[#0A0B0F]"
                : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
            )}
          >
            <span>{copy.annual}</span>
            <span className="rounded bg-black/20 px-1.5 py-0.5 text-[10px] font-bold">
              {copy.annualSave}
            </span>
          </button>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {PRICING_TIERS.map((tier) => {
          const price = annual ? tier.annualMonthlyUsd : tier.monthlyPriceUsd;
          return (
            <div
              key={tier.id}
              data-testid={`pricing-card-${tier.id}`}
              className={cn(
                "lynx-glass relative flex flex-col justify-between rounded-2xl p-5",
                tier.recommended &&
                  "border-[#00E5FF]/70 bg-gradient-to-b from-[#00E5FF]/10 to-transparent shadow-xl shadow-[#00E5FF]/15"
              )}
            >
              <div>
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-base font-bold">{tier.name}</h3>
                  {tier.recommended ? <Badge variant="cyan">最受欢迎 · 推荐</Badge> : null}
                </div>
                <p className="mt-1.5 text-xs text-[var(--lynx-text-muted)]">{tier.tagline}</p>

                <div className="mt-5 flex items-baseline gap-1">
                  <span className="lynx-mono-num text-3xl font-black text-[var(--lynx-text)]">
                    ${price}
                  </span>
                  <span className="text-xs text-[var(--lynx-text-muted)]">/ 月</span>
                </div>
                {annual && tier.monthlyPriceUsd > 0 ? (
                  <p className="mt-0.5 text-[11px] text-[#16C784]">
                    按年结算（原价 ${tier.monthlyPriceUsd}/月）
                  </p>
                ) : null}

                <ul className="mt-5 space-y-2.5 border-t border-[var(--lynx-glass-border)] pt-4">
                  {tier.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-2 text-xs text-slate-300">
                      <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#16C784]" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>

              <Link
                href={tier.id === "team" ? "/about" : "/register"}
                className={cn(
                  "mt-6 block w-full rounded-xl py-2.5 text-center text-xs font-bold transition-opacity hover:opacity-90",
                  tier.recommended
                    ? "bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] text-[#0A0B0F]"
                    : "border border-[var(--lynx-glass-border)] bg-white/5 text-[var(--lynx-text)] hover:border-[#00E5FF]"
                )}
              >
                {tier.ctaLabel}
              </Link>
            </div>
          );
        })}
      </div>
    </section>
  );
}
