"use client";

import type { WsConnectionState } from "@alphalynx/ui";
import { create } from "zustand";
import type { AppLocale } from "../i18n/messages";

const ONBOARDING_STORAGE_KEY = "alphalynx_onboarding_done";
const SIDEBAR_STORAGE_KEY = "alphalynx_sidebar_collapsed";
const LOCALE_STORAGE_KEY = "alphalynx_locale";

export interface PageContextInfo {
  route: string;
  title: string;
  symbol?: string;
  botId?: string;
}

export interface AppStoreState {
  locale: AppLocale;
  timezone: string;
  accessToken: string | null;
  userEmail: string | null;
  userId: string;
  userRoles: string[];
  environment: "live" | "demo" | "testnet" | "shadow";
  wsState: WsConnectionState;
  wsLatencyMs: number | null;
  lastSeq: number | null;
  activeSymbol: string;
  xiaoLingOpen: boolean;
  sidebarCollapsed: boolean;
  onboardingDone: boolean;
  watchlist: string[];
  unreadNotifications: number;
  pageContext: PageContextInfo;

  setLocale: (locale: AppLocale) => void;
  setTimezone: (tz: string) => void;
  setSession: (
    token: string | null,
    email?: string | null,
    userId?: string,
    roles?: string[]
  ) => void;
  setEnvironment: (env: "live" | "demo" | "testnet" | "shadow") => void;
  setRealtimeStatus: (
    state: WsConnectionState,
    latencyMs: number | null,
    seq?: number | null
  ) => void;
  setActiveSymbol: (symbol: string) => void;
  setXiaoLingOpen: (open: boolean) => void;
  setSidebarCollapsed: (collapsed: boolean) => void;
  setOnboardingDone: (done: boolean) => void;
  setPageContext: (ctx: PageContextInfo) => void;
  toggleWatchlist: (symbol: string) => void;
  markAllNotificationsRead: () => void;
}

export const useAppStore = create<AppStoreState>((set) => ({
  locale: "zh-CN",
  timezone: "Asia/Shanghai",
  accessToken: null,
  userEmail: null,
  userId: "",
  userRoles: [],
  environment: "shadow",
  wsState: "disconnected",
  wsLatencyMs: null,
  lastSeq: null,
  activeSymbol: "BTC/USDT:USDT",
  xiaoLingOpen: false,
  sidebarCollapsed: false,
  onboardingDone: true,
  watchlist: ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"],
  unreadNotifications: 0,
  pageContext: { route: "/dashboard", title: "总览终端" },

  setLocale: (locale) => {
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
        document.documentElement.lang = locale;
      } catch {
        // ignore storage access errors
      }
    }
    set({ locale });
  },
  setTimezone: (timezone) => {
    set({ timezone });
  },
  setSession: (accessToken, email, userId, roles) => {
    if (typeof window !== "undefined") {
      if (accessToken) {
        window.localStorage.setItem("alphalynx_access_token", accessToken);
      } else {
        window.localStorage.removeItem("alphalynx_access_token");
        window.localStorage.removeItem("alphalynx_refresh_token");
      }
    }
    set((prev) => ({
      accessToken,
      userEmail: email === undefined ? prev.userEmail : email,
      userId: userId ?? (accessToken ? prev.userId : ""),
      userRoles: roles ?? (accessToken ? prev.userRoles : []),
    }));
  },
  setEnvironment: (environment) => {
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem("alphalynx_environment", environment);
      } catch {
        // ignore storage access errors
      }
    }
    set({ environment });
  },
  setRealtimeStatus: (wsState, wsLatencyMs, seq) => {
    set((prev) => ({
      wsState,
      wsLatencyMs,
      lastSeq: seq === undefined ? prev.lastSeq : seq,
    }));
  },
  setActiveSymbol: (activeSymbol) => {
    set({ activeSymbol });
  },
  setXiaoLingOpen: (xiaoLingOpen) => {
    set({ xiaoLingOpen });
  },
  setSidebarCollapsed: (sidebarCollapsed) => {
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(sidebarCollapsed));
      } catch {
        // ignore
      }
    }
    set({ sidebarCollapsed });
  },
  setOnboardingDone: (onboardingDone) => {
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(ONBOARDING_STORAGE_KEY, String(onboardingDone));
      } catch {
        // ignore
      }
    }
    set({ onboardingDone });
  },
  setPageContext: (pageContext) => {
    set({ pageContext });
  },
  toggleWatchlist: (symbol) => {
    set((prev) => ({
      watchlist: prev.watchlist.includes(symbol)
        ? prev.watchlist.filter((item) => item !== symbol)
        : [...prev.watchlist, symbol],
    }));
  },
  markAllNotificationsRead: () => {
    set({ unreadNotifications: 0 });
  },
}));
