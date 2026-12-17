"use client";

import type { BillingSummaryDto } from "@alphalynx/sdk";
import { Badge, Button, EmptyState, asStr, errMsg, formatFriendlyTime, useLynxToast } from "@alphalynx/ui";
import { CheckCircle2, CreditCard, Crown, Lock, Sparkles } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactElement } from "react";
import { PRICING_TIERS } from "../../../lib/marketing/content";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

const ENTITLEMENT_LABELS: Array<{
  key: string & keyof BillingSummaryDto["entitlements"];
  label: string;
}> = [
  { key: "allow_live_trading", label: "实盘自动化" },
  { key: "allow_options", label: "期权策略" },
  { key: "allow_arbitrage", label: "套利引擎" },
  { key: "allow_stress_test", label: "黑天鹅压测" },
  { key: "allow_smart_routing", label: "智能路由 SOR" },
  { key: "allow_quant_researcher", label: "策略研发助手" },
  { key: "allow_multi_model_cv", label: "多视角交叉验证" },
  { key: "allow_subaccount_transfer", label: "多子账户划转" },
];

/**
 * 11. 订阅套餐、算力积分与账单中心（全真实后端数据驱动）。
 */
export default function BillingPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [summary, setSummary] = useState<BillingSummaryDto | null>(null);
  const [currentTier, setCurrentTier] = useState<"free" | "pro" | "elite" | "team">("free");
  const [orders, setOrders] = useState<
    Array<{ order_no: string; plan_code: string; amount_usdt: string; status: string; created_at: string }>
  >([]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.getBillingSummary(),
      apiClient.listPaymentOrders(),
    ]).then(([sumRes, ordRes]) => {
      if (sumRes.status === "fulfilled" && sumRes.value.data) {
        setSummary(sumRes.value.data);
        const code = asStr(sumRes.value.data.subscription.plan_code, "free").toLowerCase();
        if (code === "pro" || code === "elite" || code === "team" || code === "free") {
          setCurrentTier(code);
        }
      }
      if (ordRes.status === "fulfilled" && Array.isArray(ordRes.value.data)) {
        setOrders(
          ordRes.value.data.map((o) => ({
            order_no: asStr(o.order_no ?? o.id),
            plan_code: asStr(o.plan_code),
            amount_usdt: asStr(o.amount_usdt, "0"),
            status: asStr(o.status, "pending"),
            created_at: asStr(o.created_at),
          }))
        );
      }
    });
  }, [accessToken, apiClient]);

  const credits = summary?.credits;
  const quotas = summary?.quotas;
  const sub = summary?.subscription;
  const rewards = summary?.referral_rewards;
  const creditPct =
    credits && credits.daily_total > 0
      ? Math.min(100, Math.max(0, (credits.remaining_today / credits.daily_total) * 100))
      : 100;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <CreditCard className="h-6 w-6 text-[#00E5FF]" />
            <span>订阅套餐、系统积分与账单中心</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            真实统计您的当前授权套餐、每日系统积分余额、并发机器人配额、权益解锁状态与付款记录
          </p>
        </div>
        {rewards ? (
          <Link
            href="/referrals"
            className="lynx-glass inline-flex items-center gap-2 rounded-xl px-3.5 py-2 text-xs hover:border-[#00E5FF]/50"
          >
            <span className="text-[var(--lynx-text-muted)]">可提返佣收益</span>
            <span className="lynx-mono-num font-bold text-[#16C784]">
              ${Number(rewards.available_usdt).toFixed(2)} USDT
            </span>
          </Link>
        ) : null}
      </div>

      {/* 套餐与今日系统积分主卡片 */}
      <div className="lynx-glass rounded-2xl p-5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-gradient-to-br from-[#00E5FF]/25 to-[#7C3AED]/30 text-[#00E5FF]">
              <Crown className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-base font-bold">{sub?.plan_name ?? currentTier.toUpperCase()}</span>
                <Badge variant="cyan" className="uppercase">
                  {sub?.plan_code ?? currentTier}
                </Badge>
                <Badge variant="profit">{sub?.status === "active" ? "生效中" : sub?.status ?? "生效中"}</Badge>
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--lynx-text-muted)]">
                {sub?.expires_at
                  ? `到期时间：${sub.expires_at.slice(0, 10)}${sub.days_remaining !== null ? `（剩余 ${sub.days_remaining} 天）` : ""}`
                  : sub?.billing_cycle === "annual"
                    ? "年度授权生效中 · 每日 UTC 00:00 自动重置积分配额"
                    : "当前授权生效中 · 每日 UTC 00:00 自动重置积分配额"}
              </div>
            </div>
          </div>

          <div className="text-right">
            <div className="inline-flex items-center gap-1 text-[11px] text-[var(--lynx-text-muted)]">
              <Sparkles className="h-3.5 w-3.5 text-[#00E5FF]" />
              今日可用系统积分
            </div>
            <div className="lynx-mono-num mt-0.5 text-2xl font-black text-[#00E5FF]">
              {credits ? credits.remaining_today.toLocaleString("en-US") : "--"}
              <span className="ml-1.5 text-xs font-normal text-[var(--lynx-text-muted)]">
                / {credits ? credits.daily_total.toLocaleString("en-US") : "--"} 点
              </span>
            </div>
          </div>
        </div>

        <div className="mt-4 h-2.5 w-full overflow-hidden rounded-full bg-slate-500/20">
          <div
            className="h-full rounded-full bg-gradient-to-r from-[#00E5FF] via-[#7C3AED] to-[#16C784] transition-all"
            style={{ width: `${String(creditPct)}%` }}
          />
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--lynx-text-muted)]">
          <span>
            今日已消耗 <strong className="lynx-mono-num text-[var(--lynx-text)]">{credits?.used_today ?? 0}</strong> 点
            （智能分析 {credits?.unit_weights.ai_call ?? 10} 点/次 · 回放练兵 {credits?.unit_weights.replay ?? 5} 点/次 · 活跃机器人 {credits?.unit_weights.active_bot ?? 2} 点/台）
          </span>
          {quotas ? (
            <span>
              近 30 日累计调用 {quotas.ai_calls_30d} 次 · 今日命中缓存免扣 {quotas.ai_cache_hits_today} 次
            </span>
          ) : null}
        </div>

        {/* 4 项真实用量卡片 */}
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
            <div className="text-[11px] text-[var(--lynx-text-muted)]">非停止机器人配额</div>
            <div className="lynx-mono-num mt-1 text-lg font-bold">
              {quotas ? `${quotas.bots_active} / ${quotas.max_active_bots}` : "--"} 台
            </div>
            <div className="mt-0.5 text-[10px] text-[#16C784]">
              当前运行中 {quotas?.bots_running ?? 0} 台
            </div>
          </div>
          <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
            <div className="text-[11px] text-[var(--lynx-text-muted)]">今日 AI 分析剩余</div>
            <div className="lynx-mono-num mt-1 text-lg font-bold text-[#00E5FF]">
              {quotas ? `${quotas.ai_remaining_today} / ${quotas.daily_ai_quota}` : "--"} 次
            </div>
            <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
              今日已用 {quotas?.ai_used_today ?? 0} 次
            </div>
          </div>
          <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
            <div className="text-[11px] text-[var(--lynx-text-muted)]">今日行情回放额度</div>
            <div className="lynx-mono-num mt-1 text-lg font-bold">
              {quotas
                ? `${Math.max(0, quotas.daily_replay_limit - quotas.replays_used_today)} / ${quotas.daily_replay_limit}`
                : "--"}{" "}
              次
            </div>
            <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
              1–100 倍速复盘练兵
            </div>
          </div>
          <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
            <div className="text-[11px] text-[var(--lynx-text-muted)]">并发回测 & 最长范围</div>
            <div className="lynx-mono-num mt-1 text-lg font-bold">
              {quotas ? `${quotas.backtests_running} / ${quotas.backtest_concurrency}` : "--"} 路
            </div>
            <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
              最长 {quotas?.max_backtest_days ?? 30} 天历史 · 30 日 {quotas?.backtests_30d ?? 0} 次
            </div>
          </div>
        </div>

        {/* 核心能力解锁矩阵 */}
        {summary?.entitlements ? (
          <div className="mt-4 flex flex-wrap gap-2">
            {ENTITLEMENT_LABELS.map((item) => {
              const unlocked = Boolean(summary.entitlements[item.key]);
              return (
                <span
                  key={item.key}
                  className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium ${
                    unlocked
                      ? "border-[#16C784]/35 bg-[#16C784]/10 text-[#16C784]"
                      : "border-[var(--lynx-glass-border)] bg-black/15 text-[var(--lynx-text-muted)]"
                  }`}
                >
                  {unlocked ? <CheckCircle2 className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
                  {item.label}
                </span>
              );
            })}
          </div>
        ) : null}
      </div>

      {/* 方案切换 */}
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {PRICING_TIERS.map((tier) => {
          const active = currentTier === tier.id;
          return (
            <div
              key={tier.id}
              className={`lynx-glass flex flex-col justify-between rounded-2xl p-5 text-xs ${
                active ? "border-[#00E5FF]" : ""
              }`}
            >
              <div>
                <div className="flex items-center justify-between">
                  <span className="text-sm font-bold">{tier.name}</span>
                  {active ? <Badge variant="cyan">当前方案</Badge> : null}
                </div>
                <div className="lynx-mono-num mt-3 text-2xl font-black">
                  ${tier.annualMonthlyUsd}
                  <span className="text-xs font-normal text-[var(--lynx-text-muted)]"> /月</span>
                </div>
                <ul className="mt-4 space-y-1.5 text-[11px] text-slate-300">
                  {tier.features.map((f) => (
                    <li key={f}>• {f}</li>
                  ))}
                </ul>
              </div>
              <Button
                variant={active ? "outline" : "primary"}
                size="sm"
                className="mt-5 w-full"
                disabled={active}
                onClick={() => {
                  if (accessToken) {
                    void apiClient
                      .createPaymentOrder({
                        plan_code: tier.id,
                        billing_cycle: "monthly",
                        network: "TRC20",
                        provider: "nowpayments",
                      })
                      .then((res) => {
                        toast({
                          title: `已创建 USDT 支付订单 (${tier.name})`,
                          description: `订单号 ${asStr(res.data.order_no)} · 地址 ${asStr(res.data.pay_address ?? res.data.checkout_url, "请前往收银台")}`,
                          variant: "success",
                        });
                      })
                      .catch((err: unknown) => {
                        toast({
                          title: "创建支付订单失败",
                          description: errMsg(err, "请重试"),
                          variant: "error",
                        });
                      });
                  } else {
                    setCurrentTier(tier.id);
                    toast({ title: `已切换订阅方案至 ${tier.name}`, variant: "success" });
                  }
                }}
              >
                {active ? "当前使用中" : "变更至此方案"}
              </Button>
            </div>
          );
        })}
      </div>

      {/* 近期算力积分消耗流水 & 历史支付订单 */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="lynx-glass rounded-2xl p-5 text-xs">
          <h2 className="mb-3 font-bold">近期算力积分消耗明细</h2>
          {(summary?.recent_credit_events ?? []).length === 0 ? (
            <EmptyState
              title="今日暂无算力积分扣费记录"
              description="当您使用 AI 专家联合研判、小灵助手深度分析和盘后复盘时，系统会实时记录每笔积分变动。"
            />
          ) : (
            <div className="space-y-2">
              {(summary?.recent_credit_events ?? []).map((ev) => (
                <div
                  key={ev.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 px-4 py-2.5"
                >
                  <div>
                    <div className="font-semibold text-[var(--lynx-text)]">{ev.purpose}</div>
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">
                      {ev.called_at ? formatFriendlyTime(new Date(ev.called_at).getTime()).relative : "--"} · 响应 {ev.latency_ms}ms
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    {ev.cache_hit ? (
                      <Badge variant="cyan">缓存命中 · 免扣</Badge>
                    ) : (
                      <span className="lynx-mono-num font-bold text-[#00E5FF]">
                        -{ev.credits_spent} 积分
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="lynx-glass rounded-2xl p-5 text-xs">
          <h2 className="mb-3 font-bold">历史支付账单明细</h2>
          {orders.length === 0 ? (
            <EmptyState
              title="暂无订阅支付订单"
              description="当您在左侧选择并升级年度或月度付费套餐后，所有 USDT 链上支付凭证与状态将在此处永久留存。"
            />
          ) : (
            <div className="space-y-2">
              {orders.map((ord) => (
                <div
                  key={ord.order_no}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 px-4 py-3"
                >
                  <span className="lynx-mono-num">
                    {ord.order_no} · {ord.plan_code}
                  </span>
                  <span className="text-[var(--lynx-text-muted)]">{ord.created_at.slice(0, 19).replace("T", " ")}</span>
                  <span className="lynx-mono-num font-bold text-[#16C784]">
                    ${ord.amount_usdt} {ord.status}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
