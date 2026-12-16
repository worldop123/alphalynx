"use client";

import { resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import { LynxThemeProvider, LynxToastProvider, UI_MESSAGES } from "@alphalynx/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NextIntlClientProvider } from "next-intl";
import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { useAppStore } from "../store/useAppStore";

export function Providers({ children }: { children: ReactNode }): ReactElement {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            refetchOnWindowFocus: false,
            retry: 1,
          },
        },
      })
  );

  const locale = useAppStore((s) => s.locale);
  const setLocale = useAppStore((s) => s.setLocale);
  const setEnvironment = useAppStore((s) => s.setEnvironment);

  // Hydrate persisted locale, environment and tenant theme variables
  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    try {
      const savedLoc = window.localStorage.getItem("alphalynx_locale");
      if (savedLoc === "zh-CN" || savedLoc === "en" || savedLoc === "zh-TW") {
        setLocale(savedLoc);
      }
      const savedEnv = window.localStorage.getItem("alphalynx_environment");
      if (savedEnv === "live" || savedEnv === "demo" || savedEnv === "testnet" || savedEnv === "shadow") {
        setEnvironment(savedEnv);
      }
    } catch {
      // ignore storage access errors
    }
    if ("serviceWorker" in navigator) {
      void navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
    const apiBase = resolveRuntimeApiOrigin();
    void fetch(`${apiBase}/api/v1/tenant/theme`)
      .then((r) => (r.ok ? (r.json() as Promise<{ data?: { theme?: Record<string, string> } }>) : null))
      .then((res) => {
        const theme = res?.data?.theme;
        if (theme && typeof document !== "undefined") {
          if (theme.primary) {
            document.documentElement.style.setProperty("--lynx-primary", theme.primary);
          }
          if (theme.secondary) {
            document.documentElement.style.setProperty("--lynx-secondary", theme.secondary);
          }
          if (theme.accent) {
            document.documentElement.style.setProperty("--lynx-accent", theme.accent);
          }
        }
      })
      .catch(() => {});
  }, []);

  return (
    <NextIntlClientProvider locale={locale} messages={UI_MESSAGES[locale]} timeZone="UTC">
      <LynxThemeProvider defaultTheme="dark">
        <LynxToastProvider>
          <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
        </LynxToastProvider>
      </LynxThemeProvider>
    </NextIntlClientProvider>
  );
}
