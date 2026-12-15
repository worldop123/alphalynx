"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  ConfirmDangerDialog,
  EmptyState,
  PnLText,
  Skeleton,
  asNum,
  asStr,
  useLynxToast,
} from "@alphalynx/ui";
import { Lock, RefreshCw, ShieldAlert, Sparkles, Vault } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { z } from "zod";
import { MESSAGES } from "../../../i18n/messages";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

const createVaultSchema = z.object({
  name: z.string().trim().min(2, "资金仓名称至少 2 个字"),
  scheme_code: z.string().min(1),
  initial_capital_usdt: z.coerce.number().positive("本金必须大于 0"),
  profit_lockbox_ratio_pct: z.coerce.number().min(0).max(80),
  l4_risk_confirmed: z.boolean(),
});

export default function VaultsAndSchemesPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const locale = useAppStore((s) => s.locale);
  const accessToken = useAppStore((s) => s.accessToken);
  const { toast } = useLynxToast();
  const msg = MESSAGES[locale];

  const [loading, setLoading] = useState(true);
  const [schemes, setSchemes] = useState<Record<string, unknown>[]>([]);
  const [vaults, setVaults] = useState<Record<string, unknown>[]>([]);
  const [summary, setSummary] = useState<Record<string, unknown>>({});
  const [quizQuestions, setQuizQuestions] = useState<Record<string, unknown>[]>([]);

  // 5 题测评状态
  const [quizCapitalTier, setQuizCapitalTier] = useState("starter_500");
  const [quizDdTol, setQuizDdTol] = useState("low");
  const [quizStyle, setQuizStyle] = useState("steady");
  const [quizResult, setQuizResult] = useState<Record<string, unknown> | null>(null);
  const [submittingQuiz, setSubmittingQuiz] = useState(false);

  // 新建资金仓表单
  const [vaultName, setVaultName] = useState("主稳健生息金库");
  const [schemeCode, setSchemeCode] = useState("l2_all_weather");
  const [initialCap, setInitialCap] = useState("500");
  const [lockboxRatio, setLockboxRatio] = useState("30");
  const [l4Confirmed, setL4Confirmed] = useState(false);
  const [formErr, setFormErr] = useState<string | null>(null);
  const [creatingVault, setCreatingVault] = useState(false);

  // 二次确认利润保险箱划入 / 违禁尝试取回
  const [lockboxTargetId, setLockboxTargetId] = useState<string | null>(null);
  const [pnlInput, setPnlInput] = useState("50");

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [schemeRes, quizRes] = await Promise.all([
        apiClient.listEarnSchemes(),
        apiClient.getCapitalQuizQuestions(),
      ]);
      setSchemes(Array.isArray(schemeRes.data) ? schemeRes.data : []);
      setQuizQuestions(Array.isArray(quizRes.data) ? quizRes.data : []);
      if (accessToken) {
        const vRes = await apiClient.listVaults();
        setVaults(Array.isArray(vRes.data.items) ? vRes.data.items : []);
        setSummary(vRes.data.summary);
      }
    } catch (err) {
      toast({
        variant: "error",
        title: "加载资金仓与方案数据失败",
        description: err instanceof Error ? err.message : "请稍后重试",
      });
    } finally {
      setLoading(false);
    }
  }, [apiClient, accessToken, toast]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleRunQuiz = async (): Promise<void> => {
    setSubmittingQuiz(true);
    try {
      const res = await apiClient.evaluateCapitalQuiz({
        capital_tier: quizCapitalTier,
        max_drawdown_tolerance: quizDdTol,
        risk_style: quizStyle,
      });
      setQuizResult(res.data);
      const recScheme = asStr(res.data.recommended_scheme);
      if (recScheme) {
        setSchemeCode(recScheme);
      }
      toast({ variant: "success", title: "资金人格测评完成，已生成推荐方案" });
    } catch (err) {
      toast({
        variant: "error",
        title: "测评评估失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setSubmittingQuiz(false);
    }
  };

  const handleCreateVault = async (): Promise<void> => {
    setFormErr(null);
    const parsed = createVaultSchema.safeParse({
      name: vaultName,
      scheme_code: schemeCode,
      initial_capital_usdt: initialCap,
      profit_lockbox_ratio_pct: lockboxRatio,
      l4_risk_confirmed: l4Confirmed,
    });
    if (!parsed.success) {
      setFormErr(parsed.error.issues[0]?.message ?? "参数有误");
      return;
    }
    if (schemeCode.startsWith("l4_") && !parsed.data.l4_risk_confirmed) {
      setFormErr("L4 火箭挑战仓默认关闭，需勾选风险告知确认（绝不占用主仓保证金）");
      return;
    }
    setCreatingVault(true);
    try {
      await apiClient.createVault({
        name: parsed.data.name,
        scheme_code: parsed.data.scheme_code,
        allocated_capital_usdt: String(parsed.data.initial_capital_usdt),
        profit_lockbox_ratio_pct: String(parsed.data.profit_lockbox_ratio_pct),
        l4_risk_confirmed: parsed.data.l4_risk_confirmed,
      });
      toast({ variant: "success", title: "资金仓创建成功，硬风控隔离规则已启用" });
      await loadData();
    } catch (err) {
      setFormErr(err instanceof Error ? err.message : "创建资金仓失败");
    } finally {
      setCreatingVault(false);
    }
  };

  const handleConfirmSettleLockbox = async (): Promise<void> => {
    if (!lockboxTargetId) {
      return;
    }
    try {
      await apiClient.settleVaultProfit(lockboxTargetId, {
        realized_pnl_usdt: pnlInput || "50",
        idempotency_key: `settle-${String(Date.now())}`,
      });
      toast({ variant: "success", title: "利润抽离与只进不出保险箱划拨完成" });
      setLockboxTargetId(null);
      await loadData();
    } catch (err) {
      toast({
        variant: "error",
        title: "划拨失败",
        description: err instanceof Error ? err.message : "请检查金额",
      });
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold tracking-tight">{msg.vaultsTitle}</h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">{msg.vaultsSubtitle}</p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/templates">
            <Button variant="outline" size="sm">
              <Sparkles className="mr-1.5 h-3.5 w-3.5" />
              260+ 模板中心
            </Button>
          </Link>
          <Button variant="outline" size="sm" onClick={() => void loadData()} disabled={loading}>
            <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新
          </Button>
        </div>
      </div>

      {/* 汇总指标 */}
      <div className="grid gap-3 sm:grid-cols-4">
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-xs text-[var(--lynx-text-muted)]">资金仓总数</CardTitle>
          </CardHeader>
          <CardContent className="lynx-mono-num text-2xl font-bold">
            {vaults.length}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-xs text-[var(--lynx-text-muted)]">总分配权益 (USDT)</CardTitle>
          </CardHeader>
          <CardContent className="lynx-mono-num text-2xl font-bold text-[#00E5FF]">
            {asStr(summary.total_equity_usdt, "0.00")}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-xs text-[var(--lynx-text-muted)]">{msg.lockboxTitle}</CardTitle>
          </CardHeader>
          <CardContent className="lynx-mono-num flex items-center gap-1.5 text-2xl font-bold text-[#16C784]">
            <Lock className="h-4 w-4" />
            {asStr(summary.total_lockbox_usdt, "0.00")}
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-1">
            <CardTitle className="text-xs text-[var(--lynx-text-muted)]">不可关闭护盾</CardTitle>
          </CardHeader>
          <CardContent className="text-xs leading-snug text-amber-300">
            本金物理隔离 + 盈利自动抽离 + 回撤阶梯降杠杆 + 7 天冷静期
          </CardContent>
        </Card>
      </div>

      {/* 5 题资金人格测评与新建资金仓 */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Sparkles className="h-4 w-4 text-[#00E5FF]" />
              {msg.quizTitle}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="grid gap-3 sm:grid-cols-3">
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">计划投入资金</label>
                <select
                  value={quizCapitalTier}
                  onChange={(e) => {
                    setQuizCapitalTier(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-2"
                >
                  <option value="micro_50">20–200 U（小资金挑战）</option>
                  <option value="starter_500">200–1,000 U（稳健起步）</option>
                  <option value="growth_5000">1,000–10,000 U（组合配置）</option>
                  <option value="pro_50000">10,000 U+（机构多策略）</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">回撤承受度</label>
                <select
                  value={quizDdTol}
                  onChange={(e) => {
                    setQuizDdTol(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-2"
                >
                  <option value="ultra_low">极敏感（2%–4%）</option>
                  <option value="low">较低（5%–10%）</option>
                  <option value="medium">中等（12%–25%）</option>
                  <option value="rocket_isolated">仅接受隔离仓亏光</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">资金偏好风格</label>
                <select
                  value={quizStyle}
                  onChange={(e) => {
                    setQuizStyle(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-2"
                >
                  <option value="conservative_yield">低回撤固收/套利</option>
                  <option value="steady">稳健全天候平衡</option>
                  <option value="barbell">90% 金库 + 10% 火箭杠铃</option>
                  <option value="aggressive">高波段与雷达猎杀</option>
                </select>
              </div>
            </div>
            <div className="flex items-center justify-between pt-1">
              <span className="text-[11px] text-[var(--lynx-text-muted)]">
                问卷题库已就绪（{quizQuestions.length} 题核心评估维度）
              </span>
              <Button variant="primary" size="sm" disabled={submittingQuiz} onClick={() => void handleRunQuiz()}>
                {submittingQuiz ? "评估中..." : "生成匹配方案"}
              </Button>
            </div>
            {quizResult ? (
              <div className="rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/10 p-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-[#00E5FF]">
                    推荐方案：{asStr(quizResult.recommended_scheme)}（{asStr(quizResult.personality_label)}）
                  </span>
                  <Badge variant="profit">{asStr(quizResult.recommended_mode)}</Badge>
                </div>
                <p className="mt-1 text-[var(--lynx-text-muted)]">{asStr(quizResult.rationale_zh)}</p>
              </div>
            ) : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Vault className="h-4 w-4 text-[#7C3AED]" />
              创建独立隔离资金仓
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="grid gap-3 sm:grid-cols-2">
              <input
                type="text"
                value={vaultName}
                onChange={(e) => {
                  setVaultName(e.target.value);
                }}
                placeholder="资金仓名称"
                className="rounded-lg border border-white/10 bg-black/30 px-3 py-2"
              />
              <select
                value={schemeCode}
                onChange={(e) => {
                  setSchemeCode(e.target.value);
                }}
                className="rounded-lg border border-white/10 bg-black/30 px-3 py-2"
              >
                {schemes.map((s) => (
                  <option key={asStr(s.scheme_code)} value={asStr(s.scheme_code)}>
                    {asStr(s.label_zh, asStr(s.scheme_code))}
                  </option>
                ))}
              </select>
              <input
                type="number"
                value={initialCap}
                onChange={(e) => {
                  setInitialCap(e.target.value);
                }}
                placeholder="分配本金 (USDT)"
                className="lynx-mono-num rounded-lg border border-white/10 bg-black/30 px-3 py-2"
              />
              <input
                type="number"
                value={lockboxRatio}
                onChange={(e) => {
                  setLockboxRatio(e.target.value);
                }}
                placeholder="盈利转入保险箱比例 %"
                className="lynx-mono-num rounded-lg border border-white/10 bg-black/30 px-3 py-2"
              />
            </div>

            {schemeCode.startsWith("l4_") ? (
              <label className="flex items-center gap-2 rounded-lg border border-[#EA3943]/40 bg-[#EA3943]/10 p-2 text-[#EA3943]">
                <input
                  type="checkbox"
                  checked={l4Confirmed}
                  onChange={(e) => {
                    setL4Confirmed(e.target.checked);
                  }}
                />
                <span>我已理解 L4 挑战仓高波动与独立本金归零风险，亏完将进入 7 天冷静期且不占用主仓</span>
              </label>
            ) : null}

            {formErr ? <p className="text-[#EA3943]">{formErr}</p> : null}

            <div className="flex items-center justify-between">
              <span className="text-[11px] text-[var(--lynx-text-muted)]">{msg.riskDisclaimerShort}</span>
              <Button variant="primary" size="sm" disabled={creatingVault || !accessToken} onClick={() => void handleCreateVault()}>
                {creatingVault ? "创建中..." : "创建隔离资金仓"}
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* 我的资金仓列表 */}
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">我的隔离资金仓与回撤阶梯护盾</CardTitle>
        </CardHeader>
        <CardContent>
          {loading ? (
            <Skeleton className="h-32 w-full" />
          ) : vaults.length === 0 ? (
            <EmptyState
              title="暂无已激活的资金仓"
              description={accessToken ? "完成上方测评或选择一个方案即可创建首个隔离资金仓" : "请先登录查看并管理你的隔离资金仓"}
            />
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              {vaults.map((v) => {
                const vId = asStr(v.id);
                const ddPct = asNum(v.current_drawdown_pct, 0);
                const levMult = ddPct >= 30 ? "0x(仅允许平仓)" : ddPct >= 20 ? "0.25x" : ddPct >= 10 ? "0.50x" : "1.0x(正常)";
                return (
                  <div key={vId} className="rounded-xl border border-white/10 bg-black/25 p-4 text-xs space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="font-bold">{asStr(v.name)}</span>
                      <Badge variant="cyan">{asStr(v.scheme_code)}</Badge>
                    </div>
                    <div className="grid grid-cols-3 gap-2 pt-1">
                      <div>
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">当前权益</div>
                        <div className="lynx-mono-num font-bold">{asStr(v.current_equity_usdt)} U</div>
                      </div>
                      <div>
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">保险箱锁定</div>
                        <div className="lynx-mono-num font-bold text-[#16C784]">{asStr(v.lockbox_locked_usdt, "0")} U</div>
                      </div>
                      <div>
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">阶梯降杠杆</div>
                        <div className="lynx-mono-num font-semibold text-amber-300">{levMult}</div>
                      </div>
                    </div>
                    <div className="flex items-center justify-between border-t border-white/10 pt-2">
                      <div className="flex items-center gap-2">
                        <span className="text-[var(--lynx-text-muted)]">已实现盈亏</span>
                        <PnLText value={asNum(v.realized_pnl_usdt, 0)} />
                      </div>
                      <div className="flex items-center gap-2">
                        <input
                          type="number"
                          aria-label="本次结算盈利"
                          value={pnlInput}
                          onChange={(e) => {
                            setPnlInput(e.target.value);
                          }}
                          className="lynx-mono-num w-20 rounded border border-white/10 bg-black/30 px-2 py-1 text-[11px]"
                        />
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setLockboxTargetId(vId);
                          }}
                        >
                          <Lock className="mr-1 h-3 w-3" />
                          入保险箱
                        </Button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {/* 8 大方案对比总览表 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            平台 8 大赚U方案硬风控参数表（实时同步后端策略规范）
          </CardTitle>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-white/10 text-[var(--lynx-text-muted)]">
              <tr>
                <th className="py-2 pr-3">方案标识</th>
                <th className="py-2 pr-3">方案名称</th>
                <th className="py-2 pr-3">杠杆上限</th>
                <th className="py-2 pr-3">日亏损熔断</th>
                <th className="py-2 pr-3">总回撤熔断</th>
                <th className="py-2">隔离机制</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {schemes.map((s) => (
                <tr key={asStr(s.scheme_code)}>
                  <td className="lynx-mono-num py-2 pr-3 text-[#00E5FF]">{asStr(s.scheme_code)}</td>
                  <td className="py-2 pr-3 font-medium">{asStr(s.label_zh)}</td>
                  <td className="lynx-mono-num py-2 pr-3">{asStr(s.max_leverage)}x</td>
                  <td className="lynx-mono-num py-2 pr-3 text-amber-300">{asStr(s.daily_loss_limit_pct)}%</td>
                  <td className="lynx-mono-num py-2 pr-3 text-[#EA3943]">{asStr(s.max_drawdown_limit_pct)}%</td>
                  <td className="py-2 text-[var(--lynx-text-muted)]">
                    {s.isolated_by_default ? "物理/额度强制隔离" : "主账户稳健执行"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      <ConfirmDangerDialog
        open={lockboxTargetId !== null}
        onClose={() => {
          setLockboxTargetId(null);
        }}
        title="确认执行盈利抽离与利润保险箱锁定"
        description={`本次结算盈利 ${pnlInput || "50"} USDT 并按比例划入 Profit Lockbox（只进不出锁定额度），机器人不可再动用该部分资金。`}
        confirmPhrase="LOCKBOX"
        consequences={[
          "保险箱内锁定的盈利不可被任何杠杆机器人继续占用开仓",
          "L4 达翻倍阈值时同步抽回初始本金至金库安全账户",
        ]}
        onConfirm={() => {
          void handleConfirmSettleLockbox();
        }}
      />
    </div>
  );
}
