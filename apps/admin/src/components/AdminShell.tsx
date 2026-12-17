"use client";

import { Badge, Button, Dialog, LiveBadge, LynxLogo, ThemeToggle, cn } from "@alphalynx/ui";
import {
  Activity,
  AlertOctagon,
  Bot,
  Compass,
  CreditCard,
  Database,
  FileText,
  Layers,
  LogIn,
  LogOut,
  Menu,
  Radar,
  RefreshCw,
  Server,
  ShieldAlert,
  Sliders,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactElement, type ReactNode } from "react";
import { useAdminContext } from "../lib/adminContext";

const ADMIN_NAV_ITEMS: Array<{ href: string; label: string; icon: LucideIcon }> = [
  { href: "/", label: "实时仪表盘", icon: Activity },
  { href: "/radar", label: "雷达管理", icon: Radar },
  { href: "/users", label: "用户管理", icon: Users },
  { href: "/bots", label: "机器人监控", icon: Bot },
  { href: "/strategies", label: "策略管理", icon: Layers },
  { href: "/modes", label: "交易模式管理", icon: Sliders },
  { href: "/ai", label: "AI 管理", icon: Compass },
  { href: "/risk", label: "风控中心", icon: ShieldAlert },
  { href: "/ops", label: "数据仓与 7 所运维", icon: Database },
  { href: "/finance", label: "财务与返佣", icon: CreditCard },
  { href: "/content", label: "内容管理 CMS", icon: FileText },
  { href: "/system", label: "系统与审计日志", icon: Server },
];

