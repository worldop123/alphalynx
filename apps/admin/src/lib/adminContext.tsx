"use client";

import {
  AlphaLynxApiClient,
  AlphaLynxRealtimeClient,
  resolveRuntimeApiOrigin,
  resolveRuntimeWsUrl,
  useRealtime,
  useRealtimeConnectionStore,
  type RealtimeChannelState,
} from "@alphalynx/sdk";
import { Button, Dialog, asNum, asStr, useLynxToast, type WsConnectionState } from "@alphalynx/ui";
import { KeyRound } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import {
  totpVerifySchema,
  type AdminAuditLogEntry,
  type AdminBotItem,
  type AdminStrategyConfig,
  type AdminTradingModeConfig,
  type AdminUserItem,
} from "./adminData";

interface Pending2faAction {
  action: string;
  target: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  onExecute: () => void;
  onExecuteAsync?: ((totpCode: string) => Promise<void>) | undefined;
}

export interface AdminDashboardMetrics {
  total_users: number;
  active_users: number;
  paid_subscriptions: number;
  mrr_usdt: string;
  arr_usdt: string;
  total_bots: number;
  live_running_bots: number;
  demo_running_bots: number;
  abnormal_bots: number;
  active_private_streams: number;
  radar_markets_covered: number;
  ai_calls_count: number;
  ai_cost_usd: string;
  recent_risk_events: Array<{
    id: string;
    severity: string;
    rule_name: string;
    decision: string;
    symbol: string | null;
    reason: string;
    created_at: string;
  }>;
}

interface AdminContextValue {
  adminEmail: string;
  adminRole: "super_admin" | "operator" | "support" | "agent";
  isHydrated: boolean;
  isAuthenticated: boolean;
  isLoadingData: boolean;
  dataError: string | null;
  totpEnabled: boolean;
  session2faVerified: boolean;
  perAction2fa: boolean;
  setPerAction2fa: React.Dispatch<React.SetStateAction<boolean>>;
  verifySession2fa: (code: string) => Promise<boolean>;
  loginAdmin: (email: string, password: string, totpCode?: string) => Promise<void>;
  logoutAdmin: () => void;
  refreshAdminData: () => Promise<void>;
  hasRole: (...roles: Array<"super_admin" | "operator" | "support" | "agent">) => boolean;
  wsBadgeState: WsConnectionState;
  latencyMs: number | null;
  realtimeClient: AlphaLynxRealtimeClient | null;
  apiClient: AlphaLynxApiClient;
  dashboardMetrics: AdminDashboardMetrics | null;
  users: AdminUserItem[];
  setUsers: React.Dispatch<React.SetStateAction<AdminUserItem[]>>;
  bots: AdminBotItem[];
  setBots: React.Dispatch<React.SetStateAction<AdminBotItem[]>>;
  strategies: AdminStrategyConfig[];
  setStrategies: React.Dispatch<React.SetStateAction<AdminStrategyConfig[]>>;
  modes: AdminTradingModeConfig[];
  setModes: React.Dispatch<React.SetStateAction<AdminTradingModeConfig[]>>;
  auditLogs: AdminAuditLogEntry[];
  killSwitchStopNew: boolean;
  setKillSwitchStopNew: React.Dispatch<React.SetStateAction<boolean>>;
  killSwitchCloseAll: boolean;
  setKillSwitchCloseAll: React.Dispatch<React.SetStateAction<boolean>>;
  executeAuditedAction: (opts: {
    action: string;
    target: string;
    before: Record<string, unknown>;
    after: Record<string, unknown>;
    require2fa?: boolean;
    onExecute: () => void;
    onExecuteAsync?: (totpCode: string) => Promise<void>;
  }) => void;
}

const AdminContext = createContext<AdminContextValue | null>(null);

