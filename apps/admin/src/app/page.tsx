"use client";

import {
  Badge,
  FlashCell,
  PieAllocation,
  StatCard,
  TradesTape,
} from "@alphalynx/ui";
import * as echarts from "echarts";
import { Activity, Bot, Compass, Radar, ShieldAlert } from "lucide-react";
import { useEffect, useRef, type ReactElement } from "react";
import { useAdminContext, useAdminRealtimeChannel } from "../lib/adminContext";

/**
 * 1. 管理端实时仪表盘（订阅 admin 频道刷新全部运营、风控、流连接与成本指标）。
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

  const trendChartRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = trendChartRef.current;
    if (!el) {
      return undefined;
    }
    const chart = echarts.init(el);
    chart.setOption({
      backgroundColor: "transparent",
      tooltip: { trigger: "axis" },
      legend: {
        top: 0,
        right: 8,
        data: ["新增注册", "日活用户 DAU", "付费用户"],
        textStyle: { color: "#94A3B8", fontSize: 11 },
      },
      grid: { left: 48, right: 20, top: 40, bottom: 28 },
      xAxis: {
        type: "category",
        data: ["D-6", "D-5", "D-4", "D-3", "D-2", "D-1", "今日"],
        axisLabel: { color: "#94A3B8", fontSize: 10 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: "#94A3B8", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
      },
      series: [
        { name: "新增注册", type: "bar", data: [142, 168, 195, 180, 210, 248, 265], itemStyle: { color: "#00E5FF" } },
        { name: "日活用户 DAU", type: "line", smooth: true, data: [1120, 1185, 1260, 1290, 1340, 1410, 1495], itemStyle: { color: "#7C3AED" } },
        { name: "付费用户", type: "line", smooth: true, data: [310, 322, 338, 345, 360, 381, 396], itemStyle: { color: "#16C784" } },
      ],
    });
    return () => {
      chart.dispose();
    };
  }, []);

  const { dashboardMetrics, isAuthenticated, bots, users, latencyMs, wsBadgeState } = useAdminContext();
  const m = adminStream.data;
  const onlineUsers = m?.online_users ?? dashboardMetrics?.active_users ?? (isAuthenticated ? 0 : 482);
  const mrr = m?.mrr_usd ?? (dashboardMetrics ? Number(dashboardMetrics.mrr_usdt) : isAuthenticated ? 0 : 28450);
  const arr = m?.arr_usd ?? (dashboardMetrics ? Number(dashboardMetrics.arr_usdt) : mrr * 12);
  const liveBots = m?.live_bots ?? dashboardMetrics?.live_running_bots ?? (isAuthenticated ? 0 : 186);
  const demoBots = m?.demo_bots ?? dashboardMetrics?.demo_running_bots ?? (isAuthenticated ? 0 : 642);
  const wsCount = m?.private_ws_count ?? dashboardMetrics?.active_private_streams ?? (isAuthenticated ? 0 : 814);
  const p95Latency = m?.p95_latency_ms ?? (latencyMs ?? (isAuthenticated ? 0 : 118));
  const radarPairs = m?.radar_pairs ?? dashboardMetrics?.radar_markets_covered ?? (isAuthenticated ? 0 : 5420);
  const aiCalls = m?.ai_calls_today ?? dashboardMetrics?.ai_calls_count ?? (isAuthenticated ? 0 : 18420);
  const aiCost = m?.ai_cost_usd ?? (dashboardMetrics ? Number(dashboardMetrics.ai_cost_usd) : isAuthenticated ? 0 : 14.82);
  const activeBotsTotal = Math.max(1, liveBots + demoBots);
  const liveSharePct = liveBots + demoBots > 0 ? Math.round((liveBots / activeBotsTotal) * 100) : 0;
  const demoSharePct = liveBots + demoBots > 0 ? 100 - liveSharePct : 0;
  const managedPnlSum = bots.reduce((acc, b) => acc + b.pnlUsdt, 0);
  const paidSubsCount = dashboardMetrics?.paid_subscriptions ?? users.filter((u) => u.planTier !== "free").length;

  const riskFeed =
    riskStream.data?.events ??
    (dashboardMetrics
      ? dashboardMetrics.recent_risk_events.map((ev) => ({
          id: ev.id,
          level: ev.severity.toUpperCase(),
          detail: `${ev.rule_name} (${ev.symbol ?? "ALL"}) -> ${ev.decision}: ${ev.reason}`,
          time: ev.created_at,
        }))
      : isAuthenticated
        ? []
        : [
            { id: "r1", level: "HIGH", detail: "bot-009 (Binance) 触发 3% 日亏损熔断并禁止开新仓", time: "02:02:11Z" },
            { id: "r2", level: "WARN", detail: "用户 demo@alphalynx.io 尝试绑定含提现权限 API Key 已拦截", time: "01:48:04Z" },
            { id: "r3", level: "INFO", detail: "防自成交规则拦截同一账户双向交叉挂单 (BTC/USDT)", time: "01:25:19Z" },
          ]);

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

      {/* 趋势图 + 收入构成 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-8">
          <h2 className="mb-2 text-sm font-bold">注册 / 活跃 / 付费用户增长趋势</h2>
          <div ref={trendChartRef} className="h-[250px] w-full" />
        </div>
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-4">
          <h2 className="mb-2 text-sm font-bold">平台订阅收入构成</h2>
          <PieAllocation
            slices={[
              { name: "Pro 专业版", value: 14200 },
              { name: "Elite 旗舰版", value: 9850 },
              { name: "Team 机构版", value: 4400 },
            ]}
            height={230}
          />
        </div>
      </div>

      {/* 交易所 API 健康度 + 实时订单流 + 风险事件实时流 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs lg:col-span-4">
          <h2 className="text-sm font-bold">各交易所 API 健康度与错误率</h2>
          {[
            { name: "OKX", status: "Healthy", errRate: "0.04%", lat: "64ms" },
            { name: "Binance", status: "Healthy", errRate: "0.08%", lat: "78ms" },
            { name: "Bybit", status: "Degraded", errRate: "0.92%", lat: "195ms" },
            { name: "Deribit", status: "Healthy", errRate: "0.02%", lat: "88ms" },
          ].map((ex) => (
            <div
              key={ex.name}
              className="flex items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            >
              <span className="font-bold">{ex.name}</span>
              <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                err {ex.errRate} · {ex.lat}
              </span>
              <Badge variant={ex.status === "Healthy" ? "profit" : "warning"}>{ex.status}</Badge>
            </div>
          ))}
        </div>

        <div className="lg:col-span-4">
          <TradesTape
            trades={[
              { id: "o1", price: 95420.5, size: 0.12, side: "buy", timeLabel: "02:18:04" },
              { id: "o2", price: 3425.1, size: 2.5, side: "sell", timeLabel: "02:18:02" },
              { id: "o3", price: 218.4, size: 18.0, side: "buy", timeLabel: "02:17:58" },
            ]}
          />
        </div>

        <div className="lynx-glass space-y-2.5 rounded-2xl p-5 text-xs lg:col-span-4">
          <h2 className="flex items-center gap-1.5 text-sm font-bold text-[#EA3943]">
            <ShieldAlert className="h-4 w-4" />
            <span>风险事件实时流</span>
          </h2>
          {riskFeed.map((evt) => (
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
          ))}
        </div>
      </div>
    </div>
  );
}
