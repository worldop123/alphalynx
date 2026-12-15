"use client";

import { ColorHabitToggle, LynxLogo, ThemeToggle, cn, type UiLocale } from "@alphalynx/ui";
import { Menu, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactElement } from "react";
import { MARKETING_COPY, NAV_ITEMS } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 营销官网顶部吸顶导航栏：滚动后自动切换玻璃拟态背景与描边。
 */
export function MarketingNavbar(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const setLocale = useAppStore((s) => s.setLocale);
  const copy = MARKETING_COPY[locale];

  const [scrolled, setScrolled] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    const onScroll = (): void => {
      setScrolled(window.scrollY > 18);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
    };
  }, []);

  return (
    <header
      data-testid="marketing-navbar"
      className={cn(
        "sticky top-0 z-40 transition-all duration-300",
        scrolled
          ? "lynx-glass border-b border-[var(--lynx-glass-border)] shadow-lg shadow-black/20"
          : "border-b border-transparent bg-transparent"
      )}
    >
      <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-3.5 sm:px-6 lg:px-8">
        <Link href="/" className="shrink-0">
          <LynxLogo variant="color" size={34} />
        </Link>

        <nav aria-label="Primary navigation" className="hidden items-center gap-7 md:flex">
          {NAV_ITEMS.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className="text-sm font-medium text-[var(--lynx-text-muted)] transition-colors hover:text-[#00E5FF]"
            >
              {item.label[locale]}
            </Link>
          ))}
        </nav>

        <div className="hidden items-center gap-2.5 md:flex">
          <select
            aria-label="Language"
            value={locale}
            onChange={(e) => {
              setLocale(e.target.value as UiLocale);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/20 px-2.5 py-1.5 text-xs text-[var(--lynx-text)] focus:border-[#00E5FF] focus:outline-none"
          >
            <option value="zh-CN">简体中文</option>
            <option value="en">English</option>
            <option value="zh-TW">繁體中文</option>
          </select>
          <ColorHabitToggle />
          <ThemeToggle />
          <Link
            href="/login"
            prefetch={false}
            className="rounded-lg px-3 py-1.5 text-sm font-medium text-[var(--lynx-text-muted)] transition-colors hover:text-[var(--lynx-text)]"
          >
            {copy.navLogin}
          </Link>
          <Link
            href="/register"
            prefetch={false}
            className="rounded-lg bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-sm font-bold text-[#0A0B0F] shadow-lg shadow-[#00E5FF]/20 transition-opacity hover:opacity-90"
          >
            {copy.navCta}
          </Link>
        </div>

        <button
          type="button"
          aria-label="Toggle menu"
          onClick={() => {
            setMobileOpen((prev) => !prev);
          }}
          className="rounded-lg border border-[var(--lynx-glass-border)] p-2 text-[var(--lynx-text)] md:hidden"
        >
          {mobileOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
        </button>
      </div>

      {mobileOpen ? (
        <div className="lynx-glass border-t border-[var(--lynx-glass-border)] px-4 pb-5 pt-3 md:hidden">
          <nav className="flex flex-col gap-3">
            {NAV_ITEMS.map((item) => (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => {
                  setMobileOpen(false);
                }}
                className="rounded-lg px-2 py-1.5 text-sm font-medium text-[var(--lynx-text)] hover:bg-white/5"
              >
                {item.label[locale]}
              </Link>
            ))}
          </nav>
          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-[var(--lynx-glass-border)] pt-3">
            <select
              aria-label="Mobile Language"
              value={locale}
              onChange={(e) => {
                setLocale(e.target.value as UiLocale);
              }}
              className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/30 px-2.5 py-1.5 text-xs"
            >
              <option value="zh-CN">简体中文</option>
              <option value="en">English</option>
              <option value="zh-TW">繁體中文</option>
            </select>
            <ColorHabitToggle />
          <ThemeToggle />
            <Link
              href="/login"
              onClick={() => {
                setMobileOpen(false);
              }}
              className="rounded-lg border border-[var(--lynx-glass-border)] px-3 py-1.5 text-xs font-medium"
            >
              {copy.navLogin}
            </Link>
            <Link
              href="/register"
              onClick={() => {
                setMobileOpen(false);
              }}
              className="rounded-lg bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-3.5 py-1.5 text-xs font-bold text-[#0A0B0F]"
            >
              {copy.navCta}
            </Link>
          </div>
        </div>
      ) : null}
    </header>
  );
}
