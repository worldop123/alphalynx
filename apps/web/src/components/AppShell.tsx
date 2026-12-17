"use client";

import { ColorHabitToggle, DemoRibbon, LiveBadge, LynxLogo, ThemeToggle, cn } from "@alphalynx/ui";
import {
  Activity,
  Bell,
  Blocks,
  BookOpen,
  Bot,
  Building2,
  ChevronLeft,
  ChevronRight,
  Code2,
  Compass,
  Cpu,
  CreditCard,
  Crown,
  Database,
  FileBarChart,
  FlaskConical,
  Gift,
  KeyRound,
  Layers,
  Menu,
  PlusCircle,
  Radar,
  Search,
  Settings,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Terminal,
  TrendingUp,
  User,
  Vault,
  X,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactElement, type ReactNode } from "react";
import { CommandPalette } from "./CommandPalette";
import { useConsoleRealtime } from "../lib/realtime/consoleContext";
import { type AppLocale } from "../i18n/messages";
import { useAppStore } from "../store/useAppStore";
import { OnboardingTour } from "./OnboardingTour";
import { XiaoLingDrawer } from "./XiaoLingDrawer";

const NAV_GROUPS: Array<{
  title: Record<AppLocale, string>;
  items: Array<{ href: string; label: Record<AppLocale, string>; icon: LucideIcon }>;
}> = [
  {
    title: { "zh-CN": "交易与方案", en: "Trading & Vaults", "zh-TW": "交易與方案" },
    items: [
      { href: "/dashboard", label: { "zh-CN": "总览终端", en: "Dashboard", "zh-TW": "總覽終端" }, icon: Activity },
      { href: "/vaults", label: { "zh-CN": "资金仓 & 8 大方案", en: "Vaults & Schemes", "zh-TW": "資金倉 & 8 大方案" }, icon: Vault },
      { href: "/templates", label: { "zh-CN": "模板与剧本中心", en: "Templates & Playbooks", "zh-TW": "模板與劇本中心" }, icon: Sparkles },
      { href: "/terminal", label: { "zh-CN": "智能终端 Terminal", en: "Trading Terminal", "zh-TW": "智能終端 Terminal" }, icon: Terminal },
      { href: "/guard", label: { "zh-CN": "仓位守护 Guard", en: "Position Guard", "zh-TW": "倉位守護 Guard" }, icon: Shield },
      { href: "/radar", label: { "zh-CN": "机会雷达 Radar", en: "Market Radar", "zh-TW": "機會雷達 Radar" }, icon: Radar },
      { href: "/markets/BTC-USDT-USDT", label: { "zh-CN": "币种详情", en: "Market Detail", "zh-TW": "幣種詳情" }, icon: TrendingUp },
      { href: "/accounts", label: { "zh-CN": "交易所账户 API", en: "Exchange APIs", "zh-TW": "交易所帳戶 API" }, icon: KeyRound },
    ],
  },
  {
    title: { "zh-CN": "风控、回测与数据", en: "Risk, Lab & DataHub", "zh-TW": "風控、回測與數據" },
    items: [
      { href: "/bots", label: { "zh-CN": "机器人列表", en: "Trading Bots", "zh-TW": "機器人列表" }, icon: Bot },
      { href: "/bots/create", label: { "zh-CN": "创建机器人向导", en: "Create Bot Wizard", "zh-TW": "建立機器人精靈" }, icon: PlusCircle },
      { href: "/risk-lab", label: { "zh-CN": "组合 VaR & 回放练兵", en: "VaR & Replay Lab", "zh-TW": "組合 VaR & 回放練兵" }, icon: ShieldAlert },
      { href: "/datahub", label: { "zh-CN": "数据中心 2.0", en: "DataHub & News", "zh-TW": "數據中心 2.0" }, icon: Database },
      { href: "/automation", label: { "zh-CN": "条件自动化 IF→THEN", en: "Automation Rules", "zh-TW": "條件自動化 IF→THEN" }, icon: Cpu },
      { href: "/lab", label: { "zh-CN": "回测中心 Lab", en: "Backtest Lab", "zh-TW": "回測中心 Lab" }, icon: FlaskConical },
      { href: "/lab/blocks", label: { "zh-CN": "积木策略编辑器", en: "Block Strategy Builder", "zh-TW": "積木策略編輯器" }, icon: Blocks },
      { href: "/hub", label: { "zh-CN": "策略社区 Hub", en: "Strategy Hub", "zh-TW": "策略社群 Hub" }, icon: Layers },
      { href: "/track-records", label: { "zh-CN": "防篡改业绩见证", en: "Track Records", "zh-TW": "防竄改業績見證" }, icon: ShieldCheck },
    ],
  },
  {
    title: { "zh-CN": "AI 与报告", en: "AI & Briefings", "zh-TW": "AI 與報告" },
    items: [
      { href: "/council", label: { "zh-CN": "AI 智囊团 & 小灵", en: "AI Council & XiaoLing", "zh-TW": "AI 智囊團 & 小靈" }, icon: Compass },
      { href: "/coach", label: { "zh-CN": "AI 早晚报与交易教练", en: "AI Coach", "zh-TW": "AI 早晚報與交易教練" }, icon: TrendingUp },
      { href: "/reports", label: { "zh-CN": "AI 复盘报告", en: "AI Reviews", "zh-TW": "AI 複盤報告" }, icon: FileBarChart },
      { href: "/journal", label: { "zh-CN": "交易日记与税务导出", en: "Journal & Tax Export", "zh-TW": "交易日記與稅務匯出" }, icon: BookOpen },
    ],
  },
  {
    title: { "zh-CN": "账户与开放能力", en: "Account & Open API", "zh-TW": "帳戶與開放能力" },
    items: [
      { href: "/notifications", label: { "zh-CN": "通知中心", en: "Notifications", "zh-TW": "通知中心" }, icon: Bell },
      { href: "/billing", label: { "zh-CN": "订阅与账单", en: "Billing & Plans", "zh-TW": "訂閱與帳單" }, icon: CreditCard },
      { href: "/referrals", label: { "zh-CN": "邀请返佣", en: "Referrals", "zh-TW": "邀請返佣" }, icon: Gift },
      { href: "/developers", label: { "zh-CN": "开放 API 文档", en: "Open API & Keys", "zh-TW": "開放 API 文件" }, icon: Code2 },
      { href: "/tenant-admin", label: { "zh-CN": "白标租户后台", en: "Tenant Admin", "zh-TW": "白標租戶後台" }, icon: Building2 },
      { href: "/settings", label: { "zh-CN": "安全与偏好设置", en: "Security & Settings", "zh-TW": "安全與偏好設定" }, icon: Settings },
    ],
  },
];

