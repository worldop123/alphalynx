"use client";

import { LynxThemeProvider, LynxToastProvider, UI_MESSAGES, type UiLocale } from "@alphalynx/ui";
import { NextIntlClientProvider } from "next-intl";
import { createContext, useContext, useMemo, useState, type ReactElement, type ReactNode } from "react";
import { AdminContextProvider } from "../lib/adminContext";

interface AdminLocaleContextValue {
  locale: UiLocale;
  setLocale: (next: UiLocale) => void;
}

const AdminLocaleContext = createContext<AdminLocaleContextValue>({
  locale: "zh-CN",
  setLocale: () => undefined,
});

export function useAdminLocale(): AdminLocaleContextValue {
  return useContext(AdminLocaleContext);
}

export function AdminProviders({ children }: { children: ReactNode }): ReactElement {
  const [locale, setLocale] = useState<UiLocale>("zh-CN");
  const localeCtxValue = useMemo(() => ({ locale, setLocale }), [locale]);

  return (
    <AdminLocaleContext.Provider value={localeCtxValue}>
      <NextIntlClientProvider locale={locale} messages={UI_MESSAGES[locale]} timeZone="UTC">
        <LynxThemeProvider defaultTheme="dark">
          <LynxToastProvider>
            <AdminContextProvider>{children}</AdminContextProvider>
          </LynxToastProvider>
        </LynxThemeProvider>
      </NextIntlClientProvider>
    </AdminLocaleContext.Provider>
  );
}
