"use client";

import { cn } from "@alphalynx/ui";
import { ChevronDown } from "lucide-react";
import { useState, type ReactElement } from "react";
import { FAQ_ITEMS, MARKETING_COPY } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 11. FAQ 折叠手风琴组件。
 */
export function FaqAccordion(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];
  const [openId, setOpenId] = useState<string | null>(FAQ_ITEMS[0]?.id ?? null);

  return (
    <section id="faq" className="mx-auto max-w-4xl px-4 py-14 sm:px-6 lg:px-8">
      <h2 className="mb-8 text-center text-2xl font-bold tracking-tight sm:text-3xl">
        {copy.faqTitle}
      </h2>

      <div className="space-y-3">
        {FAQ_ITEMS.map((item) => {
          const isOpen = openId === item.id;
          return (
            <div key={item.id} className="lynx-glass overflow-hidden rounded-xl">
              <button
                type="button"
                aria-expanded={isOpen}
                onClick={() => {
                  setOpenId((prev) => (prev === item.id ? null : item.id));
                }}
                className="flex w-full items-center justify-between gap-4 px-5 py-4 text-left text-sm font-semibold hover:bg-white/[0.02]"
              >
                <span>{item.question}</span>
                <ChevronDown
                  className={cn(
                    "h-4 w-4 shrink-0 text-[#00E5FF] transition-transform duration-200",
                    isOpen && "rotate-180"
                  )}
                />
              </button>
              {isOpen ? (
                <div className="border-t border-[var(--lynx-glass-border)] px-5 py-3.5 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                  {item.answer}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </section>
  );
}