const SHELL_TEXT: Record<
  AppLocale,
  {
    cmdBtn: string;
    xiaoLingShort: string;
    askXiaoLing: string;
    settingsLink: string;
    billingLink: string;
    replayTour: string;
    logout: string;
    login: string;
    demoFallback: string;
    mDash: string;
    mRadar: string;
    mBots: string;
    mTerm: string;
    mMe: string;
  }
> = {
  "zh-CN": {
    cmdBtn: "命令面板",
    xiaoLingShort: "小灵",
    askXiaoLing: "问小灵",
    settingsLink: "账户安全与偏好设置",
    billingLink: "订阅套餐与账单",
    replayTour: "重温新手体验引导",
    logout: "退出登录",
    login: "登录账号",
    demoFallback: "体验账户",
    mDash: "总览",
    mRadar: "雷达",
    mBots: "机器人",
    mTerm: "终端",
    mMe: "我的",
  },
  en: {
    cmdBtn: "Command",
    xiaoLingShort: "XiaoLing",
    askXiaoLing: "Ask XiaoLing",
    settingsLink: "Security & Preferences",
    billingLink: "Billing & Plans",
    replayTour: "Replay Tour",
    logout: "Sign Out",
    login: "Sign In",
    demoFallback: "Demo Account",
    mDash: "Home",
    mRadar: "Radar",
    mBots: "Bots",
    mTerm: "Trade",
    mMe: "Profile",
  },
  "zh-TW": {
    cmdBtn: "命令面板",
    xiaoLingShort: "小靈",
    askXiaoLing: "問小靈",
    settingsLink: "帳戶安全與偏好設定",
    billingLink: "訂閱方案與帳單",
    replayTour: "重溫新手導覽",
    logout: "登出",
    login: "登入帳號",
    demoFallback: "體驗帳戶",
    mDash: "總覽",
    mRadar: "雷達",
    mBots: "機器人",
    mTerm: "終端",
    mMe: "我的",
  },
};