export function AdminContextProvider({ children }: { children: ReactNode }): ReactElement {
  const { toast } = useLynxToast();
  const [isHydrated, setIsHydrated] = useState(false);
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const tokenRef = useRef<string | null>(accessToken);
  tokenRef.current = accessToken;

  useEffect(() => {
    const tok = window.localStorage.getItem("alphalynx_admin_token");
    tokenRef.current = tok;
    setAccessToken(tok);
    setIsHydrated(true);
  }, []);

  const isAuthenticated = Boolean(accessToken);
  const [adminEmail, setAdminEmail] = useState("");
  const [adminRole, setAdminRole] = useState<"super_admin" | "operator" | "support" | "agent">(
    "support"
  );
  // 安全策略：仅当管理员账号真实绑定 TOTP 2FA 时才要求二次核验
  const [totpEnabled, setTotpEnabled] = useState(false);
  const [session2faVerified, setSession2faVerified] = useState(false);
  const [perAction2fa, setPerAction2fa] = useState(false);
  const [isLoadingData, setIsLoadingData] = useState(false);
  const [dataError, setDataError] = useState<string | null>(null);
  const [dashboardMetrics, setDashboardMetrics] = useState<AdminDashboardMetrics | null>(null);

  const [users, setUsers] = useState<AdminUserItem[]>([]);
  const [bots, setBots] = useState<AdminBotItem[]>([]);
  const [strategies, setStrategies] = useState<AdminStrategyConfig[]>([]);
  const [modes, setModes] = useState<AdminTradingModeConfig[]>([]);
  const [auditLogs, setAuditLogs] = useState<AdminAuditLogEntry[]>([]);
  const [killSwitchStopNew, setKillSwitchStopNew] = useState(false);
  const [killSwitchCloseAll, setKillSwitchCloseAll] = useState(false);

  const [pending2fa, setPending2fa] = useState<Pending2faAction | null>(null);
  const [totpInput, setTotpInput] = useState("");
  const [totpError, setTotpError] = useState<string | null>(null);
  const [submitting2fa, setSubmitting2fa] = useState(false);

  const status = useRealtimeConnectionStore((s) => s.status);
  const latencyMs = useRealtimeConnectionStore((s) => s.latencyMs);

  const authRefreshRef = useRef<Promise<string | null> | null>(null);

  const apiClient = useMemo(() => {
    const baseUrl = resolveRuntimeApiOrigin();
    return new AlphaLynxApiClient({
      baseUrl,
      getToken: () => tokenRef.current,
      onUnauthorized: async () => {
        if (typeof window === "undefined") {
          return null;
        }
        if (authRefreshRef.current) {
          return authRefreshRef.current;
        }
        const task = (async (): Promise<string | null> => {
          const rt = window.localStorage.getItem("alphalynx_admin_refresh_token");
          if (!rt) {
            window.localStorage.removeItem("alphalynx_admin_token");
            tokenRef.current = null;
            setAccessToken(null);
            setSession2faVerified(false);
            return null;
          }
          try {
            const plain = new AlphaLynxApiClient({ baseUrl });
            const res = await plain.refreshTokens(rt);
            const nextTok = res.data.access_token;
            if (nextTok) {
              window.localStorage.setItem("alphalynx_admin_token", nextTok);
              if (res.data.refresh_token) {
                window.localStorage.setItem("alphalynx_admin_refresh_token", res.data.refresh_token);
              }
              tokenRef.current = nextTok;
              setAccessToken(nextTok);
              return nextTok;
            }
          } catch {
            // refresh failed
          }
          window.localStorage.removeItem("alphalynx_admin_token");
          window.localStorage.removeItem("alphalynx_admin_refresh_token");
          tokenRef.current = null;
          setAccessToken(null);
          setSession2faVerified(false);
          return null;
        })().finally(() => {
          authRefreshRef.current = null;
        });
        authRefreshRef.current = task;
        return task;
      },
    });
  }, []);

  const realtimeClient = useMemo(() => {
    const wsUrl = resolveRuntimeWsUrl();
    if (!wsUrl) {
      return null;
    }
    return new AlphaLynxRealtimeClient({ wsUrl, apiClient });
  }, [apiClient]);

  // 在任意管理后台子页面都保持 admin:metrics 订阅活跃，避免顶栏指示灯掉成「已断开」
  useRealtime("admin:metrics", { client: isAuthenticated ? realtimeClient : null });

  useEffect(() => {
    return () => {
      realtimeClient?.disconnect();
    };
  }, [realtimeClient]);

  const refreshInFlightRef = useRef<Promise<void> | null>(null);
  const skipAutoRefreshRef = useRef(false);

  const refreshAdminData = useCallback(async () => {
    if (!tokenRef.current) {
      return;
    }
    if (refreshInFlightRef.current) {
      return refreshInFlightRef.current;
    }
    const task = (async () => {
      setIsLoadingData(true);
      setDataError(null);
      try {
        const [meRes, dashRes, usersRes, botsRes, stratRes, modesRes, auditRes, riskRes] =
          await Promise.all([
            apiClient.getMe(),
            apiClient.adminGetDashboard(),
            apiClient.adminListUsers(),
            apiClient.adminListBots(),
            apiClient.adminListStrategies(),
            apiClient.adminListTradingModes(),
            apiClient.adminListAuditLogs(),
            apiClient.adminGetPlatformRiskStatus(),
          ]);

        const me = meRes.data as {
          email?: string;
          roles?: string[];
          totp_enabled?: boolean;
        };
        setAdminEmail(asStr(me.email, ""));
        const hasTotp = Boolean(me.totp_enabled);
        setTotpEnabled(hasTotp);
        if (!hasTotp) {
          setSession2faVerified(true);
        } else if (
          typeof window !== "undefined" &&
          window.sessionStorage.getItem("alphalynx_admin_2fa_ok") === "1"
        ) {
          setSession2faVerified(true);
        }
        const rawRoles = Array.isArray(me.roles) ? me.roles.map((r) => asStr(r)) : [];
        const hasAdminRole = rawRoles.some((r) =>
          ["super_admin", "operator", "support", "agent"].includes(r)
        );
        if (!hasAdminRole) {
          if (typeof window !== "undefined") {
            window.localStorage.removeItem("alphalynx_admin_token");
          }
          tokenRef.current = null;
          setAccessToken(null);
          setSession2faVerified(false);
          throw new Error("当前账号不具备管理后台访问角色，已强制退出");
        }
        if (rawRoles.includes("super_admin")) {
          setAdminRole("super_admin");
        } else if (rawRoles.includes("operator")) {
          setAdminRole("operator");
        } else if (rawRoles.includes("agent")) {
          setAdminRole("agent");
        } else {
          setAdminRole("support");
        }

        setDashboardMetrics(dashRes.data as unknown as AdminDashboardMetrics);
        const rState = riskRes.data as { global_emergency_stop?: boolean };
        setKillSwitchStopNew(Boolean(rState.global_emergency_stop));

        setUsers(
          usersRes.data.map((u) => {
            const rolesArr = Array.isArray(u.roles) ? u.roles.map((r) => asStr(r)) : [];
            const firstRole = (rolesArr[0] || "user") as AdminUserItem["role"];
            return {
              id: asStr(u.id),
              email: asStr(u.email),
              role: firstRole,
              planTier: asStr(u.plan_code, "free") as AdminUserItem["planTier"],
              status: u.is_active === false ? "banned" : "active",
              totpEnabled: Boolean(u.totp_enabled),
              notes: asStr(u.notes, ""),
              accountsCount: asNum(u.exchange_accounts_count, 0),
              maskedAccounts: [],
              botsCount: asNum(u.bots_count, 0),
              loginLogs: [],
              inviteTree: { invitedBy: null, children: [] },
            };
          })
        );

        setBots(
          botsRes.data.map((b) => ({
            id: asStr(b.id),
            name: asStr(b.name),
            userEmail: asStr((b as Record<string, unknown>).user_email ?? b.user_id),
            exchange: asStr(b.exchange, "okx"),
            env: b.environment === "live" ? "live" : "demo",
            symbol: asStr(b.symbol),
            strategyCode: asStr(b.strategy_code),
            status: asStr(b.status, "paused") as AdminBotItem["status"],
            anomalyReason:
              b.status === "circuit_broken" || b.status === "error"
                ? `状态异常: ${asStr(b.status)}`
                : null,
            pnlUsdt: asNum((b as Record<string, unknown>).total_pnl_usdt ?? b.daily_pnl_usdt, 0),
            logs: [],
          }))
        );

        setStrategies(
          stratRes.data.map((s, idx) => ({
            code: asStr(s.strategy_key ?? s.code, `s-${String(idx)}`),
            name: asStr(s.name ?? s.strategy_key),
            enabled: s.enabled !== false,
            sortOrder: asNum(s.sort_order, idx + 1),
            minTier: (Array.isArray(s.allowed_plans) && s.allowed_plans.length > 0
              ? asStr(s.allowed_plans[0], "free")
              : "free") as AdminStrategyConfig["minTier"],
            allowedModes: Array.isArray(s.allowed_modes) ? s.allowed_modes.map((m) => asStr(m)) : ["steady"],
            defaultParamsSummary: JSON.stringify(s.default_params ?? {}),
            copySummary: asStr(s.description),
            isCustom: Boolean(s.is_custom),
          }))
        );

        setModes(
          modesRes.data.map((m) => ({
            key: asStr(m.mode ?? m.key),
            name: asStr(m.label ?? m.mode),
            maxLeverage: asNum(m.max_leverage, 1),
            perTradeRiskPct: asNum(m.risk_per_trade_pct, 1),
            dailyLossCircuitPct: asNum(m.daily_loss_limit_pct, 3),
            maxDrawdownCircuitPct: asNum(m.max_drawdown_limit_pct, 12),
            allowedStrategies: Array.isArray(m.allowed_strategies)
              ? m.allowed_strategies.map((st) => asStr(st))
              : [],
          }))
        );

        setAuditLogs(
          auditRes.data.map((a) => {
            const det = (a.details ?? {}) as {
              before?: Record<string, unknown>;
              after?: Record<string, unknown>;
            };
            return {
              id: asStr(a.id),
              timestamp: asStr(a.occurred_at),
              actorEmail: asStr(a.user_id),
              actorRole: asStr(a.actor_role, "operator"),
              action: asStr(a.action),
              target: `${asStr(a.resource_type)}:${asStr(a.resource_id)}`,
              before: det.before ?? {},
              after: det.after ?? {},
              totpVerified: Boolean((a.details as { totp_verified?: boolean } | undefined)?.totp_verified),
            };
          })
        );
      } catch (err) {
        const msg = err instanceof Error ? err.message : "加载管理端真实数据失败";
        setDataError(msg);
      } finally {
        setIsLoadingData(false);
        refreshInFlightRef.current = null;
      }
    })();
    refreshInFlightRef.current = task;
    return task;
  }, [apiClient]);

  useEffect(() => {
    if (accessToken) {
      if (skipAutoRefreshRef.current) {
        skipAutoRefreshRef.current = false;
        return;
      }
      void refreshAdminData();
    }
  }, [accessToken, refreshAdminData]);

  const loginAdmin = useCallback(
    async (email: string, password: string, totpCode?: string) => {
      const cleanTotp = (totpCode ?? "").trim();
      if (cleanTotp) {
        const totpCheck = totpVerifySchema.safeParse({ code: cleanTotp });
        if (!totpCheck.success) {
          throw new Error("TOTP 动态验证码格式需为 6 位数字");
        }
      }
      const res = await apiClient.login({
        email: email.trim(),
        password,
        totp_code: cleanTotp || null,
      });
      const tok = res.data.access_token;
      if (!tok) {
        throw new Error("登录未返回 access_token");
      }
      if (typeof window !== "undefined") {
        window.localStorage.setItem("alphalynx_admin_token", tok);
        if (res.data.refresh_token) {
          window.localStorage.setItem("alphalynx_admin_refresh_token", res.data.refresh_token);
        }
        if (cleanTotp) {
          window.sessionStorage.setItem("alphalynx_admin_2fa_ok", "1");
        } else {
          window.sessionStorage.removeItem("alphalynx_admin_2fa_ok");
        }
      }
      tokenRef.current = tok;
      skipAutoRefreshRef.current = true;
      setAccessToken(tok);
      await refreshAdminData();
    },
    [apiClient, refreshAdminData]
  );

  const logoutAdmin = useCallback(() => {
    if (typeof window !== "undefined") {
      window.localStorage.removeItem("alphalynx_admin_token");
      window.localStorage.removeItem("alphalynx_admin_refresh_token");
      window.sessionStorage.removeItem("alphalynx_admin_2fa_ok");
    }
    tokenRef.current = null;
    setAccessToken(null);
    setAdminEmail("");
    setTotpEnabled(false);
    setSession2faVerified(false);
    setDashboardMetrics(null);
    setUsers([]);
    setBots([]);
    setStrategies([]);
    setModes([]);
    setAuditLogs([]);
  }, []);

  const hasRole = useCallback(
    (...roles: Array<"super_admin" | "operator" | "support" | "agent">) => {
      if (adminRole === "super_admin") {
        return true;
      }
      return roles.includes(adminRole);
    },
    [adminRole]
  );

  const appendAuditLog = useCallback(
    (entry: Omit<AdminAuditLogEntry, "id" | "timestamp" | "actorEmail" | "actorRole">) => {
      setAuditLogs((prev) => [
        {
          ...entry,
          id: `aud-${String(Date.now())}`,
          timestamp: new Date().toISOString(),
          actorEmail: adminEmail,
          actorRole: adminRole,
        },
        ...prev,
      ]);
    },
    [adminEmail, adminRole]
  );

  const verifySession2fa = useCallback(
    async (code: string): Promise<boolean> => {
      const res = totpVerifySchema.safeParse({ code: code.trim() });
      if (!res.success) {
        return false;
      }
      try {
        await apiClient.adminUnlock2fa(res.data.code);
        if (typeof window !== "undefined") {
          window.sessionStorage.setItem("alphalynx_admin_2fa_ok", "1");
        }
        setSession2faVerified(true);
        return true;
      } catch {
        return false;
      }
    },
    [apiClient]
  );

  const executeAuditedAction = useCallback(
    (opts: {
      action: string;
      target: string;
      before: Record<string, unknown>;
      after: Record<string, unknown>;
      require2fa?: boolean;
      onExecute: () => void;
      onExecuteAsync?: (totpCode: string) => Promise<void>;
    }) => {
      const shouldPrompt2fa = isAuthenticated ? (totpEnabled && perAction2fa) : opts.require2fa !== false;
      if (shouldPrompt2fa) {
        setTotpInput("");
        setTotpError(null);
        setPending2fa({
          action: opts.action,
          target: opts.target,
          before: opts.before,
          after: opts.after,
          onExecute: opts.onExecute,
          onExecuteAsync: opts.onExecuteAsync,
        });
        return;
      }
      if (isAuthenticated && opts.onExecuteAsync) {
        void opts
          .onExecuteAsync("")
          .then(() => {
            opts.onExecute();
            appendAuditLog({
              action: opts.action,
              target: opts.target,
              before: opts.before,
              after: opts.after,
              totpVerified: false,
            });
            toast({
              title: `已执行操作: ${opts.action}`,
              description: `目标: ${opts.target}`,
              variant: "success",
            });
            void refreshAdminData();
          })
          .catch((err: unknown) => {
            const msg = err instanceof Error ? err.message : "后端请求异常";
            if (msg.includes("TOTP") || msg.includes("2FA")) {
              setTotpInput("");
              setTotpError(msg);
              setPending2fa({
                action: opts.action,
                target: opts.target,
                before: opts.before,
                after: opts.after,
                onExecute: opts.onExecute,
                onExecuteAsync: opts.onExecuteAsync,
              });
              return;
            }
            toast({
              title: `操作失败: ${opts.action}`,
              description: msg,
              variant: "error",
            });
          });
        return;
      }
      opts.onExecute();
      appendAuditLog({
        action: opts.action,
        target: opts.target,
        before: opts.before,
        after: opts.after,
        totpVerified: false,
      });
    },
    [appendAuditLog, isAuthenticated, perAction2fa, refreshAdminData, toast, totpEnabled]
  );

  const confirm2faSubmit = async (): Promise<void> => {
    if (!pending2fa) {
      return;
    }
    const parsed = totpVerifySchema.safeParse({ code: totpInput });
    if (!parsed.success) {
      setTotpError(parsed.error.issues[0]?.message ?? "请输入 6 位 TOTP 验证码");
      return;
    }
    const current = pending2fa;
    if (isAuthenticated && current.onExecuteAsync) {
      setSubmitting2fa(true);
      try {
        await current.onExecuteAsync(parsed.data.code);
      } catch (err) {
        setTotpError(err instanceof Error ? err.message : "2FA 校验或后端执行失败");
        setSubmitting2fa(false);
        return;
      }
      setSubmitting2fa(false);
    }
    current.onExecute();
    appendAuditLog({
      action: current.action,
      target: current.target,
      before: current.before,
      after: current.after,
      totpVerified: true,
    });
    toast({
      title: `已执行敏感操作并写入审计日志: ${current.action}`,
      description: `目标: ${current.target} · 2FA 验证通过`,
      variant: "success",
    });
    setPending2fa(null);
    setTotpInput("");
    setTotpError(null);
    if (isAuthenticated) {
      void refreshAdminData();
    }
  };

  const wsBadgeState: WsConnectionState =
    status === "connected"
      ? "connected"
      : status === "connecting"
        ? "reconnecting"
        : "disconnected";

  const adminCtxValue = useMemo<AdminContextValue>(
    () => ({
      adminEmail,
      adminRole,
      isHydrated,
      isAuthenticated,
      isLoadingData,
      dataError,
      totpEnabled,
      session2faVerified,
      perAction2fa,
      setPerAction2fa,
      verifySession2fa,
      loginAdmin,
      logoutAdmin,
      refreshAdminData,
      hasRole,
      wsBadgeState,
      latencyMs,
      realtimeClient,
      apiClient,
      dashboardMetrics,
      users,
      setUsers,
      bots,
      setBots,
      strategies,
      setStrategies,
      modes,
      setModes,
      auditLogs,
      killSwitchStopNew,
      setKillSwitchStopNew,
      killSwitchCloseAll,
      setKillSwitchCloseAll,
      executeAuditedAction,
    }),
    [
      adminEmail,
      adminRole,
      apiClient,
      auditLogs,
      bots,
      dashboardMetrics,
      dataError,
      executeAuditedAction,
      hasRole,
      isHydrated,
      isAuthenticated,
      isLoadingData,
      killSwitchCloseAll,
      killSwitchStopNew,
      latencyMs,
      loginAdmin,
      logoutAdmin,
      modes,
      perAction2fa,
      realtimeClient,
      refreshAdminData,
      session2faVerified,
      totpEnabled,
      strategies,
      users,
      verifySession2fa,
      wsBadgeState,
    ]
  );

  return (
    <AdminContext.Provider value={adminCtxValue}>
      {children}

      <Dialog
        open={pending2fa !== null}
        onClose={() => {
          setPending2fa(null);
        }}
        title="管理员敏感操作 · 强制 2FA 二次验证"
        description={`操作：${pending2fa?.action ?? ""} · 目标：${pending2fa?.target ?? ""}`}
      >
        <div className="space-y-4 text-xs">
          <div className="flex items-center gap-2 rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/10 p-3 text-[#00E5FF]">
            <KeyRound className="h-4 w-4 shrink-0" />
            <span>请输入 Google Authenticator 6 位动态验证码以授权执行并记录不可篡改审计日志。</span>
          </div>
          <input
            type="text"
            inputMode="numeric"
            maxLength={6}
            value={totpInput}
            onChange={(e) => {
              setTotpInput(e.target.value);
            }}
            data-testid="admin-2fa-input"
            placeholder="输入 6 位数字验证码（如 123456）"
            className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2 text-base tracking-[0.28em] focus:border-[#00E5FF] focus:outline-none"
          />
          {totpError ? <p className="text-[#EA3943]">{totpError}</p> : null}
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setPending2fa(null);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              data-testid="admin-2fa-submit"
              disabled={submitting2fa}
              onClick={() => {
                void confirm2faSubmit();
              }}
            >
              {submitting2fa ? "提交中..." : "验证 2FA 并执行"}
            </Button>
          </div>
        </div>
      </Dialog>
    </AdminContext.Provider>
  );
}

export function useAdminContext(): AdminContextValue {
  const ctx = useContext(AdminContext);
  if (!ctx) {
    throw new Error("useAdminContext must be used inside AdminContextProvider");
  }
  return ctx;
}

export function useAdminRealtimeChannel<T = Record<string, unknown>>(
  channel: string
): RealtimeChannelState<T> {
  const { realtimeClient } = useAdminContext();
  return useRealtime<T>(channel, { client: realtimeClient });
}
