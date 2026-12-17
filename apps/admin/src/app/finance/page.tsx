"use client";

import { Badge, Button, Dialog, Tabs, TabsContent, TabsList, TabsTrigger, asNum, asStr } from "@alphalynx/ui";
import { CreditCard, Plus, Trash2 } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";

interface PlanItem {
  code: string;
  name: string;
  monthly_price_usdt: string;
  annual_price_usdt: string;
  max_active_bots: number;
  daily_ai_quota: number;
  max_backtest_days: number;
  backtest_concurrency: number;
  allow_live_trading: boolean;
  allow_options?: boolean;
  allow_arbitrage?: boolean;
  is_active?: boolean;
}

/**
 * 8. 财务管理页：套餐价格配额编辑、订单/订阅、自定义优惠码增删、代理商多级返佣规则、佣金提现审核（通过/拒绝）与经纪商返佣对账。
 */
export default function AdminFinancePage(): ReactElement {
  const { executeAuditedAction, apiClient, isAuthenticated } = useAdminContext();

  const [plans, setPlans] = useState<PlanItem[]>([]);
  const [commissionRules, setCommissionRules] = useState({ l1: 20, l2: 8, l3: 3 });
  const [withdrawals, setWithdrawals] = useState<
    Array<{ id: string; agentEmail: string; amountUsdt: number; address: string; status: string }>
  >([]);
  const [orders, setOrders] = useState<
    Array<{ id: string; email: string; plan: string; amount: string; status: string }>
  >([]);
  const [brokerRebates, setBrokerRebates] = useState<
    Array<{ exchange: string; vol: string; rebate: string; status: string }>
  >([]);
  const [promos, setPromos] = useState<Array<{ code: string; discount_pct: number; max_uses: number }>>([]);
  const [promoCode, setPromoCode] = useState("LYNX2026");
  const [promoDiscount, setPromoDiscount] = useState("20");
  const [promoMaxUses, setPromoMaxUses] = useState("200");
  const [newPlanOpen, setNewPlanOpen] = useState(false);
  const [newPlan, setNewPlan] = useState<PlanItem>({
    code: "",
    name: "",
    monthly_price_usdt: "99",
    annual_price_usdt: "990",
    max_active_bots: 20,
    daily_ai_quota: 300,
    max_backtest_days: 365,
    backtest_concurrency: 3,
    allow_live_trading: true,
    allow_options: true,
    allow_arbitrage: true,
    is_active: true,
  });

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }
    void apiClient.adminGetFinanceOverview().then((res) => {
      const d = res.data as {
        plans?: PlanItem[];
        referral_rules?: Array<{ level: number; rate_pct: string }>;
        orders?: Array<{ order_no: string; plan_code: string; amount_usdt: string; status: string }>;
        withdrawals?: Array<{ id: string; user_id: string; amount_usdt: string; address: string; status: string }>;
        broker_rebates?: Array<{ exchange: string; volume_usdt: string; rebate_usdt: string }>;
        promos?: Array<{ code: string; discount_pct: number; max_uses: number }>;
      };
      if (Array.isArray(d.plans)) {
        setPlans(
          d.plans.map((p) => ({
            ...p,
            monthly_price_usdt: String(Number(p.monthly_price_usdt || 0)),
            annual_price_usdt: String(Number(p.annual_price_usdt || 0)),
          }))
        );
      }
      if (Array.isArray(d.referral_rules)) {
        const nextRules = { l1: 20, l2: 8, l3: 3 };
        for (const r of d.referral_rules) {
          if (r.level === 1) nextRules.l1 = Number(r.rate_pct);
          if (r.level === 2) nextRules.l2 = Number(r.rate_pct);
          if (r.level === 3) nextRules.l3 = Number(r.rate_pct);
        }
        setCommissionRules(nextRules);
      }
      if (d.orders) {
        setOrders(
          d.orders.map((o) => ({
            id: o.order_no,
            email: o.plan_code.toUpperCase(),
            plan: o.plan_code,
            amount: `$${o.amount_usdt}`,
            status: o.status,
          }))
        );
      }
      if (d.withdrawals) {
        setWithdrawals(
          d.withdrawals.map((w) => ({
            id: w.id,
            agentEmail: w.user_id,
            amountUsdt: Number(w.amount_usdt),
            address: w.address,
            status: w.status,
          }))
        );
      }
      if (d.broker_rebates) {
        setBrokerRebates(
          d.broker_rebates.map((r) => ({
            exchange: r.exchange.toUpperCase(),
            vol: `$${r.volume_usdt}`,
            rebate: `$${r.rebate_usdt}`,
            status: "已对账",
          }))
        );
      }
      if (d.promos) {
        setPromos(d.promos);
      }
    }).catch(() => undefined);
  }, [apiClient, isAuthenticated]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <CreditCard className="h-6 w-6 text-[#00E5FF]" />
            <span>财务、套餐与返佣清算</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            在线新增/调整订阅套餐价格/机器人数/配额/回测与期权权限、管理优惠码、代理商多级佣金规则与提现审核
          </p>
        </div>
        <Button
          variant="primary"
          size="sm"
          onClick={() => {
            setNewPlanOpen(true);
          }}
        >
          <Plus className="h-3.5 w-3.5" />
          <span>新增自定义套餐</span>
        </Button>
      </div>

      <Tabs defaultValue="plans">
        <TabsList>
          <TabsTrigger value="plans">订阅套餐编辑 ({plans.length})</TabsTrigger>
          <TabsTrigger value="orders">订单与优惠码</TabsTrigger>
          <TabsTrigger value="agents">代理商返佣与提现审核</TabsTrigger>
          <TabsTrigger value="broker">经纪商返佣对账</TabsTrigger>
        </TabsList>

        <TabsContent value="plans">
          <div className="grid gap-4 md:grid-cols-2">
            {plans.map((p) => (
              <div key={p.code} className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <Badge variant="cyan">{p.code.toUpperCase()}</Badge>
                    <input
                      type="text"
                      value={p.name}
                      onChange={(e) => {
                        const val = e.target.value;
                        setPlans((prev) => prev.map((x) => (x.code === p.code ? { ...x, name: val } : x)));
                      }}
                      className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1 font-bold"
                    />
                  </div>
                  <label className="inline-flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={p.allow_live_trading}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, allow_live_trading: checked } : x))
                        );
                      }}
                    />
                    <span>允许实盘</span>
                  </label>
                </div>

                <div className="grid grid-cols-2 gap-2.5">
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">月付 (USDT)</label>
                    <input
                      type="text"
                      value={p.monthly_price_usdt}
                      onChange={(e) => {
                        const val = e.target.value;
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, monthly_price_usdt: val } : x))
                        );
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">年付 (USDT)</label>
                    <input
                      type="text"
                      value={p.annual_price_usdt}
                      onChange={(e) => {
                        const val = e.target.value;
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, annual_price_usdt: val } : x))
                        );
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">最大活跃机器人</label>
                    <input
                      type="number"
                      value={p.max_active_bots}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, max_active_bots: val } : x))
                        );
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">每日 AI 配额</label>
                    <input
                      type="number"
                      value={p.daily_ai_quota}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, daily_ai_quota: val } : x))
                        );
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">最大回测天数</label>
                    <input
                      type="number"
                      value={p.max_backtest_days}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, max_backtest_days: val } : x))
                        );
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">回测并发数</label>
                    <input
                      type="number"
                      value={p.backtest_concurrency}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, backtest_concurrency: val } : x))
                        );
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                    />
                  </div>
                </div>
                <div className="flex flex-wrap gap-3 text-[11px]">
                  <label className="inline-flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={Boolean(p.allow_options)}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, allow_options: checked } : x))
                        );
                      }}
                    />
                    <span>允许期权策略</span>
                  </label>
                  <label className="inline-flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={Boolean(p.allow_arbitrage)}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, allow_arbitrage: checked } : x))
                        );
                      }}
                    />
                    <span>允许跨所套利</span>
                  </label>
                  <label className="inline-flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={p.is_active !== false}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setPlans((prev) =>
                          prev.map((x) => (x.code === p.code ? { ...x, is_active: checked } : x))
                        );
                      }}
                    />
                    <span>上架售卖中</span>
                  </label>
                </div>

                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => {
                    executeAuditedAction({
                      action: "finance.plan.update",
                      target: p.code,
                      before: {},
                      after: { ...p },
                      onExecute: () => undefined,
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdatePlan(
                          p.code,
                          {
                            name: p.name,
                            monthly_price_usdt: p.monthly_price_usdt,
                            annual_price_usdt: p.annual_price_usdt,
                            max_active_bots: p.max_active_bots,
                            daily_ai_quota: p.daily_ai_quota,
                            max_backtest_days: p.max_backtest_days || 365,
                            backtest_concurrency: p.backtest_concurrency || 2,
                            allow_live_trading: p.allow_live_trading,
                            allow_options: Boolean(p.allow_options),
                            allow_arbitrage: Boolean(p.allow_arbitrage),
                            is_active: p.is_active !== false,
                          },
                          totpCode
                        );
                      },
                    });
                  }}
                >
                  保存 {p.code.toUpperCase()} 套餐配置
                </Button>
              </div>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="orders">
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
              <h2 className="text-sm font-bold">近期订阅与支付订单</h2>
              {orders.length === 0 ? (
                <div className="text-[var(--lynx-text-muted)]">暂无支付订单</div>
              ) : (
                orders.map((ord) => (
                  <div
                    key={ord.id}
                    className="flex items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3.5 py-2.5"
                  >
                    <div>
                      <div className="lynx-mono-num font-bold">{ord.id} · {ord.plan}</div>
                      <div className="text-[11px] text-[var(--lynx-text-muted)]">{ord.email}</div>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="lynx-mono-num font-bold text-[#16C784]">{ord.amount}</span>
                      <Badge variant="profit">{ord.status}</Badge>
                    </div>
                  </div>
                ))
              )}
            </div>

            <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
              <h2 className="text-sm font-bold">发行与管理订阅优惠码</h2>
              <div className="grid grid-cols-3 gap-2">
                <input
                  type="text"
                  value={promoCode}
                  onChange={(e) => {
                    setPromoCode(e.target.value);
                  }}
                  placeholder="优惠码"
                  className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                />
                <input
                  type="number"
                  value={promoDiscount}
                  onChange={(e) => {
                    setPromoDiscount(e.target.value);
                  }}
                  placeholder="折扣减免%"
                  className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                />
                <input
                  type="number"
                  value={promoMaxUses}
                  onChange={(e) => {
                    setPromoMaxUses(e.target.value);
                  }}
                  placeholder="最大次数"
                  className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                />
              </div>
              <Button
                variant="primary"
                size="sm"
                onClick={() => {
                  const pct = Number(promoDiscount) || 20;
                  const maxU = Number(promoMaxUses) || 200;
                  executeAuditedAction({
                    action: "finance.promo.create",
                    target: promoCode,
                    before: {},
                    after: { discountPct: pct, maxUses: maxU },
                    onExecute: () => {
                      setPromos((prev) => [
                        { code: promoCode.toUpperCase(), discount_pct: pct, max_uses: maxU },
                        ...prev.filter((x) => x.code !== promoCode.toUpperCase()),
                      ]);
                    },
                    onExecuteAsync: async (totpCode) => {
                      const res = await apiClient.adminUpsertPromo(
                        { code: promoCode, discount_pct: pct, max_uses: maxU, is_active: true },
                        totpCode
                      );
                      setPromos(
                        res.data.map((p) => ({
                          code: asStr(p.code),
                          discount_pct: asNum(p.discount_pct, 20),
                          max_uses: asNum(p.max_uses, 100),
                        }))
                      );
                    },
                  });
                }}
              >
                保存/发行优惠码
              </Button>
              <div className="space-y-1.5 pt-2">
                {promos.map((p) => (
                  <div
                    key={p.code}
                    className="flex items-center justify-between rounded-lg border border-[var(--lynx-glass-border)] bg-black/20 px-3 py-1.5"
                  >
                    <span className="lynx-mono-num text-[#00E5FF]">
                      {p.code} · 减免 {p.discount_pct}% · 上限 {p.max_uses} 次
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        executeAuditedAction({
                          action: "finance.promo.delete",
                          target: p.code,
                          before: { code: p.code },
                          after: { deleted: true },
                          onExecute: () => {
                            setPromos((prev) => prev.filter((x) => x.code !== p.code));
                          },
                          onExecuteAsync: async (totpCode) => {
                            await apiClient.adminDeletePromo(p.code, totpCode);
                          },
                        });
                      }}
                      className="rounded p-1 text-[#EA3943] hover:bg-[#EA3943]/15"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="agents">
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
              <h2 className="text-sm font-bold">代理商多级返佣比例设置 (%)</h2>
              <div className="grid grid-cols-3 gap-2">
                {(["l1", "l2", "l3"] as const).map((lvl) => (
                  <div key={lvl}>
                    <label className="mb-1 block uppercase text-[var(--lynx-text-muted)]">
                      {lvl} 返佣%
                    </label>
                    <input
                      type="number"
                      value={commissionRules[lvl]}
                      onChange={(e) => {
                        const v = Number(e.target.value);
                        setCommissionRules((prev) => ({ ...prev, [lvl]: v }));
                      }}
                      className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
                    />
                  </div>
                ))}
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  executeAuditedAction({
                    action: "finance.commission_rules.update",
                    target: "agent_tiers",
                    before: {},
                    after: commissionRules,
                    onExecute: () => undefined,
                    onExecuteAsync: async (totpCode) => {
                      await apiClient.adminUpdateReferralRules(
                        [
                          { level: 1, rate_pct: String(commissionRules.l1), freeze_days: 7 },
                          { level: 2, rate_pct: String(commissionRules.l2), freeze_days: 7 },
                          { level: 3, rate_pct: String(commissionRules.l3), freeze_days: 7 },
                        ],
                        totpCode
                      );
                    },
                  });
                }}
              >
                保存返佣规则
              </Button>
            </div>

            <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
              <h2 className="text-sm font-bold">佣金结算与提现审核队列</h2>
              {withdrawals.length === 0 ? (
                <div className="text-[var(--lynx-text-muted)]">暂无待审核提现申请</div>
              ) : (
                withdrawals.map((w) => (
                  <div
                    key={w.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3"
                  >
                    <div>
                      <div className="font-bold">{w.agentEmail}</div>
                      <div className="lynx-mono-num text-[10px] text-[var(--lynx-text-muted)]">
                        {w.address}
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="lynx-mono-num font-bold text-[#00E5FF]">
                        ${w.amountUsdt.toFixed(2)}
                      </span>
                      {w.status === "pending" ? (
                        <>
                          <Button
                            variant="profit"
                            size="sm"
                            onClick={() => {
                              executeAuditedAction({
                                action: "finance.withdrawal.approve",
                                target: w.id,
                                before: { status: "pending" },
                                after: { status: "approved" },
                                onExecute: () => {
                                  setWithdrawals((prev) =>
                                    prev.map((x) => (x.id === w.id ? { ...x, status: "approved" } : x))
                                  );
                                },
                                onExecuteAsync: async (totpCode) => {
                                  await apiClient.adminReviewWithdrawal(
                                    w.id,
                                    { approved: true, tx_hash: `manual-${String(Date.now())}` },
                                    totpCode
                                  );
                                },
                              });
                            }}
                          >
                            批准打款
                          </Button>
                          <Button
                            variant="danger"
                            size="sm"
                            onClick={() => {
                              executeAuditedAction({
                                action: "finance.withdrawal.reject",
                                target: w.id,
                                before: { status: "pending" },
                                after: { status: "rejected" },
                                onExecute: () => {
                                  setWithdrawals((prev) =>
                                    prev.map((x) => (x.id === w.id ? { ...x, status: "rejected" } : x))
                                  );
                                },
                                onExecuteAsync: async (totpCode) => {
                                  await apiClient.adminReviewWithdrawal(
                                    w.id,
                                    { approved: false, reject_reason: "管理员拒绝提现" },
                                    totpCode
                                  );
                                },
                              });
                            }}
                          >
                            拒绝
                          </Button>
                        </>
                      ) : (
                        <Badge variant={w.status === "approved" ? "profit" : "loss"}>{w.status}</Badge>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </TabsContent>

        <TabsContent value="broker">
          <div className="lynx-glass rounded-2xl p-5 text-xs">
            <h2 className="mb-3 text-sm font-bold">交易所经纪商（Broker ID）返佣对账</h2>
            <div className="space-y-2">
              {brokerRebates.length === 0 ? (
                <div className="text-[var(--lynx-text-muted)]">暂无返佣对账记录</div>
              ) : (
                brokerRebates.map((b) => (
                  <div
                    key={b.exchange}
                    className="flex flex-wrap items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-4 py-3"
                  >
                    <span className="font-bold">{b.exchange}</span>
                    <span className="lynx-mono-num">当月撮合量：{b.vol}</span>
                    <span className="lynx-mono-num font-bold text-[#16C784]">核对返佣：{b.rebate}</span>
                    <Badge variant="profit">{b.status}</Badge>
                  </div>
                ))
              )}
            </div>
          </div>
        </TabsContent>
      </Tabs>

      <Dialog
        open={newPlanOpen}
        onClose={() => {
          setNewPlanOpen(false);
        }}
        title="新增自定义订阅套餐档位"
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">套餐代码 (小写字母/数字)</label>
              <input
                type="text"
                value={newPlan.code}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, code: e.target.value }));
                }}
                placeholder="如 vip_plus"
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">套餐名称</label>
              <input
                type="text"
                value={newPlan.name}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, name: e.target.value }));
                }}
                placeholder="如 VIP 机构增强版"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">月付 (USDT)</label>
              <input
                type="text"
                value={newPlan.monthly_price_usdt}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, monthly_price_usdt: e.target.value }));
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">年付 (USDT)</label>
              <input
                type="text"
                value={newPlan.annual_price_usdt}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, annual_price_usdt: e.target.value }));
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最大活跃机器人</label>
              <input
                type="number"
                value={newPlan.max_active_bots}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, max_active_bots: Number(e.target.value) }));
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">每日 AI 配额</label>
              <input
                type="number"
                value={newPlan.daily_ai_quota}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, daily_ai_quota: Number(e.target.value) }));
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
              />
            </div>
          </div>
          <div className="flex flex-wrap gap-4">
            <label className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={newPlan.allow_live_trading}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, allow_live_trading: e.target.checked }));
                }}
              />
              <span>允许实盘</span>
            </label>
            <label className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={Boolean(newPlan.allow_options)}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, allow_options: e.target.checked }));
                }}
              />
              <span>允许期权</span>
            </label>
            <label className="inline-flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={Boolean(newPlan.allow_arbitrage)}
                onChange={(e) => {
                  setNewPlan((prev) => ({ ...prev, allow_arbitrage: e.target.checked }));
                }}
              />
              <span>允许套利</span>
            </label>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setNewPlanOpen(false);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                if (!/^[a-z0-9_-]{2,32}$/.test(newPlan.code.trim().toLowerCase()) || !newPlan.name.trim()) {
                  return;
                }
                const payload = { ...newPlan, code: newPlan.code.trim().toLowerCase() };
                executeAuditedAction({
                  action: "finance.plan.create",
                  target: payload.code,
                  before: {},
                  after: payload,
                  onExecute: () => {
                    setPlans((prev) => [...prev, payload]);
                    setNewPlanOpen(false);
                  },
                  onExecuteAsync: async (totpCode) => {
                    await apiClient.adminCreatePlan(payload, totpCode);
                  },
                });
              }}
            >
              确认新增套餐
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