export function AppShell({ children }: { children: ReactNode }): ReactElement {
  const pathname = usePathname();
  const router = useRouter();
  const locale = useAppStore((s) => s.locale);
  const setLocale = useAppStore((s) => s.setLocale);
  const environment = useAppStore((s) => s.environment);
  const setEnvironment = useAppStore((s) => s.setEnvironment);
  const userEmail = useAppStore((s) => s.userEmail);
  const userRoles = useAppStore((s) => s.userRoles);
  const canManageTenant = userRoles.some((r) => ["super_admin", "operator", "agent"].includes(r));
  const setSession = useAppStore((s) => s.setSession);
  const setXiaoLingOpen = useAppStore((s) => s.setXiaoLingOpen);
  const collapsed = useAppStore((s) => s.sidebarCollapsed);
  const setCollapsed = useAppStore((s) => s.setSidebarCollapsed);
  const setOnboardingDone = useAppStore((s) => s.setOnboardingDone);
  const unreadCount = useAppStore((s) => s.unreadNotifications);

  const { wsBadgeState, wsStatusDetail, latencyMs, apiClient, exchangeHealthList } =
    useConsoleRealtime();
  const preferredSimEnv = exchangeHealthList.some((h) => h.env === "demo")
    ? "demo"
    : exchangeHealthList.some((h) => h.env === "testnet")
      ? "testnet"
      : "shadow";
  const uiTxt = SHELL_TEXT[locale];
  const handleLocaleChange = (nextLocale: AppLocale): void => {
    setLocale(nextLocale);
    if (useAppStore.getState().accessToken) {
      void apiClient.updatePreferences({ locale: nextLocale }).catch(() => undefined);
    }
  };
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [cmdOpen, setCmdOpen] = useState(false);
  const [liveSymbols, setLiveSymbols] = useState<string[]>([]);
  const [planPill, setPlanPill] = useState<{ code: string; remainingCredits: number } | null>(null);
  const accessToken = useAppStore((s) => s.accessToken);

  useEffect(() => {
    if (!accessToken) {
      setPlanPill(null);
      return;
    }
    let cancelled = false;
    void apiClient
      .getBillingSummary()
      .then((res) => {
        if (!cancelled && res.data) {
          setPlanPill({
            code: res.data.subscription.plan_code.toUpperCase(),
            remainingCredits: res.data.credits.remaining_today,
          });
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient]);

  useEffect(() => {
    let cancelled = false;
    void apiClient
      .getMarketQuotes()
      .then((res) => {
        if (!cancelled && Array.isArray(res.data.quotes)) {
          setLiveSymbols(
            res.data.quotes
              .map((q) => (typeof q.symbol === "string" ? q.symbol : ""))
              .filter(Boolean)
          );
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [apiClient]);
  const [avatarMenuOpen, setAvatarMenuOpen] = useState(false);

  useEffect(() => {
    try {
      const savedCollapsed = window.localStorage.getItem("alphalynx_sidebar_collapsed");
      if (savedCollapsed === "true") {
        setCollapsed(true);
      }
      const savedOnboarded = window.localStorage.getItem("alphalynx_onboarding_done");
      if (savedOnboarded !== "true") {
        setOnboardingDone(false);
      }
    } catch {
      // ignore storage access errors
    }
  }, [setCollapsed, setOnboardingDone]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent): void => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        setCmdOpen((v) => !v);
      } else if (ev.key === "Escape" && cmdOpen) {
        setCmdOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [cmdOpen]);

  const isSimulated = environment !== "live";

  const searchResults = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) {
      return [];
    }
    const routeHits = NAV_GROUPS.flatMap((g) => g.items)
      .filter((item) => item.label[locale].toLowerCase().includes(q))
      .map((item) => ({ label: item.label[locale], href: item.href, tag: locale === "en" ? "Page" : "页面" }));
    const symbolHits = liveSymbols
      .filter((sym) => sym.toLowerCase().includes(q))
      .map((sym) => ({
        label: sym,
        href: `/markets/${sym.replace("/", "-").replace(":", "-")}`,
        tag: "币种",
      }));
    return [...symbolHits, ...routeHits].slice(0, 6);
  }, [liveSymbols, locale, searchQuery]);

  const sidebarBody = (
    <>
      <div className="mb-4 flex items-center justify-between gap-2">
        <Link href="/" className="flex items-center gap-2 overflow-hidden">
          <LynxLogo variant={collapsed ? "icon" : "color"} size={32} />
        </Link>
        <button
          type="button"
          aria-label="Collapse sidebar"
          onClick={() => {
            setCollapsed(!collapsed);
          }}
          className="hidden rounded-lg border border-[var(--lynx-glass-border)] p-1 text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)] lg:inline-flex"
        >
          {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
        </button>
      </div>

      <nav aria-label="Console sidebar" className="flex-1 space-y-4 overflow-y-auto pr-1">
        {NAV_GROUPS.map((group) => (
          <div key={group.title["zh-CN"]}>
            {!collapsed ? (
              <div className="mb-1.5 px-2 text-[10px] font-semibold uppercase tracking-wider text-[var(--lynx-text-muted)]">
                {group.title[locale]}
              </div>
            ) : null}
            <div className="space-y-0.5">
              {group.items
                .filter((item) => item.href !== "/tenant-admin" || canManageTenant)
                .map((item) => {
                const Icon = item.icon;
                const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
                const itemLabel = item.label[locale];
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    prefetch={false}
                    onClick={() => {
                      setMobileMenuOpen(false);
                    }}
                    title={itemLabel}
                    className={cn(
                      "flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-xs transition-colors",
                      active
                        ? "border border-[#00E5FF]/35 bg-gradient-to-r from-[#00E5FF]/15 to-[#7C3AED]/15 font-semibold text-[#00E5FF]"
                        : "text-[var(--lynx-text-muted)] hover:bg-white/5 hover:text-[var(--lynx-text)]"
                    )}
                  >
                    <Icon className="h-4 w-4 shrink-0" />
                    {!collapsed ? <span className="truncate">{itemLabel}</span> : null}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {!collapsed ? (
        <div className="mt-4 rounded-xl border border-[#16C784]/35 bg-[#16C784]/10 p-3 text-[11px] text-slate-300">
          <div className="flex items-center gap-1.5 font-semibold text-[#16C784]">
            <ShieldCheck className="h-3.5 w-3.5" />
            <span>非托管 · 风控一票否决</span>
          </div>
          <p className="mt-1 text-[10px] text-[var(--lynx-text-muted)]">
            AI 建议必经 Lynx Shield 责任链审核，日亏损与回撤熔断不可关闭。
          </p>
        </div>
      ) : null}
    </>
  );

  return (
    <div className="flex min-h-screen text-[var(--lynx-text)]">
      {/* 桌面端可折叠左侧栏 */}
      <aside
        data-testid="console-sidebar"
        className={cn(
          "hidden shrink-0 flex-col border-r border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/90 p-3 transition-[width] duration-200 lg:sticky lg:top-0 lg:flex lg:h-screen",
          collapsed ? "w-16" : "w-64"
        )}
      >
        {sidebarBody}
      </aside>

      {/* 移动端抽屉侧栏 */}
      {mobileMenuOpen ? (
        <div
          className="fixed inset-0 z-50 flex bg-black/65 backdrop-blur-sm lg:hidden"
          onClick={() => {
            setMobileMenuOpen(false);
          }}
        >
          <aside
            className="lynx-glass flex h-full w-64 flex-col p-4"
            onClick={(e) => {
              e.stopPropagation();
            }}
          >
            <div className="mb-2 flex justify-end">
              <button
                type="button"
                aria-label="Close mobile menu"
                onClick={() => {
                  setMobileMenuOpen(false);
                }}
                className="rounded p-1"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {sidebarBody}
          </aside>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        {/* 顶部栏：实时 LiveBadge + 全局模拟盘/实盘切换 + 涨跌色/主题/语言 + 通知 + 用户菜单 */}
        <header className="lynx-glass sticky top-0 z-30 border-b border-[var(--lynx-glass-border)] px-3 py-2 sm:px-6 sm:py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-1.5 sm:gap-2.5">
              <button
                type="button"
                aria-label="Open menu"
                onClick={() => {
                  setMobileMenuOpen(true);
                }}
                className="inline-flex min-h-[40px] min-w-[40px] shrink-0 items-center justify-center rounded-lg border border-[var(--lynx-glass-border)] lg:hidden"
              >
                <Menu className="h-4 w-4" />
              </button>

              <LiveBadge
                state={wsBadgeState}
                latencyMs={latencyMs}
                {...(wsStatusDetail ? { labelOverride: wsStatusDetail } : {})}
              />

              {/* 全局 模拟盘 / 实盘 切换 */}
              <div
                role="group"
                aria-label="Trading Environment Switch"
                className="inline-flex shrink-0 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 p-0.5 text-[11px] sm:text-xs"
              >
                <button
                  type="button"
                  onClick={() => {
                    setEnvironment(preferredSimEnv);
                  }}
                  className={cn(
                    "whitespace-nowrap rounded-md px-2 py-1 font-semibold transition-colors sm:px-2.5",
                    environment !== "live"
                      ? "bg-amber-400 text-slate-950"
                      : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                  )}
                >
                  模拟盘
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setEnvironment("live");
                  }}
                  className={cn(
                    "whitespace-nowrap rounded-md px-2 py-1 font-semibold transition-colors sm:px-2.5",
                    environment === "live"
                      ? "bg-[#16C784] text-slate-950"
                      : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                  )}
                >
                  实盘
                </button>
              </div>
            </div>

            {/* 全局搜索 + 右侧工具栏 */}
            <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
              <button
                type="button"
                data-testid="open-cmd-palette-btn"
                onClick={() => {
                  setCmdOpen(true);
                }}
                className="hidden items-center gap-1.5 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 py-1.5 text-[11px] text-[var(--lynx-text-muted)] hover:border-[#00E5FF] hover:text-[var(--lynx-text)] lg:inline-flex"
              >
                <Search className="h-3.5 w-3.5" />
                <span>{uiTxt.cmdBtn}</span>
                <kbd className="rounded bg-white/10 px-1 py-0.5 text-[10px]">Ctrl+K</kbd>
              </button>
              <div className="relative hidden md:block lg:hidden">
                <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[var(--lynx-text-muted)]" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => {
                    setSearchQuery(e.target.value);
                  }}
                  placeholder="搜索交易对 / 模块..."
                  aria-label="Global search"
                  className="w-40 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 py-1.5 pl-8 pr-3 text-xs focus:w-52 focus:border-[#00E5FF] focus:outline-none"
                />
                {searchResults.length > 0 ? (
                  <div className="lynx-glass absolute left-0 right-0 z-50 mt-1 rounded-xl p-1.5 shadow-xl">
                    {searchResults.map((hit) => (
                      <button
                        key={hit.href}
                        type="button"
                        onClick={() => {
                          setSearchQuery("");
                          router.push(hit.href);
                        }}
                        className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs hover:bg-white/10"
                      >
                        <span className="truncate font-medium">{hit.label}</span>
                        <span className="text-[10px] text-[#00E5FF]">{hit.tag}</span>
                      </button>
                    ))}
                  </div>
                ) : null}
              </div>

              <Link
                href="/notifications"
                aria-label="Notifications"
                className="relative inline-flex min-h-[38px] min-w-[38px] items-center justify-center rounded-lg border border-[var(--lynx-glass-border)] hover:border-[#00E5FF]"
              >
                <Bell className="h-4 w-4" />
                {unreadCount > 0 ? (
                  <span className="lynx-mono-num absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-[#EA3943] px-1 text-[10px] font-bold text-white">
                    {unreadCount}
                  </span>
                ) : null}
              </Link>

              {planPill ? (
                <Link
                  href="/billing"
                  title="查看套餐与算力积分明细"
                  className="hidden shrink-0 items-center gap-1 whitespace-nowrap rounded-lg border border-[#00E5FF]/35 bg-[#00E5FF]/10 px-2 py-1.5 text-[11px] font-semibold text-[#00E5FF] transition hover:bg-[#00E5FF]/20 2xl:inline-flex"
                >
                  <Crown className="h-3.5 w-3.5 shrink-0" />
                  <span>{planPill.code}</span>
                  <span className="opacity-50">·</span>
                  <span className="lynx-mono-num">{planPill.remainingCredits.toLocaleString("en-US")} 点</span>
                </Link>
              ) : null}

              <div className="hidden sm:flex sm:items-center sm:gap-1.5">
                <ColorHabitToggle />
                <ThemeToggle />
              </div>

              <select
                aria-label="Language"
                value={locale}
                onChange={(e) => {
                  handleLocaleChange(e.target.value as AppLocale);
                }}
                className="hidden h-9 min-w-[92px] shrink-0 whitespace-nowrap rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 text-xs focus:outline-none sm:block"
              >
                <option value="zh-CN">简体中文</option>
                <option value="en">English</option>
                <option value="zh-TW">繁體中文</option>
              </select>

              <button
                type="button"
                onClick={() => {
                  setXiaoLingOpen(true);
                }}
                className="hidden items-center gap-1.5 rounded-lg bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-3 py-1.5 text-xs font-bold text-[#0A0B0F] sm:inline-flex"
              >
                <Bot className="h-3.5 w-3.5" />
                <span>{uiTxt.xiaoLingShort}</span>
              </button>

              <div className="relative">
                <button
                  type="button"
                  aria-label="User menu"
                  onClick={() => {
                    setAvatarMenuOpen((prev) => !prev);
                  }}
                  className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg border border-[var(--lynx-glass-border)] px-2.5 py-1.5 text-xs hover:border-[#00E5FF]"
                >
                  <User className="h-3.5 w-3.5 text-[#00E5FF]" />
                  <span className="hidden max-w-[110px] truncate md:inline">
                    {userEmail ?? uiTxt.demoFallback}
                  </span>
                </button>
                {avatarMenuOpen ? (
                  <div className="lynx-glass absolute right-0 z-50 mt-1.5 w-56 rounded-xl p-2 text-xs shadow-xl">
                    {planPill ? (
                      <Link
                        href="/billing"
                        onClick={() => {
                          setAvatarMenuOpen(false);
                        }}
                        className="mb-1.5 flex items-center justify-between rounded-lg border border-[#00E5FF]/30 bg-[#00E5FF]/10 px-3 py-2 text-[11px] font-semibold text-[#00E5FF] hover:bg-[#00E5FF]/15"
                      >
                        <span className="inline-flex items-center gap-1">
                          <Crown className="h-3.5 w-3.5" />
                          {planPill.code}
                        </span>
                        <span className="lynx-mono-num">{planPill.remainingCredits.toLocaleString("en-US")} 点</span>
                      </Link>
                    ) : null}
                    <div className="mb-1.5 flex flex-wrap gap-1.5 border-b border-[var(--lynx-glass-border)] pb-2 sm:hidden">
                      <ColorHabitToggle className="w-full justify-center" />
                      <ThemeToggle className="flex-1 justify-center" />
                      <select
                        aria-label="Mobile Language"
                        value={locale}
                        onChange={(e) => {
                          handleLocaleChange(e.target.value as AppLocale);
                        }}
                        className="flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2 py-1 text-xs"
                      >
                        <option value="zh-CN">简体</option>
                        <option value="en">EN</option>
                        <option value="zh-TW">繁體</option>
                      </select>
                    </div>
                    <Link
                      href="/settings"
                      onClick={() => {
                        setAvatarMenuOpen(false);
                      }}
                      className="block rounded-lg px-3 py-2 hover:bg-white/10"
                    >
                      {uiTxt.settingsLink}
                    </Link>
                    <Link
                      href="/billing"
                      onClick={() => {
                        setAvatarMenuOpen(false);
                      }}
                      className="block rounded-lg px-3 py-2 hover:bg-white/10"
                    >
                      {uiTxt.billingLink}
                    </Link>
                    <button
                      type="button"
                      onClick={() => {
                        setAvatarMenuOpen(false);
                        setOnboardingDone(false);
                      }}
                      className="block w-full rounded-lg px-3 py-2 text-left text-[#00E5FF] hover:bg-white/10"
                    >
                      {uiTxt.replayTour}
                    </button>
                    {userEmail ? (
                      <button
                        type="button"
                        onClick={() => {
                          setAvatarMenuOpen(false);
                          setSession(null, null);
                          router.push("/login");
                        }}
                        className="block w-full rounded-lg px-3 py-2 text-left text-[#EA3943] hover:bg-white/10"
                      >
                        {uiTxt.logout}
                      </button>
                    ) : (
                      <Link
                        href="/login"
                        onClick={() => {
                          setAvatarMenuOpen(false);
                        }}
                        className="block rounded-lg px-3 py-2 text-[#16C784] hover:bg-white/10"
                      >
                        {uiTxt.login}
                      </Link>
                    )}
                  </div>
                ) : null}
              </div>
            </div>
          </div>

          {/* 模拟盘全局醒目标识 */}
          {isSimulated ? (
            <div className="mt-2">
              <DemoRibbon
                environment={
                  environment === "testnet"
                    ? "testnet"
                    : environment === "shadow"
                      ? "shadow"
                      : "demo"
                }
              />
            </div>
          ) : null}
        </header>

        <main className="mx-auto min-w-0 w-full max-w-[1600px] flex-1 p-3.5 pb-24 sm:p-6 md:pb-8">
          {children}
        </main>
      </div>

      {/* 全局悬浮 AI 助手“小灵”入口（桌面端右下角，手机端避开底部 5 键 Tab 栏） */}
      <button
        type="button"
        onClick={() => {
          setXiaoLingOpen(true);
        }}
        aria-label="打开 AI 助手小灵"
        data-testid="floating-xiaoling-btn"
        className="fixed bottom-20 right-4 z-40 inline-flex min-h-[44px] items-center gap-2 rounded-full bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2.5 text-xs font-bold text-[#0A0B0F] shadow-2xl shadow-[#00E5FF]/25 transition-transform hover:scale-105 md:bottom-6 md:right-6"
      >
        <Bot className="h-4 w-4" />
        <span>{uiTxt.askXiaoLing}</span>
      </button>

      {/* 手机端底部固定 5 键 Tab 栏（总览 / 雷达 / 机器人 / 终端 / 我的），适配安全区与 >= 44px 触控热区 */}
      <nav
        aria-label="移动端底部导航"
        className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-5 border-t border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/95 px-1 pb-[max(0.35rem,env(safe-area-inset-bottom))] pt-1 backdrop-blur-md md:hidden"
      >
        {[
          { href: "/dashboard", label: uiTxt.mDash, icon: Activity },
          { href: "/radar", label: uiTxt.mRadar, icon: Radar },
          { href: "/bots", label: uiTxt.mBots, icon: Bot },
          { href: "/terminal", label: uiTxt.mTerm, icon: Terminal },
          { href: "/settings", label: uiTxt.mMe, icon: User },
        ].map((item) => {
          const Icon = item.icon;
          const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
          return (
            <Link
              key={item.href}
              href={item.href}
              prefetch={false}
              className={cn(
                "flex min-h-[44px] flex-col items-center justify-center gap-0.5 rounded-lg py-1 text-[11px]",
                active ? "font-semibold text-[#00E5FF]" : "text-[var(--lynx-text-muted)]"
              )}
            >
              <Icon className="h-4 w-4" />
              <span>{item.label}</span>
            </Link>
          );
        })}
      </nav>

      <XiaoLingDrawer />
      <OnboardingTour />
      <CommandPalette
        open={cmdOpen}
        onClose={() => {
          setCmdOpen(false);
        }}
      />
    </div>
  );
}
