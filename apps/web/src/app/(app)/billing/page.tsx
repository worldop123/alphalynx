"use client";

import { Badge, Button, asStr, errMsg, useLynxToast } from "@alphalynx/ui";
import { CreditCard } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { PRICING_TIERS } from "../../../lib/marketing/content";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

/**
 * 11. 订阅与账单页面。
 */
export default function BillingPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [currentTier, setCurrentTier] = useState<"free" | "pro" | "elite" | "team">("free");
  const [activeBotsCount, setActiveBotsCount] = useState(0);
  const [maxBotsQuota, setMaxBotsQuota] = useState(3);
  const [dailyAiQuota, setDailyAiQuota] = useState(10);
  const [orders, setOrders] = useState<Array<{ order_no: string; plan_code: string; amount_usdt: string; status: string; created_at: string }>>([]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.getSubscription(),
      apiClient.listPaymentOrders(),
      apiClient.listBots(),
    ]).then(([subRes, ordRes, botsRes]) => {
      if (subRes.status === "fulfilled" && subRes.value.data.plan_code !== undefined) {
        const tier = asStr(subRes.value.data.plan_code, "free") as typeof currentTier;
        setCurrentTier(tier);
        const rawMaxBots = Number(subRes.value.data.max_active_bots ?? 0);
        const rawAiQuota = Number(subRes.value.data.daily_ai_quota ?? 0);
        setMaxBotsQuota(
          rawMaxBots > 0 ? rawMaxBots : tier === "team" ? 100 : tier === "elite" ? 50 : tier === "pro" ? 15 : 3
        );
        setDailyAiQuota(
          rawAiQuota > 0 ? rawAiQuota : tier === "team" ? 5000 : tier === "elite" ? 600 : tier === "pro" ? 120 : 10
        );
      }
      if (botsRes.status === "fulfilled" && Array.isArray(botsRes.value.data)) {
        setActiveBotsCount(botsRes.value.data.filter((b) => b.status === "running").length);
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

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <CreditCard className="h-6 w-6 text-[#00E5FF]" />
          <span>订阅套餐与账单额度</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          控制并发机器人数、Lynx Radar 实时权限、DeepSeek 每日配额与回测时长
        </p>
      </div>

      {/* 当前用量概览 */}
      <div className="lynx-glass grid gap-4 rounded-2xl p-5 text-xs sm:grid-cols-3">
        <div>
          <div className="text-[var(--lynx-text-muted)]">当前订阅方案</div>
          <div className="mt-1 flex items-center gap-2 text-lg font-bold text-[#00E5FF]">
            <span className="uppercase">{currentTier}</span>
            <Badge variant="profit">生效中</Badge>
          </div>
        </div>
        <div>
          <div className="text-[var(--lynx-text-muted)]">活跃机器人配额</div>
          <div className="lynx-mono-num mt-1 text-lg font-bold">
            {activeBotsCount} / {maxBotsQuota} 台
          </div>
        </div>
        <div>
          <div className="text-[var(--lynx-text-muted)]">每日 AI 调用上限</div>
          <div className="lynx-mono-num mt-1 text-lg font-bold">{dailyAiQuota} 次/日</div>
        </div>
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

      {/* 账单记录 */}
      <div className="lynx-glass rounded-2xl p-5 text-xs">
        <h2 className="mb-3 font-bold">历史账单明细</h2>
        {(orders.length > 0
          ? orders
          : [
              {
                order_no: "INV-20261201",
                plan_code: "Pro 月度订阅",
                created_at: "2026-12-01 UTC",
                amount_usdt: "49.00",
                status: "已支付",
              },
            ]
        ).map((ord) => (
          <div
            key={ord.order_no}
            className="mb-2 flex flex-wrap items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 px-4 py-3"
          >
            <span className="lynx-mono-num">
              {ord.order_no} · {ord.plan_code}
            </span>
            <span>{ord.created_at}</span>
            <span className="lynx-mono-num font-bold text-[#16C784]">
              ${ord.amount_usdt} {ord.status}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
