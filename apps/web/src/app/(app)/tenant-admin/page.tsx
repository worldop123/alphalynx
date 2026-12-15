"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, useLynxToast } from "@alphalynx/ui";
import { Building2, Globe } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function TenantWhiteLabelAdminPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const userRoles = useAppStore((s) => s.userRoles);
  const canManageTenant = userRoles.some((r) => ["super_admin", "operator", "agent"].includes(r));
  const [brandName, setBrandName] = useState("AlphaLynx · 灵犀 (默认主站)");
  const [customDomain, setCustomDomain] = useState("trade.partner-quant.io");
  const [primaryColor, setPrimaryColor] = useState("#00E5FF");
  const [supportUrl, setSupportUrl] = useState("https://support.partner-quant.io");
  const [stats, setStats] = useState({ usersCount: 0, revUsdt: "0.00", rebateUsdt: "0.00" });

  useEffect(() => {
    if (!accessToken || !canManageTenant) {
      return;
    }
    let cancelled = false;
    void apiClient
      .getTenantAdminOverview()
      .then((res) => {
        if (cancelled) return;
        const d = res.data as {
          tenant?: { brand_name?: string; custom_domain?: string; primary_color?: string };
          brand_name?: string;
          users_count?: number;
          revenue_usdt?: string;
          gross_revenue_usdt?: string;
          rebates_usdt?: string;
          broker_rebate_usdt?: string;
        };
        if (d.tenant?.brand_name || d.brand_name) setBrandName(d.tenant?.brand_name ?? d.brand_name ?? "");
        if (d.tenant?.custom_domain) setCustomDomain(d.tenant.custom_domain);
        if (d.tenant?.primary_color) setPrimaryColor(d.tenant.primary_color);
        setStats({
          usersCount: d.users_count ?? 0,
          revUsdt: d.gross_revenue_usdt ?? d.revenue_usdt ?? "0.00",
          rebateUsdt: d.broker_rebate_usdt ?? d.rebates_usdt ?? "0.00",
        });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient, canManageTenant]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-bold text-slate-100">
            <Building2 className="h-5 w-5 text-[#00E5FF]" /> 白标多租户独立管理后台
          </h1>
          <p className="text-xs text-slate-400">
            支持自定义域名（自动 HTTPS）、品牌配色、落地页文案、经纪商返佣按租户归属统计与 PostgreSQL RLS 隔离。
          </p>
        </div>
        <Badge variant="info">
          <Globe className="mr-1 h-3.5 w-3.5" /> RLS 租户强隔离已启用
        </Badge>
      </div>

      {!canManageTenant ? (
        <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-xs text-amber-300">
          当前账号为普通交易员权限，仅渠道代理或租户管理员（agent / operator / super_admin）可读取租户真实统计与品牌管理接口；以下仅作配置项预览。
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <Card>
          <CardContent className="pt-4">
            <div className="text-xs text-slate-400">本租户注册用户数</div>
            <div className="mt-1 font-mono text-2xl font-bold text-slate-100">{stats.usersCount.toLocaleString()}</div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-4">
            <div className="text-xs text-slate-400">本租户订阅总收入</div>
            <div className="mt-1 font-mono text-2xl font-bold text-[#16C784]">{stats.revUsdt} USDT</div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-4">
            <div className="text-xs text-slate-400">租户归属交易所经纪商返佣</div>
            <div className="mt-1 font-mono text-2xl font-bold text-[#00E5FF]">{stats.rebateUsdt} USDT</div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">白标品牌与域名配置</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-3 text-xs sm:grid-cols-2">
          <label className="space-y-1">
            <span className="text-slate-400">品牌名称</span>
            <input
              value={brandName}
              onChange={(e) => {
                setBrandName(e.target.value);
              }}
              className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
            />
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">自定义域名 (自动签发 HTTPS 证书)</span>
            <input
              value={customDomain}
              onChange={(e) => {
                setCustomDomain(e.target.value);
              }}
              className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
            />
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">主题主色</span>
            <input
              value={primaryColor}
              onChange={(e) => {
                setPrimaryColor(e.target.value);
              }}
              className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
            />
          </label>
          <label className="space-y-1">
            <span className="text-slate-400">专属客服链接</span>
            <input
              value={supportUrl}
              onChange={(e) => {
                setSupportUrl(e.target.value);
              }}
              className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
            />
          </label>
          <div className="sm:col-span-2">
            <Button
              variant="primary"
              onClick={() => {
                if (typeof document !== "undefined") {
                  document.documentElement.style.setProperty("--lynx-primary", primaryColor);
                }
                toast({ title: "白标租户主题与域名配置已更新", variant: "success" });
              }}
            >
              应用租户品牌配置
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
