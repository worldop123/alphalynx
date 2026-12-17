"use client";

import type { BillingSummaryDto } from "@alphalynx/sdk";
import { Badge } from "@alphalynx/ui";
import {
  Activity,
  ArrowUpRight,
  CheckCircle2,
  Crown,
  Database,
  Lock,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import Link from "next/link";
import type { ReactElement } from "react";

export interface DatahubCollectorHealthItem {
  collector_name: string;
  category: string;
  status: string;
  records_ingested: number;
  circuit_open: boolean;
}

interface SystemHubPanelProps {
  billingSummary: BillingSummaryDto | null;
  collectors: DatahubCollectorHealthItem[];
  exchangeAccounts: Array<Record<string, unknown>>;
  todayReturnPct: number;
  openOrdersCount: number;
}

const COLLECTOR_LABELS_ZH: Record<string, string> = {
  asset_master_coingecko: "CoinGecko 资产基础库",
  coinglass_derivatives: "CoinGlass 衍生品指标",
  defillama_stablecoins_tvl: "DeFiLlama 稳定币流向",
  macro_fred_and_tradfi: "FRED 宏观利率数据",
  onchain_exchange_flows: "链上交易所净流入",
  sentiment_news_matrix: "全球加密舆情矩阵",
  token_unlocks: "代币解锁日程",
};

const ENTITLEMENT_ITEMS: Array<{
  key: string & keyof BillingSummaryDto["entitlements"];
  label: string;
}> = [
  { key: "allow_live_trading", label: "实盘自动化" },
  { key: "allow_options", label: "期权策略" },
  { key: "allow_arbitrage", label: "套利引擎" },
  { key: "allow_stress_test", label: "黑天鹅压测" },
  { key: "allow_smart_routing", label: "智能路由" },
  { key: "allow_multi_model_cv", label: "多视角交叉验证" },
];

/**
 * 系统积分与引擎脉搏全景舱：展示真实数据库核定的套餐积分、配额消耗进度、Lynx Shield 日熔断水位与外部数据源采集健康度。
 */
export function SystemHubPanel({
  billingSummary,
  collectors,
  exchangeAccounts,
  todayReturnPct,
  openOrdersCount,
}: SystemHubPanelProps): ReactElement {
  const sub = billingSummary?.subscription;
  const credits = billingSummary?.credits;
  const quotas = billingSummary?.quotas;
  const entitlements = billingSummary?.entitlements;
  const rewards = billingSummary?.referral_rewards;

  const creditPct =
    credits && credits.daily_total > 0
      ? Math.min(100, Math.max(0, (credits.remaining_today / credits.daily_total) * 100))
      : 100;

  const connectedExchanges = exchangeAccounts.filter((acc) => {
    const h =
      acc.sync_health && typeof acc.sync_health === "object"
        ? (acc.sync_health as Record<string, unknown>)
        : {};
    return h.ws_status === "connected";
  }).length;

  const healthyCollectors = collectors.filter(
    (c) => !c.circuit_open && (c.status === "healthy" || c.status === "ok" || c.status === "idle")
  ).length;
  const totalIngested = collectors.reduce((s, c) => s + (Number(c.records_ingested) || 0), 0);

  const drawdownUsed = todayReturnPct < 0 ? Math.min(3, Math.abs(todayReturnPct)) : 0;
  const shieldUtilizationPct = Math.min(100, (drawdownUsed / 3) * 100);

  return (
    <section className="grid gap-5 lg:grid-cols-12">
      {/* 套餐权益与今日系统积分 */}
      <div className="lynx-glass flex flex-col justify-between rounded-2xl p-4 sm:p-5 lg:col-span-6">
        <div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-[#00E5FF]/25 to-[#7C3AED]/30 text-[#00E5FF]">
                <Crown className="h-4 w-4" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm font-bold">
                    {sub?.plan_name ?? "套餐与算力积分"}
                  </span>
                  <Badge variant="cyan" className="uppercase">
                    {sub?.plan_code ?? "FREE"}
                  </Badge>
                </div>
                <div className="text-[11px] text-[var(--lynx-text-muted)]">
                  {sub?.expires_at
                    ? `有效期至 ${sub.expires_at.slice(0, 10)}${sub.days_remaining !== null ? ` (余 ${sub.days_remaining} 天)` : ""}`
                    : sub?.billing_cycle === "annual"
                      ? "年度授权生效中 · 每日 UTC 00:00 自动重置积分"
                      : "当前方案生效中 · 每日 UTC 00:00 自动重置积分"}
                </div>
              </div>
            </div>

            <Link
              href="/billing"
              className="inline-flex items-center gap-1 rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/10 px-3 py-1.5 text-[11px] font-semibold text-[#00E5FF] hover:bg-[#00E5FF]/20"
            >
              积分与套餐详情
              <ArrowUpRight className="h-3.5 w-3.5" />
            </Link>
          </div>

          {/* 积分余额主进度条 */}
          <div className="mt-4 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3.5">
            <div className="flex items-baseline justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--lynx-text-muted)]">
                <Sparkles className="h-3.5 w-3.5 text-[#00E5FF]" />
                今日可用系统积分
              </span>
              <div className="lynx-mono-num text-right">
                <span className="text-xl font-black text-[#00E5FF]">
                  {credits ? credits.remaining_today.toLocaleString("en-US") : "--"}
                </span>
                <span className="ml-1 text-xs text-[var(--lynx-text-muted)]">
                  / {credits ? credits.daily_total.toLocaleString("en-US") : "--"} 点
                </span>
              </div>
            </div>
            <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-500/20">
              <div
                className="h-full rounded-full bg-gradient-to-r from-[#00E5FF] via-[#7C3AED] to-[#16C784] transition-all"
                style={{ width: `${String(creditPct)}%` }}
              />
            </div>
            <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[10px] text-[var(--lynx-text-muted)]">
              <span>
                今日已消耗 {credits?.used_today ?? 0} 点（智能分析 {credits?.unit_weights.ai_call ?? 10} 点/次 · 回放 {credits?.unit_weights.replay ?? 5} 点/次 · 活跃机器人 {credits?.unit_weights.active_bot ?? 2} 点/台）
              </span>
            </div>
          </div>

          {/* 三项核心真实额度计数 */}
          <div className="mt-3 grid grid-cols-3 gap-2.5 text-xs">
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2.5">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">活跃机器人额度</div>
              <div className="lynx-mono-num mt-1 text-sm font-bold">
                {quotas ? `${quotas.bots_active} / ${quotas.max_active_bots}` : "--"}
                <span className="ml-1 text-[10px] font-normal text-[var(--lynx-text-muted)]">台</span>
              </div>
            </div>
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2.5">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">今日 AI 分析额度</div>
              <div className="lynx-mono-num mt-1 text-sm font-bold text-[#00E5FF]">
                {quotas ? `${quotas.ai_remaining_today} / ${quotas.daily_ai_quota}` : "--"}
                <span className="ml-1 text-[10px] font-normal text-[var(--lynx-text-muted)]">次</span>
              </div>
            </div>
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2.5">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">行情回放余量</div>
              <div className="lynx-mono-num mt-1 text-sm font-bold text-[#16C784]">
                {quotas
                  ? `${Math.max(0, quotas.daily_replay_limit - quotas.replays_used_today)} / ${quotas.daily_replay_limit}`
                  : "--"}
                <span className="ml-1 text-[10px] font-normal text-[var(--lynx-text-muted)]">次</span>
              </div>
            </div>
          </div>

          {/* 能力解锁胶囊 */}
          {entitlements ? (
            <div className="mt-3 flex flex-wrap gap-1.5">
              {ENTITLEMENT_ITEMS.map((item) => {
                const unlocked = Boolean(entitlements[item.key]);
                return (
                  <span
                    key={item.key}
                    className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 text-[10px] font-medium ${
                      unlocked
                        ? "border-[#16C784]/35 bg-[#16C784]/10 text-[#16C784]"
                        : "border-[var(--lynx-glass-border)] bg-black/15 text-[var(--lynx-text-muted)]"
                    }`}
                  >
                    {unlocked ? (
                      <CheckCircle2 className="h-3 w-3" />
                    ) : (
                      <Lock className="h-3 w-3" />
                    )}
                    {item.label}
                  </span>
                );
              })}
            </div>
          ) : null}
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--lynx-glass-border)] pt-2.5 text-[11px] text-[var(--lynx-text-muted)]">
          <span>
            可提返佣收益：
            <strong className="lynx-mono-num text-[#16C784]">
              ${Number(rewards?.available_usdt ?? 0).toFixed(2)} USDT
            </strong>
          </span>
          <Link href="/referrals" className="text-[#00E5FF] hover:underline">
            邀请好友赚佣金 →
          </Link>
        </div>
      </div>

      {/* 系统运行脉搏、风控防线与数据源健康 */}
      <div className="lynx-glass flex flex-col justify-between rounded-2xl p-4 sm:p-5 lg:col-span-6">
        <div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-[#16C784]/25 to-[#00E5FF]/20 text-[#16C784]">
                <Activity className="h-4 w-4" />
              </div>
              <div>
                <h2 className="text-sm font-bold">系统风控守护与链路脉搏</h2>
                <p className="text-[11px] text-[var(--lynx-text-muted)]">
                  Lynx Shield 硬熔断水位 · 私有成交通道 · 外部舆情采集器实时状态
                </p>
              </div>
            </div>
            <Link
              href="/guard"
              className="inline-flex items-center gap-1 rounded-xl border border-[var(--lynx-glass-border)] px-3 py-1.5 text-[11px] font-medium hover:border-[#00E5FF]/60"
            >
              仓位守护
              <ArrowUpRight className="h-3.5 w-3.5" />
            </Link>
          </div>

          {/* 3 个系统运行指标块 */}
          <div className="mt-4 grid gap-3 sm:grid-cols-3">
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
              <div className="flex items-center justify-between text-[10px] text-[var(--lynx-text-muted)]">
                <span>日内回撤熔断线</span>
                <ShieldCheck className="h-3.5 w-3.5 text-[#16C784]" />
              </div>
              <div className="lynx-mono-num mt-1 text-base font-bold">
                {drawdownUsed.toFixed(2)}%{" "}
                <span className="text-[11px] font-normal text-[var(--lynx-text-muted)]">/ 3.00%</span>
              </div>
              <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-500/20">
                <div
                  className={`h-full rounded-full transition-all ${
                    shieldUtilizationPct >= 80
                      ? "bg-[#EA3943]"
                      : shieldUtilizationPct >= 45
                        ? "bg-amber-400"
                        : "bg-[#16C784]"
                  }`}
                  style={{ width: `${String(Math.max(4, shieldUtilizationPct))}%` }}
                />
              </div>
            </div>

            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">交易所实时通道</div>
              <div className="lynx-mono-num mt-1 text-base font-bold text-[#00E5FF]">
                {connectedExchanges} / {exchangeAccounts.length}
                <span className="ml-1 text-[11px] font-normal text-[var(--lynx-text-muted)]">已连通</span>
              </div>
              <div className="mt-1.5 text-[10px] text-[var(--lynx-text-muted)]">
                活跃挂单与条件单 {openOrdersCount} 笔
              </div>
            </div>

            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
              <div className="flex items-center justify-between text-[10px] text-[var(--lynx-text-muted)]">
                <span>外部舆情数据源</span>
                <Database className="h-3.5 w-3.5 text-[#7C3AED]" />
              </div>
              <div className="lynx-mono-num mt-1 text-base font-bold">
                {collectors.length > 0 ? `${healthyCollectors} / ${collectors.length}` : "--"}
                <span className="ml-1 text-[11px] font-normal text-[var(--lynx-text-muted)]">正常</span>
              </div>
              <div className="mt-1.5 text-[10px] text-[var(--lynx-text-muted)]">
                {totalIngested > 0
                  ? `累计采录 ${totalIngested.toLocaleString("en-US")} 条`
                  : "实时定时轮询就绪"}
              </div>
            </div>
          </div>

          {/* DataHub 采集器实时状态小标签 */}
          <div className="mt-3 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3">
            <div className="mb-2 flex items-center justify-between text-[11px]">
              <span className="font-semibold text-[var(--lynx-text)]">实时采集引擎状态</span>
              <Link href="/datahub" className="text-[#00E5FF] hover:underline">
                进入数据中心 2.0 →
              </Link>
            </div>
            {collectors.length === 0 ? (
              <div className="text-[11px] text-[var(--lynx-text-muted)]">
                正在读取新闻、恐慌贪婪指数与多空资金流采集器状态...
              </div>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {collectors.slice(0, 8).map((c) => {
                  const ok =
                    !c.circuit_open &&
                    (c.status === "healthy" || c.status === "ok" || c.status === "idle");
                  const skipped = c.status === "skipped_no_key";
                  return (
                    <span
                      key={c.collector_name}
                      className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[10px] ${
                        ok
                          ? "border-[#16C784]/35 bg-[#16C784]/10 text-[#16C784]"
                          : skipped
                            ? "border-[var(--lynx-glass-border)] bg-black/15 text-[var(--lynx-text-muted)]"
                            : "border-amber-500/35 bg-amber-500/10 text-amber-400"
                      }`}
                    >
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          ok ? "bg-[#16C784]" : skipped ? "bg-slate-400" : "bg-amber-400"
                        }`}
                      />
                      <span className="font-medium">
                        {COLLECTOR_LABELS_ZH[c.collector_name] ?? c.collector_name}
                      </span>
                      {skipped ? <span className="opacity-70">(未启用)</span> : null}
                      {c.records_ingested > 0 ? (
                        <span className="lynx-mono-num opacity-75">
                          ({c.records_ingested})
                        </span>
                      ) : null}
                    </span>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--lynx-glass-border)] pt-2.5 text-[11px] text-[var(--lynx-text-muted)]">
          <span>
            全系统回测并发：
            <strong className="lynx-mono-num text-[var(--lynx-text)]">
              {quotas ? `${quotas.backtests_running} / ${quotas.backtest_concurrency}` : "--"}
            </strong>{" "}
            · 支持最长{" "}
            <strong className="lynx-mono-num text-[var(--lynx-text)]">
              {quotas?.max_backtest_days ?? 30}
            </strong>{" "}
            天回测
          </span>
          <Link href="/lab" className="text-[#00E5FF] hover:underline">
            前往回测实验室 →
          </Link>
        </div>
      </div>
    </section>
  );
}
