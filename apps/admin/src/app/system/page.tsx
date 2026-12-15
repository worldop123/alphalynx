"use client";

import { Badge, Button, Tabs, TabsContent, TabsList, TabsTrigger } from "@alphalynx/ui";
import { Database, Plug, Server, Shield, Trash2 } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";

/**
 * 10 & 11. 系统管理与不可篡改审计日志：
 * 审计日志、RBAC、可编辑运行参数与出口 IP、白标租户/宏观事件/防作弊、全量外部集成密钥状态面板。
 */
export default function AdminSystemAuditPage(): ReactElement {
  const { auditLogs, executeAuditedAction, apiClient, isAuthenticated, setPerAction2fa } =
    useAdminContext();
  const [egressIps, setEgressIps] = useState(["107.167.13.67"]);
  const [newIp, setNewIp] = useState("");
  const [adminIpAllowlist, setAdminIpAllowlist] = useState<string[]>([]);
  const [newAdminIp, setNewAdminIp] = useState("");
  const [sysParams, setSysParams] = useState({
    max_orders_per_minute: 120,
    reconcile_interval_seconds: 60,
    centrifugo_batch_ms: 150,
    maintenance_mode: false,
    admin_require_2fa: false,
    allow_public_registration: true,
    require_invite_code: false,
    login_max_failed_attempts: 5,
    login_lockout_minutes: 15,
    jwt_access_token_expire_minutes: 30,
    exchange_http_timeout_seconds: 10,
    exchange_max_retries: 2,
    circuit_breaker_failure_threshold: 5,
    circuit_breaker_recovery_seconds: 30,
    default_locale: "zh-CN",
    brand_name: "AlphaLynx · 灵犀",
    brand_slogan: "洞见先机，纪律执行 / See the Alpha. Trade with Discipline.",
  });

  const [tenantSlug, setTenantSlug] = useState("partner-quant");
  const [tenantName, setTenantName] = useState("Partner Quant");
  const [tenantDomain, setTenantDomain] = useState("partner.dddzyw.com");
  const [tenants, setTenants] = useState<Array<Record<string, unknown>>>([]);
  const [editingTenantId, setEditingTenantId] = useState<string | null>(null);
  const [tenantEditForm, setTenantEditForm] = useState({
    brand_name: "",
    custom_domain: "",
    plan_tier: "pro",
    revenue_share_pct: "20.00",
    is_active: true,
  });

  const [macroCode, setMacroCode] = useState("FOMC");
  const [macroTitle, setMacroTitle] = useState("FOMC 利率决议");
  const [macroCountry, setMacroCountry] = useState("US");
  const [macroImpact, setMacroImpact] = useState<"low" | "medium" | "high">("high");
  const [macroEvents, setMacroEvents] = useState<Array<Record<string, unknown>>>([]);

  const [antiCheatFlags, setAntiCheatFlags] = useState<Array<Record<string, unknown>>>([]);
  const [integrations, setIntegrations] = useState<Record<string, unknown> | null>(null);
  const [intForm, setIntForm] = useState({
    datahub_s3_bucket: "",
    datahub_s3_endpoint: "",
    datahub_s3_access_key: "",
    datahub_s3_secret_key: "",
    cloudflare_account_id: "",
    cloudflare_tunnel_domain: "",
    cloudflare_api_token: "",
    smtp_host: "",
    smtp_port: 465,
    smtp_username: "",
    smtp_password: "",
    email_from: "",
    feishu_webhook_url: "",
    feishu_app_id: "",
    feishu_app_secret: "",
    telegram_chat_id: "",
    telegram_group_id: "",
    telegram_bot_token: "",
    nowpayments_api_key: "",
    nowpayments_ipn_secret: "",
    stripe_api_key: "",
    stripe_webhook_secret: "",
    payment_sandbox_stub_enabled: false,
    google_oauth_client_id: "",
    google_oauth_client_secret: "",
    google_oauth_redirect_uri: "",
    okx_broker_tag: "",
    binance_broker_id: "",
  });
  const [datahubKeyTarget, setDatahubKeyTarget] = useState("coingecko");
  const [datahubKeyValue, setDatahubKeyValue] = useState("");
  const [aiKeyTarget, setAiKeyTarget] = useState("deepseek");
  const [aiKeyValue, setAiKeyValue] = useState("");

  const syncIntegrationsState = (data: Record<string, unknown>): void => {
    setIntegrations(data);
    const r2 = (data.r2_storage as Record<string, unknown> | undefined) ?? {};
    const cf = (data.cloudflare_tunnel as Record<string, unknown> | undefined) ?? {};
    const notif = (data.notifications as Record<string, unknown> | undefined) ?? {};
    const pay = (data.payments as Record<string, unknown> | undefined) ?? {};
    const oauth = (data.oauth_and_brokers as Record<string, unknown> | undefined) ?? {};
    setIntForm((prev) => ({
      ...prev,
      datahub_s3_bucket: String(r2.bucket ?? ""),
      datahub_s3_endpoint: String(r2.endpoint ?? ""),
      cloudflare_account_id: String(cf.account_id ?? ""),
      cloudflare_tunnel_domain: String(cf.domain ?? ""),
      smtp_host: String(notif.smtp_host ?? ""),
      smtp_port: Number(notif.smtp_port ?? 465),
      smtp_username: String(notif.smtp_username ?? ""),
      email_from: String(notif.smtp_from ?? ""),
      feishu_webhook_url: String(notif.feishu_webhook_url ?? ""),
      feishu_app_id: String(notif.feishu_app_id ?? ""),
      telegram_chat_id: String(notif.telegram_chat_id ?? ""),
      telegram_group_id: String(notif.telegram_group_id ?? ""),
      payment_sandbox_stub_enabled: Boolean(pay.sandbox_stub_enabled ?? false),
      google_oauth_client_id: String(oauth.google_oauth_client_id ?? ""),
      google_oauth_redirect_uri: String(oauth.google_oauth_redirect_uri ?? ""),
      okx_broker_tag: String(oauth.okx_broker_tag ?? ""),
      binance_broker_id: String(oauth.binance_broker_id ?? ""),
    }));
  };

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }
    void Promise.all([
      apiClient.adminGetSystemOverview(),
      apiClient.adminGetSystemIntegrations().catch(() => null),
      apiClient.adminListTenants().catch(() => null),
      apiClient.adminListMacroEvents().catch(() => null),
    ]).then(([sysRes, intRes, tenRes, macroRes]) => {
      const d = sysRes.data as {
        egress_ips?: string[];
        admin_ip_allowlist?: string[];
        admin_require_2fa?: boolean;
        params?: Partial<typeof sysParams>;
      };
      if (Array.isArray(d.egress_ips) && d.egress_ips.length > 0) {
        setEgressIps(d.egress_ips);
      }
      if (Array.isArray(d.admin_ip_allowlist)) {
        setAdminIpAllowlist(d.admin_ip_allowlist);
      }
      if (d.params) {
        setSysParams((prev) => ({
          ...prev,
          ...d.params,
          admin_require_2fa: Boolean(d.admin_require_2fa ?? d.params?.admin_require_2fa),
        }));
      }
      if (intRes?.data) {
        syncIntegrationsState(intRes.data);
      }
      if (Array.isArray(tenRes?.data)) {
        setTenants(tenRes.data);
      }
      if (Array.isArray(macroRes?.data)) {
        setMacroEvents(macroRes.data);
      }
    }).catch(() => undefined);
  }, [apiClient, isAuthenticated]);

  const saveSystemParams = (
    nextIps: string[] = egressIps,
    nextParams = sysParams,
    nextAllowlist: string[] = adminIpAllowlist
  ): void => {
    executeAuditedAction({
      action: "system.params.update",
      target: "runtime_params",
      before: {},
      after: { ...nextParams, egress_ips: nextIps, admin_ip_allowlist: nextAllowlist },
      onExecute: () => {
        setEgressIps(nextIps);
        setAdminIpAllowlist(nextAllowlist);
        setPerAction2fa(nextParams.admin_require_2fa);
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminUpdateSystemParams(
          {
            ...nextParams,
            egress_ips: nextIps,
            admin_ip_allowlist: nextAllowlist,
          },
          totpCode
        );
      },
    });
  };

  const saveIntegrationsConfig = (): void => {
    const payload: Record<string, unknown> = {
      datahub_s3_bucket: intForm.datahub_s3_bucket.trim(),
      datahub_s3_endpoint: intForm.datahub_s3_endpoint.trim(),
      cloudflare_account_id: intForm.cloudflare_account_id.trim(),
      cloudflare_tunnel_domain: intForm.cloudflare_tunnel_domain.trim(),
      smtp_host: intForm.smtp_host.trim(),
      smtp_port: Number(intForm.smtp_port) || 465,
      smtp_username: intForm.smtp_username.trim(),
      email_from: intForm.email_from.trim(),
      feishu_webhook_url: intForm.feishu_webhook_url.trim(),
      feishu_app_id: intForm.feishu_app_id.trim(),
      telegram_chat_id: intForm.telegram_chat_id.trim(),
      telegram_group_id: intForm.telegram_group_id.trim(),
      payment_sandbox_stub_enabled: intForm.payment_sandbox_stub_enabled,
      google_oauth_client_id: intForm.google_oauth_client_id.trim(),
      google_oauth_redirect_uri: intForm.google_oauth_redirect_uri.trim(),
      okx_broker_tag: intForm.okx_broker_tag.trim(),
      binance_broker_id: intForm.binance_broker_id.trim(),
    };
    const optionalSecrets: Array<[string, string]> = [
      ["datahub_s3_access_key", intForm.datahub_s3_access_key],
      ["datahub_s3_secret_key", intForm.datahub_s3_secret_key],
      ["cloudflare_api_token", intForm.cloudflare_api_token],
      ["smtp_password", intForm.smtp_password],
      ["feishu_app_secret", intForm.feishu_app_secret],
      ["telegram_bot_token", intForm.telegram_bot_token],
      ["nowpayments_api_key", intForm.nowpayments_api_key],
      ["nowpayments_ipn_secret", intForm.nowpayments_ipn_secret],
      ["stripe_api_key", intForm.stripe_api_key],
      ["stripe_webhook_secret", intForm.stripe_webhook_secret],
      ["google_oauth_client_secret", intForm.google_oauth_client_secret],
    ];
    for (const [k, v] of optionalSecrets) {
      if (v.trim()) {
        payload[k] = v.trim();
      }
    }
    if (datahubKeyValue.trim()) {
      payload.datahub_keys = { [datahubKeyTarget]: datahubKeyValue.trim() };
    }
    if (aiKeyValue.trim()) {
      payload.ai_keys = { [aiKeyTarget]: aiKeyValue.trim() };
    }
    executeAuditedAction({
      action: "system.integrations.update",
      target: "external_integrations",
      before: {},
      after: {
        updated_keys: Object.keys(payload),
      },
      onExecute: () => {
        setIntForm((p) => ({
          ...p,
          datahub_s3_access_key: "",
          datahub_s3_secret_key: "",
          cloudflare_api_token: "",
          smtp_password: "",
          feishu_app_secret: "",
          telegram_bot_token: "",
          nowpayments_api_key: "",
          nowpayments_ipn_secret: "",
          stripe_api_key: "",
          stripe_webhook_secret: "",
          google_oauth_client_secret: "",
        }));
        setDatahubKeyValue("");
        setAiKeyValue("");
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminUpdateSystemIntegrations(payload, totpCode);
        const refreshed = await apiClient.adminGetSystemIntegrations();
        syncIntegrationsState(refreshed.data);
      },
    });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <Server className="h-6 w-6 text-[#00E5FF]" />
          <span>系统治理、RBAC 与操作审计日志</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          全量运行参数、出口 IP、2FA 策略、白标租户、宏观日历与外部集成状态在线治理
        </p>
      </div>

      <Tabs defaultValue="audit">
        <TabsList>
          <TabsTrigger value="audit">操作审计日志 ({auditLogs.length})</TabsTrigger>
          <TabsTrigger value="infra">运行参数与出口 IP</TabsTrigger>
          <TabsTrigger value="integrations">外部集成与密钥状态</TabsTrigger>
          <TabsTrigger value="v2gov">白标租户 / 宏观日历 / 大赛防作弊</TabsTrigger>
          <TabsTrigger value="rbac">RBAC 权限矩阵</TabsTrigger>
        </TabsList>

        <TabsContent value="audit">
          <div data-testid="admin-audit-logs" className="space-y-3 text-xs">
            {auditLogs.map((log) => (
              <div key={log.id} className="lynx-glass rounded-2xl p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="cyan">{log.action}</Badge>
                    <span className="lynx-mono-num font-bold">{log.target}</span>
                    {log.totpVerified ? (
                      <Badge variant="profit">2FA Verified ✓</Badge>
                    ) : (
                      <Badge variant="default">Standard Audit</Badge>
                    )}
                  </div>
                  <div className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                    {log.actorEmail} ({log.actorRole}) · {log.timestamp}
                  </div>
                </div>

                <div className="mt-2.5 grid gap-2 sm:grid-cols-2">
                  <div className="rounded-lg bg-black/30 p-2">
                    <div className="mb-1 text-[10px] text-[var(--lynx-text-muted)]">修改前 (Before)</div>
                    <pre className="lynx-mono-num overflow-x-auto text-[11px] text-slate-300">
                      {JSON.stringify(log.before)}
                    </pre>
                  </div>
                  <div className="rounded-lg bg-black/30 p-2">
                    <div className="mb-1 text-[10px] text-[#16C784]">修改后 (After)</div>
                    <pre className="lynx-mono-num overflow-x-auto text-[11px] text-[#16C784]">
                      {JSON.stringify(log.after)}
                    </pre>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="infra">
          <div className="grid gap-5 text-xs lg:grid-cols-2">
            <div className="lynx-glass space-y-3 rounded-2xl p-5">
              <h2 className="text-sm font-bold">系统运行参数、安全鉴权与品牌全局配置</h2>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">每分钟最大下单数</label>
                  <input
                    type="number"
                    value={sysParams.max_orders_per_minute}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, max_orders_per_minute: Number(e.target.value) }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">私有流校对周期 (秒)</label>
                  <input
                    type="number"
                    value={sysParams.reconcile_interval_seconds}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, reconcile_interval_seconds: Number(e.target.value) }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">Centrifugo 批合并 (ms)</label>
                  <input
                    type="number"
                    value={sysParams.centrifugo_batch_ms}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, centrifugo_batch_ms: Number(e.target.value) }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">登录失败锁定阈值</label>
                  <input
                    type="number"
                    value={sysParams.login_max_failed_attempts}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, login_max_failed_attempts: Number(e.target.value) }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">登录锁定时长 (分钟)</label>
                  <input
                    type="number"
                    value={sysParams.login_lockout_minutes}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, login_lockout_minutes: Number(e.target.value) }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">JWT 会话有效期 (分钟)</label>
                  <input
                    type="number"
                    value={sysParams.jwt_access_token_expire_minutes}
                    onChange={(e) => {
                      setSysParams((p) => ({
                        ...p,
                        jwt_access_token_expire_minutes: Number(e.target.value),
                      }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">交易所请求超时 (秒)</label>
                  <input
                    type="number"
                    step="0.5"
                    value={sysParams.exchange_http_timeout_seconds}
                    onChange={(e) => {
                      setSysParams((p) => ({
                        ...p,
                        exchange_http_timeout_seconds: Number(e.target.value),
                      }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">交易所重试次数</label>
                  <input
                    type="number"
                    value={sysParams.exchange_max_retries}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, exchange_max_retries: Number(e.target.value) }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">熔断失败阈值</label>
                  <input
                    type="number"
                    value={sysParams.circuit_breaker_failure_threshold}
                    onChange={(e) => {
                      setSysParams((p) => ({
                        ...p,
                        circuit_breaker_failure_threshold: Number(e.target.value),
                      }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">熔断恢复窗口 (秒)</label>
                  <input
                    type="number"
                    value={sysParams.circuit_breaker_recovery_seconds}
                    onChange={(e) => {
                      setSysParams((p) => ({
                        ...p,
                        circuit_breaker_recovery_seconds: Number(e.target.value),
                      }));
                    }}
                    className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">默认语言</label>
                  <select
                    value={sysParams.default_locale}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, default_locale: e.target.value }));
                    }}
                    className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  >
                    <option value="zh-CN">简体中文 (zh-CN)</option>
                    <option value="en-US">English (en-US)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[var(--lynx-text-muted)]">平台品牌名称</label>
                  <input
                    type="text"
                    value={sysParams.brand_name}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, brand_name: e.target.value }));
                    }}
                    className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">平台宣传标语</label>
                <input
                  type="text"
                  value={sysParams.brand_slogan}
                  onChange={(e) => {
                    setSysParams((p) => ({ ...p, brand_slogan: e.target.value }));
                  }}
                  className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                />
              </div>
              <div className="flex flex-wrap gap-4 pt-1">
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={sysParams.maintenance_mode}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, maintenance_mode: e.target.checked }));
                    }}
                  />
                  <span>全局维护模式</span>
                </label>
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={sysParams.admin_require_2fa}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, admin_require_2fa: e.target.checked }));
                    }}
                  />
                  <span>后端强制逐次校验 2FA</span>
                </label>
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={sysParams.allow_public_registration}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, allow_public_registration: e.target.checked }));
                    }}
                  />
                  <span>开放公开注册</span>
                </label>
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={sysParams.require_invite_code}
                    onChange={(e) => {
                      setSysParams((p) => ({ ...p, require_invite_code: e.target.checked }));
                    }}
                  />
                  <span>注册强制填写邀请码</span>
                </label>
              </div>
              <Button
                variant="primary"
                size="sm"
                onClick={() => {
                  saveSystemParams(egressIps, sysParams, adminIpAllowlist);
                }}
              >
                保存系统运行参数
              </Button>
            </div>

            <div className="lynx-glass space-y-4 rounded-2xl p-5">
              <div className="space-y-3">
                <h2 className="text-sm font-bold">平台交易引擎固定出口 IP 白名单</h2>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={newIp}
                    onChange={(e) => {
                      setNewIp(e.target.value);
                    }}
                    placeholder="新增出口 IP，如 203.0.113.12"
                    className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                  <Button
                    variant="primary"
                    size="sm"
                    onClick={() => {
                      const ip = newIp.trim();
                      if (!ip) {
                        return;
                      }
                      const nextIps = [...new Set([...egressIps, ip])];
                      setNewIp("");
                      saveSystemParams(nextIps, sysParams, adminIpAllowlist);
                    }}
                  >
                    添加 IP
                  </Button>
                </div>
                <div className="flex flex-wrap gap-2">
                  {egressIps.map((ip) => (
                    <span
                      key={ip}
                      className="lynx-mono-num inline-flex items-center gap-1.5 rounded-lg border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-2.5 py-1 text-[#00E5FF]"
                    >
                      <span>{ip}</span>
                      <button
                        type="button"
                        onClick={() => {
                          const nextIps = egressIps.filter((x) => x !== ip);
                          saveSystemParams(nextIps, sysParams, adminIpAllowlist);
                        }}
                      >
                        <Trash2 className="h-3 w-3 text-[#EA3943]" />
                      </button>
                    </span>
                  ))}
                </div>
              </div>

              <div className="space-y-3 border-t border-[var(--lynx-glass-border)] pt-3">
                <h2 className="text-sm font-bold">管理后台访问 IP 白名单（留空代表不限制）</h2>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={newAdminIp}
                    onChange={(e) => {
                      setNewAdminIp(e.target.value);
                    }}
                    placeholder="添加允许登录后台的管理员 IP"
                    className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      const ip = newAdminIp.trim();
                      if (!ip) {
                        return;
                      }
                      const nextList = [...new Set([...adminIpAllowlist, ip])];
                      setNewAdminIp("");
                      saveSystemParams(egressIps, sysParams, nextList);
                    }}
                  >
                    添加后台白名单
                  </Button>
                </div>
                <div className="flex flex-wrap gap-2">
                  {adminIpAllowlist.length === 0 ? (
                    <span className="text-[var(--lynx-text-muted)]">当前不限制管理员来访 IP</span>
                  ) : (
                    adminIpAllowlist.map((ip) => (
                      <span
                        key={ip}
                        className="lynx-mono-num inline-flex items-center gap-1.5 rounded-lg border border-amber-400/40 bg-amber-500/10 px-2.5 py-1 text-amber-300"
                      >
                        <span>{ip}</span>
                        <button
                          type="button"
                          onClick={() => {
                            const nextList = adminIpAllowlist.filter((x) => x !== ip);
                            saveSystemParams(egressIps, sysParams, nextList);
                          }}
                        >
                          <Trash2 className="h-3 w-3 text-[#EA3943]" />
                        </button>
                      </span>
                    ))
                  )}
                </div>
              </div>

              <div className="space-y-2 border-t border-[var(--lynx-glass-border)] pt-3">
                <div className="flex items-center gap-1.5 font-bold">
                  <Database className="h-4 w-4 text-[#16C784]" />
                  <span>基础设施状态</span>
                </div>
                <div className="flex justify-between rounded-xl bg-black/25 px-3 py-2">
                  <span>arq 回测与异步队列</span>
                  <span className="lynx-mono-num text-[#16C784]">Active</span>
                </div>
              </div>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="integrations">
          <div className="lynx-glass space-y-5 rounded-2xl p-5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Plug className="h-4 w-4 text-[#00E5FF]" />
                <h2 className="text-sm font-bold">
                  外部集成、对象存储、通知通道、支付网关、OAuth 与数据源在线编辑
                </h2>
              </div>
              <Button variant="primary" size="sm" onClick={saveIntegrationsConfig}>
                保存外部集成与密钥配置
              </Button>
            </div>

            {integrations ? (
              <div className="space-y-5">
                <div className="grid gap-4 md:grid-cols-2">
                  <div className="space-y-2.5 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-4">
                    <div className="font-bold text-[#00E5FF]">Cloudflare R2 对象存储 & 账号参数</div>
                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="mb-1 block text-[var(--lynx-text-muted)]">R2 Bucket</label>
                        <input
                          type="text"
                          value={intForm.datahub_s3_bucket}
                          onChange={(e) => {
                            setIntForm((p) => ({ ...p, datahub_s3_bucket: e.target.value }));
                          }}
                          className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                        />
                      </div>
                      <div>
                        <label className="mb-1 block text-[var(--lynx-text-muted)]">CF Account ID</label>
                        <input
                          type="text"
                          value={intForm.cloudflare_account_id}
                          onChange={(e) => {
                            setIntForm((p) => ({ ...p, cloudflare_account_id: e.target.value }));
                          }}
                          className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                        />
                      </div>
                    </div>
                    <div>
                      <label className="mb-1 block text-[var(--lynx-text-muted)]">S3 Endpoint</label>
                      <input
                        type="text"
                        value={intForm.datahub_s3_endpoint}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, datahub_s3_endpoint: e.target.value }));
                        }}
                        className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="password"
                        value={intForm.datahub_s3_access_key}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, datahub_s3_access_key: e.target.value }));
                        }}
                        placeholder={`Access Key (${String((integrations.r2_storage as Record<string, unknown> | undefined)?.access_key_masked ?? "未设置")})`}
                        className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="password"
                        value={intForm.datahub_s3_secret_key}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, datahub_s3_secret_key: e.target.value }));
                        }}
                        placeholder="新 Secret Key（留空不改）"
                        className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="text"
                        value={intForm.cloudflare_tunnel_domain}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, cloudflare_tunnel_domain: e.target.value }));
                        }}
                        placeholder="主域名 / 隧道域名"
                        className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="password"
                        value={intForm.cloudflare_api_token}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, cloudflare_api_token: e.target.value }));
                        }}
                        placeholder={`CF Token (${String((integrations.cloudflare_tunnel as Record<string, unknown> | undefined)?.api_token_masked ?? "未设置")})`}
                        className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                  </div>

                  <div className="space-y-2.5 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-4">
                    <div className="font-bold text-[#16C784]">邮件 SMTP / 飞书 / Telegram 通知通道</div>
                    <div className="grid grid-cols-3 gap-2">
                      <input
                        type="text"
                        value={intForm.smtp_host}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, smtp_host: e.target.value }));
                        }}
                        placeholder="SMTP Host"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="number"
                        value={intForm.smtp_port}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, smtp_port: Number(e.target.value) }));
                        }}
                        placeholder="Port"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="text"
                        value={intForm.smtp_username}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, smtp_username: e.target.value }));
                        }}
                        placeholder="SMTP 账号"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="password"
                        value={intForm.smtp_password}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, smtp_password: e.target.value }));
                        }}
                        placeholder="SMTP 授权码（留空不改）"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="text"
                        value={intForm.feishu_webhook_url}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, feishu_webhook_url: e.target.value }));
                        }}
                        placeholder="飞书机器人 Webhook URL"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-3 gap-2">
                      <input
                        type="password"
                        value={intForm.telegram_bot_token}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, telegram_bot_token: e.target.value }));
                        }}
                        placeholder="Telegram Bot Token"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="text"
                        value={intForm.telegram_chat_id}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, telegram_chat_id: e.target.value }));
                        }}
                        placeholder="Telegram Chat ID"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="text"
                        value={intForm.telegram_group_id}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, telegram_group_id: e.target.value }));
                        }}
                        placeholder="Telegram 群组 ID"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                  </div>
                </div>

                <div className="grid gap-4 md:grid-cols-2">
                  <div className="space-y-2.5 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-4">
                    <div className="font-bold text-amber-300">支付网关 / Google OAuth / 交易所经纪商 Tag</div>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="password"
                        value={intForm.nowpayments_api_key}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, nowpayments_api_key: e.target.value }));
                        }}
                        placeholder={`NOWPayments Key (${String((integrations.payments as Record<string, unknown> | undefined)?.nowpayments_masked ?? "未设置")})`}
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="password"
                        value={intForm.stripe_api_key}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, stripe_api_key: e.target.value }));
                        }}
                        placeholder={`Stripe Key (${String((integrations.payments as Record<string, unknown> | undefined)?.stripe_masked ?? "未设置")})`}
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="text"
                        value={intForm.google_oauth_client_id}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, google_oauth_client_id: e.target.value }));
                        }}
                        placeholder="Google OAuth Client ID"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="password"
                        value={intForm.google_oauth_client_secret}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, google_oauth_client_secret: e.target.value }));
                        }}
                        placeholder="Google OAuth Secret（留空不改）"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="text"
                        value={intForm.okx_broker_tag}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, okx_broker_tag: e.target.value }));
                        }}
                        placeholder="OKX Broker Tag"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                      <input
                        type="text"
                        value={intForm.binance_broker_id}
                        onChange={(e) => {
                          setIntForm((p) => ({ ...p, binance_broker_id: e.target.value }));
                        }}
                        placeholder="Binance Broker ID"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <label className="inline-flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={intForm.payment_sandbox_stub_enabled}
                        onChange={(e) => {
                          setIntForm((p) => ({
                            ...p,
                            payment_sandbox_stub_enabled: e.target.checked,
                          }));
                        }}
                      />
                      <span>开启沙盒模拟支付回调（仅测试环境使用）</span>
                    </label>
                  </div>

                  <div className="space-y-3 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-4">
                    <div className="font-bold text-[#00E5FF]">DataHub 行情数据源 & AI 模型密钥在线注入</div>
                    <div className="grid grid-cols-2 gap-2">
                      <select
                        value={datahubKeyTarget}
                        onChange={(e) => {
                          setDatahubKeyTarget(e.target.value);
                        }}
                        className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      >
                        {Object.keys(
                          (integrations.datahub_sources as Record<string, boolean> | undefined) ?? {}
                        ).map((k) => (
                          <option key={k} value={k}>
                            数据源: {k}
                          </option>
                        ))}
                        <option value="alpaca_key">alpaca_key</option>
                        <option value="alpaca_secret">alpaca_secret</option>
                      </select>
                      <input
                        type="password"
                        value={datahubKeyValue}
                        onChange={(e) => {
                          setDatahubKeyValue(e.target.value);
                        }}
                        placeholder="输入或更新 DataHub API Key"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <select
                        value={aiKeyTarget}
                        onChange={(e) => {
                          setAiKeyTarget(e.target.value);
                        }}
                        className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      >
                        {Object.keys(
                          (integrations.ai_providers as Record<string, boolean> | undefined) ?? {}
                        )
                          .filter((k) => k !== "ollama")
                          .map((k) => (
                            <option key={k} value={k}>
                              AI 模型: {k}
                            </option>
                          ))}
                      </select>
                      <input
                        type="password"
                        value={aiKeyValue}
                        onChange={(e) => {
                          setAiKeyValue(e.target.value);
                        }}
                        placeholder="输入或更新 AI Provider API Key"
                        className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/35 px-2.5 py-1.5"
                      />
                    </div>
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {Object.entries(
                        (integrations.datahub_sources as Record<string, boolean> | undefined) ?? {}
                      ).map(([k, ok]) => (
                        <Badge key={k} variant={ok ? "profit" : "default"}>
                          {k}: {ok ? "ON" : "OFF"}
                        </Badge>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            ) : (
              <div className="text-[var(--lynx-text-muted)]">登录后加载实时集成状态与编辑器</div>
            )}
          </div>
        </TabsContent>

        <TabsContent value="v2gov">
          <div className="grid gap-4 text-xs md:grid-cols-3">
            <div className="lynx-glass space-y-2.5 rounded-2xl p-5">
              <h2 className="text-sm font-bold text-[#00E5FF]">白标租户管理与创建</h2>
              <input
                type="text"
                value={tenantSlug}
                onChange={(e) => {
                  setTenantSlug(e.target.value);
                }}
                placeholder="租户 Slug"
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
              <input
                type="text"
                value={tenantName}
                onChange={(e) => {
                  setTenantName(e.target.value);
                }}
                placeholder="品牌名称"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
              <input
                type="text"
                value={tenantDomain}
                onChange={(e) => {
                  setTenantDomain(e.target.value);
                }}
                placeholder="自定义域名"
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
              <Button
                size="sm"
                variant="primary"
                onClick={() => {
                  executeAuditedAction({
                    action: "create_whitelabel_tenant",
                    target: tenantSlug,
                    before: {},
                    after: { slug: tenantSlug, name: tenantName, domain: tenantDomain },
                    onExecute: () => undefined,
                    onExecuteAsync: async (totpCode) => {
                      await apiClient.adminCreateTenant(
                        {
                          slug: tenantSlug.trim(),
                          name: tenantName.trim(),
                          brand_name: tenantName.trim(),
                          custom_domain: tenantDomain.trim(),
                        },
                        totpCode
                      );
                      const listRes = await apiClient.adminListTenants();
                      setTenants(listRes.data);
                    },
                  });
                }}
              >
                新建并签发白标租户
              </Button>
              <div className="max-h-56 space-y-2 overflow-y-auto pt-2">
                {tenants.map((t) => {
                  const tid = String(t.id ?? "");
                  const isEditing = editingTenantId === tid;
                  return (
                    <div
                      key={tid}
                      className="space-y-1.5 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-bold text-white">{String(t.brand_name ?? t.slug)}</span>
                        <div className="flex items-center gap-1.5">
                          <Badge variant={t.is_active ? "profit" : "loss"}>
                            {t.is_active ? "启用" : "停用"}
                          </Badge>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setEditingTenantId(isEditing ? null : tid);
                              setTenantEditForm({
                                brand_name: String(t.brand_name ?? ""),
                                custom_domain: String(t.custom_domain ?? ""),
                                plan_tier: String(t.plan_tier ?? "pro"),
                                revenue_share_pct: String(t.revenue_share_pct ?? "20.00"),
                                is_active: Boolean(t.is_active ?? true),
                              });
                            }}
                          >
                            {isEditing ? "取消" : "编辑"}
                          </Button>
                        </div>
                      </div>
                      <div className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                        {String(t.slug)} · {String(t.custom_domain ?? "无独立域名")} · 分成 {String(t.revenue_share_pct ?? "0")}%
                      </div>
                      {isEditing && (
                        <div className="space-y-1.5 border-t border-[var(--lynx-glass-border)] pt-2">
                          <input
                            type="text"
                            value={tenantEditForm.brand_name}
                            onChange={(e) => {
                              setTenantEditForm((f) => ({ ...f, brand_name: e.target.value }));
                            }}
                            placeholder="品牌名称"
                            className="w-full rounded bg-black/40 px-2 py-1"
                          />
                          <input
                            type="text"
                            value={tenantEditForm.custom_domain}
                            onChange={(e) => {
                              setTenantEditForm((f) => ({ ...f, custom_domain: e.target.value }));
                            }}
                            placeholder="自定义域名"
                            className="lynx-mono-num w-full rounded bg-black/40 px-2 py-1"
                          />
                          <div className="grid grid-cols-2 gap-1.5">
                            <input
                              type="text"
                              value={tenantEditForm.revenue_share_pct}
                              onChange={(e) => {
                                setTenantEditForm((f) => ({ ...f, revenue_share_pct: e.target.value }));
                              }}
                              placeholder="分成比例 %"
                              className="lynx-mono-num rounded bg-black/40 px-2 py-1"
                            />
                            <label className="inline-flex items-center gap-1.5 px-1">
                              <input
                                type="checkbox"
                                checked={tenantEditForm.is_active}
                                onChange={(e) => {
                                  setTenantEditForm((f) => ({ ...f, is_active: e.target.checked }));
                                }}
                              />
                              <span>启用租户</span>
                            </label>
                          </div>
                          <Button
                            size="sm"
                            variant="primary"
                            onClick={() => {
                              executeAuditedAction({
                                action: "tenant.update",
                                target: tid,
                                before: t,
                                after: tenantEditForm,
                                onExecute: () => {
                                  setEditingTenantId(null);
                                },
                                onExecuteAsync: async (totpCode) => {
                                  await apiClient.adminUpdateTenant(tid, tenantEditForm, totpCode);
                                  const listRes = await apiClient.adminListTenants();
                                  setTenants(listRes.data);
                                },
                              });
                            }}
                          >
                            保存租户变更
                          </Button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>

            <div className="lynx-glass space-y-2.5 rounded-2xl p-5">
              <h2 className="text-sm font-bold text-amber-300">宏观经济事件日历管理</h2>
              <div className="grid grid-cols-2 gap-2">
                <input
                  type="text"
                  value={macroCode}
                  onChange={(e) => {
                    setMacroCode(e.target.value);
                  }}
                  placeholder="事件代码（如 FOMC / CPI）"
                  className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                />
                <input
                  type="text"
                  value={macroCountry}
                  onChange={(e) => {
                    setMacroCountry(e.target.value);
                  }}
                  placeholder="国家代码（如 US）"
                  className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                />
              </div>
              <input
                type="text"
                value={macroTitle}
                onChange={(e) => {
                  setMacroTitle(e.target.value);
                }}
                placeholder="事件标题"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
              <select
                value={macroImpact}
                onChange={(e) => {
                  setMacroImpact(e.target.value as "low" | "medium" | "high");
                }}
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              >
                <option value="high">高影响 (high)</option>
                <option value="medium">中影响 (medium)</option>
                <option value="low">低影响 (low)</option>
              </select>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  executeAuditedAction({
                    action: "upsert_macro_calendar",
                    target: macroCode,
                    before: {},
                    after: { code: macroCode, title: macroTitle, impact: macroImpact },
                    onExecute: () => undefined,
                    onExecuteAsync: async (totpCode) => {
                      await apiClient.adminCreateMacroEvent(
                        {
                          code: macroCode.trim(),
                          title: macroTitle.trim(),
                          country: macroCountry.trim() || "US",
                          impact_level: macroImpact,
                          event_time_utc: new Date(Date.now() + 86400_000).toISOString(),
                        },
                        totpCode
                      );
                      const listRes = await apiClient.adminListMacroEvents();
                      setMacroEvents(listRes.data);
                    },
                  });
                }}
              >
                发布宏观事件节点
              </Button>
              <div className="max-h-56 space-y-2 overflow-y-auto pt-2">
                {macroEvents.map((ev) => {
                  const eid = String(ev.id ?? "");
                  return (
                    <div
                      key={eid}
                      className="flex items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-2.5"
                    >
                      <div>
                        <div className="font-bold text-white">
                          [{String(ev.code ?? "")}] {String(ev.title ?? "")}
                        </div>
                        <div className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                          {String(ev.country ?? "")} · {String(ev.impact_level ?? "")} ·{" "}
                          {String(ev.event_time_utc ?? "").slice(0, 16)}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          executeAuditedAction({
                            action: "delete_macro_event",
                            target: eid,
                            before: ev,
                            after: { deleted: true },
                            onExecute: () => {
                              setMacroEvents((prev) => prev.filter((item) => String(item.id) !== eid));
                            },
                            onExecuteAsync: async (totpCode) => {
                              await apiClient.adminDeleteMacroEvent(eid, totpCode);
                            },
                          });
                        }}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-[#EA3943]" />
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>

            <div className="lynx-glass space-y-2.5 rounded-2xl p-5">
              <h2 className="text-sm font-bold text-[#16C784]">Hub 模拟大赛与防作弊审计</h2>
              <p className="text-[var(--lynx-text-muted)]">
                扫描刷单刷业绩、同人多号互跟异常标记。
              </p>
              <Button
                size="sm"
                variant="danger"
                onClick={() => {
                  executeAuditedAction({
                    action: "scan_hub_anti_cheat",
                    target: "all",
                    before: {},
                    after: { scanned: true },
                    onExecute: () => undefined,
                    onExecuteAsync: async () => {
                      const res = await apiClient.adminListAntiCheatFlags();
                      setAntiCheatFlags(res.data);
                    },
                  });
                }}
              >
                执行全站防作弊扫描
              </Button>
              <div className="max-h-32 overflow-y-auto text-[11px] text-slate-300">
                {antiCheatFlags.length === 0 ? "暂无异常作弊标记" : JSON.stringify(antiCheatFlags)}
              </div>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="rbac">
          <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
            <h2 className="flex items-center gap-1.5 text-sm font-bold">
              <Shield className="h-4 w-4 text-[#00E5FF]" />
              <span>RBAC 角色与权限边界（可在「用户管理」页直接修改任意账号角色）</span>
            </h2>
            {[
              { role: "super_admin", desc: "全权限：全局风控开关、RBAC 分配、资金打款审批、AI Key 管理" },
              { role: "operator", desc: "运营运维：策略上下架、雷达参数、用户套餐、机器人监控与暂停" },
              { role: "support", desc: "客服支持：只读用户信息与审计排查，不可修改风控或资金参数" },
              { role: "agent", desc: "渠道代理：仅查看名下邀请树与个人返佣账单" },
            ].map((r) => (
              <div
                key={r.role}
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-4 py-3"
              >
                <Badge variant="purple">{r.role}</Badge>
                <span className="flex-1 text-slate-300 sm:ml-3">{r.desc}</span>
              </div>
            ))}
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
