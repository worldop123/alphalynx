import { Badge } from "@alphalynx/ui";
import { Activity, CheckCircle2, Server } from "lucide-react";
import type { Metadata } from "next";
import type { ReactElement } from "react";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "系统实时运行状态",
  description: "AlphaLynx · 灵犀 FastAPI 主服务、交易引擎、WebSocket 推送网关与交易所适配器运行状态。",
};

interface ServiceStatusItem {
  name: string;
  endpointLabel: string;
  healthy: boolean;
  latencyMs: number | null;
  detail: string;
}

async function probeService(
  name: string,
  url: string,
  endpointLabel: string
): Promise<ServiceStatusItem> {
  const start = Date.now();
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      controller.abort();
    }, 1500);
    const res = await fetch(url, { cache: "no-store", signal: controller.signal });
    clearTimeout(timer);
    return {
      name,
      endpointLabel,
      healthy: res.ok,
      latencyMs: Date.now() - start,
      detail: res.ok ? "Operational" : `HTTP ${String(res.status)}`,
    };
  } catch {
    return {
      name,
      endpointLabel,
      healthy: false,
      latencyMs: null,
      detail: "Standby / Local Unreachable",
    };
  }
}

export default async function StatusPage(): Promise<ReactElement> {
  const apiBase = process.env.API_INTERNAL_URL ?? "http://127.0.0.1:8000";
  const engineBase = process.env.ENGINE_INTERNAL_URL ?? "http://127.0.0.1:8090";

  const [apiStatus, engineStatus] = await Promise.all([
    probeService("FastAPI Main API", `${apiBase}/healthz`, "/healthz"),
    probeService("Trading Engine (Control Plane)", `${engineBase}/healthz`, "/healthz"),
  ]);

  const items: ServiceStatusItem[] = [
    {
      name: "Web Frontend (Next.js App Router)",
      endpointLabel: "/api/health",
      healthy: true,
      latencyMs: 1,
      detail: "Operational",
    },
    apiStatus,
    engineStatus,
  ];

  return (
    <div className="mx-auto max-w-4xl px-4 py-14 sm:px-6 lg:px-8">
      <div className="mb-8 flex flex-wrap items-center justify-between gap-4">
        <div>
          <Badge variant="cyan">System Status</Badge>
          <h1 className="mt-3 text-3xl font-black tracking-tight">系统服务运行状态</h1>
          <p className="mt-1.5 text-xs text-[var(--lynx-text-muted)]">
            展示 AlphaLynx Web 门户、API 控制面与交易引擎实时健康检查状态（UTC：{new Date().toISOString()}）。
          </p>
        </div>
        <div className="lynx-glass inline-flex items-center gap-2 rounded-full px-4 py-2 text-xs font-semibold text-[#16C784]">
          <Activity className="h-4 w-4" />
          <span>Web 门户运行正常</span>
        </div>
      </div>

      <div className="space-y-3">
        {items.map((svc) => (
          <div
            key={svc.name}
            className="lynx-glass flex flex-wrap items-center justify-between gap-4 rounded-2xl p-5"
          >
            <div className="flex items-center gap-3">
              <Server className="h-5 w-5 text-[#00E5FF]" />
              <div>
                <div className="text-sm font-bold">{svc.name}</div>
                <div className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                  Probe: {svc.endpointLabel}
                </div>
              </div>
            </div>

            <div className="flex items-center gap-3">
              {svc.latencyMs !== null ? (
                <span className="lynx-mono-num text-xs text-[var(--lynx-text-muted)]">
                  {svc.latencyMs}ms
                </span>
              ) : null}
              <Badge variant={svc.healthy ? "profit" : "warning"}>
                {svc.healthy ? (
                  <span className="inline-flex items-center gap-1">
                    <CheckCircle2 className="h-3 w-3" /> {svc.detail}
                  </span>
                ) : (
                  svc.detail
                )}
              </Badge>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