export function AdminShell({ children }: { children: ReactNode }): ReactElement {
  const pathname = usePathname();
  const {
    adminEmail,
    adminRole,
    isHydrated,
    isAuthenticated,
    isLoadingData,
    dataError,
    totpEnabled,
    session2faVerified,
    verifySession2fa,
    perAction2fa,
    setPerAction2fa,
    loginAdmin,
    logoutAdmin,
    refreshAdminData,
    wsBadgeState,
    latencyMs,
    killSwitchStopNew,
    killSwitchCloseAll,
  } = useAdminContext();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPass, setLoginPass] = useState("");
  const [loginTotp, setLoginTotp] = useState("");
  const [gate2faCode, setGate2faCode] = useState("");
  const [loginErr, setLoginErr] = useState<string | null>(null);
  const [loginSubmitting, setLoginSubmitting] = useState(false);

  const handleLoginSubmit = async (): Promise<void> => {
    if (!loginEmail.trim() || !loginPass) {
      setLoginErr("请输入管理员邮箱与密码");
      return;
    }
    const trimmedTotp = loginTotp.trim();
    if (trimmedTotp && !/^\d{6}$/.test(trimmedTotp)) {
      setLoginErr("如已绑定 2FA，请输入 6 位数字验证码；未绑定可留空");
      return;
    }
    setLoginSubmitting(true);
    setLoginErr(null);
    try {
      await loginAdmin(loginEmail, loginPass, trimmedTotp || undefined);
      setLoginOpen(false);
      setLoginPass("");
      setLoginTotp("");
    } catch (err) {
      setLoginErr(err instanceof Error ? err.message : "管理员认证失败");
    } finally {
      setLoginSubmitting(false);
    }
  };

  if (pathname === "/design") {
    return <>{children}</>;
  }

  if (!isHydrated) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0A0B0F] px-4 text-xs text-[var(--lynx-text-muted)]">
        正在核验管理员会话权限...
      </div>
    );
  }

  // 安全门禁：未登录时显示登录门禁；会话恢复中显示核验中；仅当服务端确认已绑定 2FA 且未解锁时要求二次验证
  if (isAuthenticated && !adminEmail && !dataError) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0A0B0F] px-4 text-xs text-[var(--lynx-text-muted)]">
        正在核验管理员会话权限...
      </div>
    );
  }

  if (!isAuthenticated || (totpEnabled && !session2faVerified)) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0A0B0F] px-4 text-[var(--lynx-text)]">
        <div className="lynx-glass w-full max-w-md space-y-5 rounded-2xl border border-[#00E5FF]/30 p-6 shadow-2xl">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              <LynxLogo variant="color" size={32} />
              <Badge variant="purple">ADMIN SECURITY GATE</Badge>
            </div>
            <Badge variant={totpEnabled ? "profit" : "cyan"}>
              {totpEnabled ? "2FA 已启用" : "标准鉴权"}
            </Badge>
          </div>
          <div>
            <h1 className="text-lg font-bold tracking-tight">
              {isAuthenticated ? "会话二次 2FA 验证" : "管理后台安全门禁登录"}
            </h1>
            <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">
              仅限具备 super_admin / operator / support 角色的运营人员访问；所有操作写入不可篡改审计日志。
            </p>
          </div>

          {!isAuthenticated ? (
            <form
              className="space-y-3 text-xs"
              onSubmit={(e) => {
                e.preventDefault();
                void handleLoginSubmit();
              }}
            >
              <input
                type="email"
                value={loginEmail}
                onChange={(e) => {
                  setLoginEmail(e.target.value);
                }}
                placeholder="管理员邮箱"
                data-testid="admin-gate-email"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-3 py-2.5 focus:border-[#00E5FF] focus:outline-none"
              />
              <input
                type="password"
                value={loginPass}
                onChange={(e) => {
                  setLoginPass(e.target.value);
                }}
                placeholder="管理员密码"
                data-testid="admin-gate-password"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-3 py-2.5 focus:border-[#00E5FF] focus:outline-none"
              />
              <input
                type="text"
                inputMode="numeric"
                maxLength={6}
                value={loginTotp}
                onChange={(e) => {
                  setLoginTotp(e.target.value);
                }}
                placeholder="6 位 TOTP 验证码（未绑定 2FA 可留空）"
                data-testid="admin-gate-totp"
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-3 py-2.5 tracking-[0.22em] focus:border-[#00E5FF] focus:outline-none"
              />
              {loginErr ? <p className="text-[#EA3943]">{loginErr}</p> : null}
              <Button
                type="submit"
                variant="primary"
                className="w-full"
                disabled={loginSubmitting}
                data-testid="admin-gate-submit"
              >
                <LogIn className="mr-1.5 h-4 w-4" />
                {loginSubmitting ? "正在验证身份..." : "登录进入后台"}
              </Button>
            </form>
          ) : (
            <form
              className="space-y-3 text-xs"
              onSubmit={(e) => {
                e.preventDefault();
                setLoginErr(null);
                void verifySession2fa(gate2faCode).then((ok) => {
                  if (!ok) {
                    setLoginErr("TOTP 动态验证码无效或已过期");
                    return;
                  }
                  setGate2faCode("");
                });
              }}
            >
              <div className="rounded-lg border border-white/10 bg-black/30 px-3 py-2 text-[var(--lynx-text-muted)]">
                当前恢复会话：{adminEmail || "已登录管理员"}，请输入最新 2FA 验证码解锁管理控制台。
              </div>
              <input
                type="text"
                inputMode="numeric"
                maxLength={6}
                value={gate2faCode}
                onChange={(e) => {
                  setGate2faCode(e.target.value);
                }}
                placeholder="输入 6 位 TOTP 验证码"
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-3 py-2.5 tracking-[0.22em] focus:border-[#00E5FF] focus:outline-none"
              />
              {loginErr ? <p className="text-[#EA3943]">{loginErr}</p> : null}
              <div className="flex gap-2">
                <Button type="button" variant="outline" className="flex-1" onClick={logoutAdmin}>
                  切换账号
                </Button>
                <Button type="submit" variant="primary" className="flex-1">
                  验证 2FA 解锁
                </Button>
              </div>
            </form>
          )}
        </div>
      </div>
    );
  }

  const navList = (
    <>
      <div className="mb-5 flex items-center justify-between">
        <Link href="/" className="flex items-center gap-2">
          <LynxLogo variant="color" size={32} />
          <Badge variant="purple">ADMIN</Badge>
        </Link>
      </div>
      <nav aria-label="Admin sidebar" className="flex-1 space-y-1 overflow-y-auto">
        {ADMIN_NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = pathname === item.href;
          return (
            <Link
              key={item.href}
              href={item.href}
              prefetch={false}
              onClick={() => {
                setMobileOpen(false);
              }}
              className={cn(
                "flex items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium transition-colors",
                active
                  ? "border border-[#00E5FF]/40 bg-gradient-to-r from-[#00E5FF]/15 to-[#7C3AED]/15 font-bold text-[#00E5FF]"
                  : "text-[var(--lynx-text-muted)] hover:bg-white/5 hover:text-[var(--lynx-text)]"
              )}
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{item.label}</span>
            </Link>
          );
        })}
      </nav>
    </>
  );

  return (
    <div className="flex min-h-screen text-[var(--lynx-text)]">
      <aside className="hidden w-60 shrink-0 flex-col border-r border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/90 p-4 lg:sticky lg:top-0 lg:flex lg:h-screen">
        {navList}
      </aside>

      {mobileOpen ? (
        <div
          className="fixed inset-0 z-50 flex bg-black/65 backdrop-blur-sm lg:hidden"
          onClick={() => {
            setMobileOpen(false);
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
                aria-label="Close menu"
                onClick={() => {
                  setMobileOpen(false);
                }}
                className="rounded p-1"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {navList}
          </aside>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="lynx-glass sticky top-0 z-30 border-b border-[var(--lynx-glass-border)] px-4 py-2.5 sm:px-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                aria-label="Open menu"
                onClick={() => {
                  setMobileOpen(true);
                }}
                className="rounded-lg border border-[var(--lynx-glass-border)] p-1.5 lg:hidden"
              >
                <Menu className="h-4 w-4" />
              </button>
              <LiveBadge state={wsBadgeState} latencyMs={latencyMs} />
              <Badge variant="profit">IP 白名单门禁已激活</Badge>
              {totpEnabled ? (
                <>
                  <Badge variant="cyan">真实 2FA 已绑定</Badge>
                  <button
                    type="button"
                    onClick={() => {
                      setPerAction2fa((v) => !v);
                    }}
                    className="rounded-full border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-0.5 text-[11px] text-[var(--lynx-text-muted)] hover:border-[#00E5FF]/50 hover:text-[#00E5FF]"
                  >
                    {perAction2fa ? "每次操作弹窗2FA: 开" : "免重复2FA弹窗: 已开启"}
                  </button>
                </>
              ) : (
                <Badge variant="cyan">2FA 未绑定（可直接操作）</Badge>
              )}
            </div>

            <div className="flex items-center gap-2.5 text-xs">
              <ThemeToggle />
              <Badge variant="purple">{adminRole}</Badge>
              <span className="hidden text-[var(--lynx-text-muted)] sm:inline">{adminEmail}</span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  void refreshAdminData();
                }}
                disabled={isLoadingData}
              >
                <RefreshCw className={cn("h-3.5 w-3.5", isLoadingData ? "animate-spin" : "")} />
              </Button>
              <Button variant="ghost" size="sm" onClick={logoutAdmin}>
                <LogOut className="mr-1 h-3.5 w-3.5" />
                退出
              </Button>
            </div>
          </div>

          {dataError ? (
            <div className="mt-2 flex items-center justify-between gap-2 rounded-lg border border-[#EA3943]/40 bg-[#EA3943]/10 px-3 py-1.5 text-xs text-[#EA3943]">
              <span>管理端接口异常: {dataError}</span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  void refreshAdminData();
                }}
              >
                重试
              </Button>
            </div>
          ) : null}

          {killSwitchStopNew || killSwitchCloseAll ? (
            <div className="mt-2 flex items-center gap-2 rounded-lg border border-[#EA3943]/60 bg-[#EA3943]/15 px-3 py-1.5 text-xs font-bold text-[#EA3943]">
              <AlertOctagon className="h-4 w-4" />
              <span>
                全局紧急开关生效中：
                {killSwitchStopNew ? " [禁止所有新开仓]" : ""}
                {killSwitchCloseAll ? " [强制平掉全部仓位]" : ""}
              </span>
            </div>
          ) : null}
        </header>

        <main className="min-w-0 flex-1 p-4 sm:p-6">{children}</main>
      </div>

      <Dialog
        open={loginOpen}
        onClose={() => {
          setLoginOpen(false);
          setLoginErr(null);
        }}
        title="管理员身份认证 (JWT + 2FA)"
        description="使用拥有 super_admin / operator / support 角色的平台账号登录管理后台"
      >
        <div className="space-y-3 text-xs">
          <input
            type="email"
            value={loginEmail}
            onChange={(e) => {
              setLoginEmail(e.target.value);
            }}
            placeholder="管理员邮箱"
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          />
          <input
            type="password"
            value={loginPass}
            onChange={(e) => {
              setLoginPass(e.target.value);
            }}
            placeholder="密码"
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          />
          <input
            type="text"
            inputMode="numeric"
            maxLength={6}
            value={loginTotp}
            onChange={(e) => {
              setLoginTotp(e.target.value);
            }}
            placeholder="TOTP 6 位验证码（如已开启 2FA）"
            className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          />
          {loginErr ? <p className="text-[#EA3943]">{loginErr}</p> : null}
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setLoginOpen(false);
                setLoginErr(null);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={loginSubmitting}
              onClick={() => {
                void handleLoginSubmit();
              }}
            >
              {loginSubmitting ? "登录中..." : "认证登录"}
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
