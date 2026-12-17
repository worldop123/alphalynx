"use client";

import { resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import {
  Badge,
  FlashCell,
  PieAllocation,
  StatCard,
  TradesTape,
} from "@alphalynx/ui";
import * as echarts from "echarts";
import { Activity, Bot, Compass, Radar, ShieldAlert } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useAdminContext, useAdminRealtimeChannel } from "../lib/adminContext";

interface LiveTradeRow {
  id: string;
  price: number;
  size: number;
  side: "buy" | "sell";
  timeLabel: string;
}

interface ExchangeHealthRow {
  exchange: string;
  label: string;
  type: string;
  connected_accounts: number;
  ws_channels: number;
}

/**
 * 1. 管理端实时仪表盘（订阅 admin 频道与后端实时接口刷新运营、风控、流连接与成本指标）。
 */
export default function AdminDashboardPage(): ReactElement {
  const adminStream = useAdminRealtimeChannel<{
    online_users?: number;
    mrr_usd?: number;
    arr_usd?: number;
    live_bots?: number;
    demo_bots?: number;
    private_ws_count?: number;
    p95_latency_ms?: number;
    radar_pairs?: number;
    ai_calls_today?: number;
    ai_cost_usd?: number;
  }>("admin:metrics");

  const riskStream = useAdminRealtimeChannel<{
    events?: Array<{ id: string; level: string; detail: string; time: string }>;
  }>("admin:risk");

  const { dashboardMetrics, isAuthenticated, bots, users, latencyMs, wsBadgeState } = useAdminContext();
  const [liveTrades, setLiveTrades] = useState<LiveTradeRow[]>([]);
  const [exHealth, setExHealth] = useState<ExchangeHealthRow[]>([]);
  const trendChartRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    const baseUrl = resolveRuntimeApiOrigin();
    const token =
      typeof window !== "undefined" ? window.localStorage.getItem("alphalynx_admin_token") : null;
    const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};

    void Promise.allSettled([
      fetch(`${baseUrl}/api/v1/market-data/trades?exchange=okx&symbol=BTC%2FUSDT%3AUSDT&limit=8`, {
        cache: "no-store",
      }).then((r) => (r.ok ? r.json() : null)),
      isAuthenticated && token
        ? fetch(`${baseUrl}/api/admin/v1/ops/exchanges/health`, {
            headers,
            cache: "no-store",
          }).then((r) => (r.ok ? r.json() : null))
        : Promise.resolve(null),
    ]).then(([trRes, exRes]) => {
      if (cancelled) return;
      if (trRes.status === "fulfilled" && Array.isArray(trRes.value?.data)) {
        setLiveTrades(
          trRes.value.data.slice(0, 8).map((t: Record<string, unknown>, idx: number) => ({
            id: String(t.id ?? `tr-${String(idx)}`),
            price: Number(t.price ?? 0),
            size: Number(t.size ?? 0),
            side: String(t.side) === "sell" ? "sell" : "buy",
            timeLabel: String(t.timeLabel ?? ""),
          }))
        );
      }
      if (exRes.status === "fulfilled" && Array.isArray(exRes.value?.data)) {
        setExHealth(
          exRes.value.data.map((row: Record<string, unknown>) => ({
            exchange: String(row.exchange ?? ""),
            label: String(row.label ?? row.exchange ?? ""),
            type: String(row.type ?? "CEX"),
            connected_accounts: Number(row.connected_accounts ?? row.bound_accounts ?? 0),
            ws_channels: Number(row.ws_channels ?? 0),
          }))
        );
      }
    });
    return () => {
      cancelled = true;
    };
  }, [isAuthenticated]);

  const m = adminStream.data;
  const onlineUsers = m?.online_users ?? dashboardMetrics?.active_users ?? 0;
  const totalUsers = dashboardMetrics?.total_users ?? users.length;
  const mrr = m?.mrr_usd ?? (dashboardMetrics ? Number(dashboardMetrics.mrr_usdt) : 0);
  const arr = m?.arr_usd ?? (dashboardMetrics ? Number(dashboardMetrics.arr_usdt) : mrr * 12);
  const liveBots = m?.live_bots ?? dashboardMetrics?.live_running_bots ?? 0;
  const demoBots = m?.demo_bots ?? dashboardMetrics?.demo_running_bots ?? 0;
  const abnormalBots = dashboardMetrics?.abnormal_bots ?? 0;
  const wsCount = m?.private_ws_count ?? dashboardMetrics?.active_private_streams ?? 0;
  const p95Latency = m?.p95_latency_ms ?? latencyMs ?? 0;
  const radarPairs = m?.radar_pairs ?? dashboardMetrics?.radar_markets_covered ?? 0;
  const aiCalls = m?.ai_calls_today ?? dashboardMetrics?.ai_calls_count ?? 0;
  const aiCost = m?.ai_cost_usd ?? (dashboardMetrics ? Number(dashboardMetrics.ai_cost_usd) : 0);
  const activeBotsTotal = Math.max(1, liveBots + demoBots);
  const liveSharePct = liveBots + demoBots > 0 ? Math.round((liveBots / activeBotsTotal) * 100) : 0;
  const demoSharePct = liveBots + demoBots > 0 ? 100 - liveSharePct : 0;
  const managedPnlSum = bots.reduce((acc, b) => acc + b.pnlUsdt, 0);
  const paidSubsCount = dashboardMetrics?.paid_subscriptions ?? users.filter((u) => u.planTier !== "free").length;

  useEffect(() => {
    const el = trendChartRef.current;
    if (!el) {
      return undefined;
    }
    const chart = echarts.init(el);
    chart.setOption({
      backgroundColor: "transparent",
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: "category",
        data: ["注册用户", "活跃用户", "付费订阅", "实盘机器人", "模拟机器人", "异常机器人"],
        axisLabel: { color: "#94A3B8", fontSize: 10 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: "#94A3B8", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
      },
      series: [
        {
          name: "实时统计",
          type: "bar",
          data: [
            { value: totalUsers, itemStyle: { color: "#00E5FF" } },
            { value: onlineUsers, itemStyle: { color: "#7C3AED" } },
            { value: paidSubsCount, itemStyle: { color: "#16C784" } },
            { value: liveBots, itemStyle: { color: "#F59E0B" } },
            { value: demoBots, itemStyle: { color: "#38BDF8" } },
            { value: abnormalBots, itemStyle: { color: "#EA3943" } },
          ],
        },
      ],
    });
    return () => {
      chart.dispose();
    };
  }, [abnormalBots, demoBots, liveBots, onlineUsers, paidSubsCount, totalUsers]);

  const tierSlices = useMemo(() => {
    const counts = new Map<string, number>();
    for (const u of users) {
      const tier = u.planTier.toUpperCase();
      counts.set(tier, (counts.get(tier) ?? 0) + 1);
    }
    const entries = Array.from(counts.entries()).map(([tier, val]) => ({
      name: `${tier} (${String(val)} 人)`,
      value: val,
    }));
    if (entries.length > 0) return entries;
    const botCounts = new Map<string, number>();
    for (const b of bots) {
      const ex = b.exchange.toUpperCase();
      botCounts.set(ex, (botCounts.get(ex) ?? 0) + 1);
    }
    return Array.from(botCounts.entries()).map(([ex, val]) => ({
      name: `${ex} 机器人 (${String(val)})`,
      value: val,
    }));
  }, [bots, users]);

  const riskFeed =
    riskStream.data?.events ??
    (dashboardMetrics
      ? dashboardMetrics.recent_risk_events.map((ev) => ({
          id: ev.id,
          level: ev.severity.toUpperCase(),
          detail: `${ev.rule_name} (${ev.symbol ?? "ALL"}) -> ${ev.decision}: ${ev.reason.replace(/(\.\d*?[1-9])0+|\.0+(?=[^\d]|$)/g, "$1")}`,
          time: ev.created_at,
        }))
      : []);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Activity className="h-6 w-6 text-[#00E5FF]" />
            <span>运营与实时监控总览仪表盘</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            通过 admin:* 实时频道刷新全平台在线用户、MRR/ARR、私有流延迟、AI 成本与风控事件
          </p>
        </div>
        <Badge variant="cyan">雷达覆盖 {radarPairs.toLocaleString()} 交易对</Badge>
      </div>

      {/* 顶部核心指标 */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          title="实时在线用户数"
          value={String(onlineUsers)}
          numericValue={onlineUsers}
          decimals={0}
          subtitle="活跃连接会话"
          tone="profit"
        />
        <StatCard
          title="MRR / ARR (USD)"
          value={`$${mrr.toLocaleString()}`}
          numericValue={mrr}
          valuePrefix="$"
          decimals={0}
          subtitle={`ARR $${arr.toLocaleString()}`}
          tone="profit"
        />
        <StatCard
          title="运行中机器人（实盘 / 模拟盘）"
          value={`${String(liveBots)} / ${String(demoBots)}`}
          subtitle={`合计 ${String(liveBots + demoBots)} 台活跃机器人`}
        />
        <StatCard
          title="私有流连接 & P95 延迟"
          value={`${String(wsCount)} 条 · ${String(p95Latency)}ms`}
          subtitle="目标 P95 < 500ms"
          tone="profit"
        />
      </div>

      {/* 第二排：AI 成本、雷达覆盖、全平台成交量 */}
      <div className="grid gap-4 sm:grid-cols-3">
        <div className="lynx-glass rounded-2xl p-4 text-xs">
          <div className="flex items-center justify-between text-[var(--lynx-text-muted)]">
            <span>今日 AI 调用量 &amp; 成本</span>
            <Compass className="h-4 w-4 text-[#7C3AED]" />
          </div>
          <div className="lynx-mono-num mt-2 text-xl font-bold text-[#00E5FF]">
            {aiCalls.toLocaleString()} 次 · ${aiCost.toFixed(2)}
          </div>
          <div className="mt-1 text-[11px] text-[#16C784]">
            付费订阅用户 {paidSubsCount} 人 · 主备大模型自动容灾
          </div>
        </div>

        <div className="lynx-glass rounded-2xl p-4 text-xs">
          <div className="flex items-center justify-between text-[var(--lynx-text-muted)]">
            <span>全平台机器人当日累计净盈亏</span>
            <Bot className="h-4 w-4 text-[#00E5FF]" />
          </div>
          <div className="lynx-mono-num mt-2 text-xl font-bold">
            <FlashCell value={managedPnlSum}>${managedPnlSum.toFixed(2)} U</FlashCell>
          </div>
          <div className="mt-1 text-[11px] text-[var(--lynx-text-muted)]">
            实盘 {liveSharePct}% · 模拟/影子盘 {demoSharePct}%（总计 {dashboardMetrics?.total_bots ?? bots.length} 台）
          </div>
        </div>

        <div className="lynx-glass rounded-2xl p-4 text-xs">
          <div className="flex items-center justify-between text-[var(--lynx-text-muted)]">
            <span>雷达全市场覆盖</span>
            <Radar className="h-4 w-4 text-[#16C784]" />
          </div>
          <div className="lynx-mono-num mt-2 text-xl font-bold text-[#16C784]">
            {radarPairs} 交易对
          </div>
          <div className="mt-1 text-[11px] text-[var(--lynx-text-muted)]">
            实时通道 {wsBadgeState === "connected" ? `已连接 · ${String(p95Latency)}ms` : "就绪同步"}
          </div>
        </div>
      </div>

      {/* 平台概览统计 + 用户套餐构成 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-8">
          <h2 className="mb-2 text-sm font-bold">平台真实用户与机器人规模分布</h2>
          <div ref={trendChartRef} className="h-[250px] w-full" />
        </div>
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-4">
          <h2 className="mb-2 text-sm font-bold">用户套餐 / 机器人分布构成</h2>
          {tierSlices.length > 0 ? (
            <PieAllocation slices={tierSlices} height={230} />
          ) : (
            <div className="flex h-[230px] items-center justify-center text-xs text-[var(--lynx-text-muted)]">
              暂无已登录实时分布统计
            </div>
          )}
        </div>
      </div>

      {/* 交易所 API 健康度 + 实时成交流 + 风险事件实时流 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs lg:col-span-4">
          <h2 className="text-sm font-bold">各交易所连接账户与频道健康度</h2>
          {exHealth.length === 0 ? (
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-4 text-center text-[var(--lynx-text-muted)]">
              {isAuthenticated ? "正在同步交易所接入健康度..." : "登录后查看实时交易所健康度"}
            </div>
          ) : (
            exHealth.map((ex) => (
              <div
                key={ex.exchange}
                className="flex items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              >
                <span className="font-bold">
                  {ex.label} ({ex.type})
                </span>
                <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                  账户 {ex.connected_accounts} · WS {ex.ws_channels}
                </span>
                <Badge variant={ex.connected_accounts > 0 ? "profit" : "default"}>
                  {ex.connected_accounts > 0 ? "Active" : "Standby"}
                </Badge>
              </div>
            ))
          )}
        </div>

        <div className="lg:col-span-4">
          <TradesTape trades={liveTrades} />
        </div>

        <div className="lynx-glass space-y-2.5 rounded-2xl p-5 text-xs lg:col-span-4">
          <h2 className="flex items-center gap-1.5 text-sm font-bold text-[#EA3943]">
            <ShieldAlert className="h-4 w-4" />
            <span>风险事件实时流</span>
          </h2>
          {riskFeed.length === 0 ? (
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-4 text-center text-[var(--lynx-text-muted)]">
              当前暂无新增风控事件
            </div>
          ) : (
            riskFeed.map((evt) => (
              <div
                key={evt.id}
                className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3"
              >
                <div className="flex items-center justify-between">
                  <Badge variant={evt.level === "HIGH" ? "loss" : evt.level === "WARN" ? "warning" : "cyan"}>
                    {evt.level}
                  </Badge>
                  <span className="lynx-mono-num text-[10px] text-[var(--lynx-text-muted)]">
                    {evt.time}
                  </span>
                </div>
                <p className="mt-1.5 text-slate-300">{evt.detail}</p>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
