"use client";

import { useReducedMotion } from "framer-motion";
import type { ReactElement } from "react";
import { EXCHANGES, MARKETING_COPY } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 交易所无限滚动墙：OKX、Binance、Bybit、Bitget、Gate、HTX、KuCoin、Deribit。
 */
export function ExchangeMarquee(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];
  const reduced = useReducedMotion();

  const items = reduced ? EXCHANGES : [...EXCHANGES, ...EXCHANGES];

  return (
    <section
      aria-label="Supported Exchanges"
      className="border-y border-[var(--lynx-glass-border)] bg-black/20 py-8"
    >
      <div className="mx-auto mb-5 max-w-7xl px-4 text-center sm:px-6 lg:px-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-[var(--lynx-text-muted)]">
          {copy.exchangesTitle}
        </p>
      </div>

      <div className="relative overflow-hidden">
        <div
          className={
            reduced
              ? "mx-auto flex max-w-7xl flex-wrap justify-center gap-3 px-4"
              : "flex w-max gap-4 px-4 hover:[animation-play-state:paused] animate-[lynx-marquee_28s_linear_infinite]"
          }
        >
          {items.map((ex, idx) => (
            <div
              key={`${ex.id}-${String(idx)}`}
              className="lynx-glass flex min-w-[180px] items-center gap-3 rounded-xl px-4 py-2.5"
            >
              <svg
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                aria-hidden="true"
                className="shrink-0"
              >
                <rect
                  x="2"
                  y="2"
                  width="20"
                  height="20"
                  rx="6"
                  stroke={ex.color}
                  strokeWidth="1.6"
                  fill="rgba(255,255,255,0.03)"
                />
                <path
                  d="M7 15L10.5 11L13.5 13.5L17 9"
                  stroke={ex.color}
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
              <div>
                <div className="text-sm font-bold tracking-tight">{ex.name}</div>
                <div className="text-[10px] text-[var(--lynx-text-muted)]">{ex.tag}</div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
