"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, Dialog, asStr, useLynxToast } from "@alphalynx/ui";
import { Activity, Database, FlaskConical, RefreshCw, ShieldAlert, Sliders } from "lucide-react";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";

export default function AdminE9OpsPage(): ReactElement {
  const { apiClient, isAuthenticated, executeAuditedAction } = useAdminContext();
  const { toast } = useLynxToast();

  const [loading, setLoading] = useState(false);
  const [exchanges, setExchanges] = useState<Record<string, unknown>[]>([]);
  const [schemes, setSchemes] = useState<Record<string, unknown>[]>([]);
  const [aiOverview, setAiOverview] = useState<Record<string, unknown> | null>(null);
  const [datahubQuality, setDatahubQuality] = useState<Record<string, unknown> | null>(null);
  const [evidenceResult, setEvidenceResult] = useState<Record<string, unknown> | null>(null);
  const [autoTrainerStatus, setAutoTrainerStatus] = useState<Record<string, unknown> | null>(null);
  const [newsReport, setNewsReport] = useState<Record<string, unknown> | null>(null);
  const [trainerBusy, setTrainerBusy] = useState(false);

  const [editingScheme, setEditingScheme] = useState<Record<string, unknown> | null>(null);
  const [maxLev, setMaxLev] = useState("3");
  const [dailyLim, setDailyLim] = useState("3");
  const [ddLim, setDdLim] = useState("15");
  const [minCap, setMinCap] = useState("100");
  const [schemeErr, setSchemeErr] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    if (!isAuthenticated) {
      return;
    }
    setLoading(true);
    try {
      const [exRes, scRes, aiRes, qRes, trRes, nwRes] = await Promise.all([
        apiClient.adminListExchangesHealth(),
        apiClient.adminListEarnSchemes(),
        apiClient.adminGetAiResearchOverview(),
        apiClient.adminGetDatahubQuality(),
        apiClient.adminGetAutoTrainerStatus().catch(() => null),
        apiClient.getDatahubNews(15).catch(() => null),
      ]);
      setExchanges(Array.isArray(exRes.data) ? exRes.data : []);
      setSchemes(Array.isArray(scRes.data) ? scRes.data : []);
      setAiOverview(aiRes.data);
      setDatahubQuality(qRes.data);
      if (trRes && trRes.data) {
        setAutoTrainerStatus(trRes.data);
      }
      if (nwRes && nwRes.data) {
        setNewsReport(nwRes.data);
      }
    } catch (err) {
      toast({
        variant: "error",
        title: "加载 运维面板数据失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setLoading(false);
    }
  }, [apiClient, isAuthenticated, toast]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleSeedColdStart = (): void => {
    executeAuditedAction({
      action: "datahub.cold_start_seed",
      target: "datahub_2_0",
      before: { seeded: false },
      after: { seeded: true },
      onExecute: () => {
        toast({ variant: "success", title: "冷启动数据包（黑天鹅 / 宏观 / 谱系）导入完成" });
      },
      onExecuteAsync: async (totpCode) => {
        const res = await apiClient.adminSeedDatahub(totpCode);
        setDatahubQuality(res.data);
      },
    });
  };

  const handleEvaluateTemplates = (): void => {
    executeAuditedAction({
      action: "templates.evidence_evaluate",
      target: "official_template_catalog",
      before: { status: "scheduled" },
      after: { status: "evaluated_and_demoted" },
      onExecute: () => {
        toast({ variant: "success", title: "模板每周滚动重测与衰退下架审核完成" });
      },
      onExecuteAsync: async (totpCode) => {
        const res = await apiClient.adminEvaluateTemplateEvidence(
          { templates: [] },
          totpCode
        );
        setEvidenceResult(res.data);
      },
    });
  };

  const handleSaveScheme = (): void => {
    if (!editingScheme) {
      return;
    }
    const lev = Number(maxLev);
    const dLim = Number(dailyLim);
    const dd = Number(ddLim);
    const cap = Number(minCap);
    if (dLim <= 0 || dd <= 0 || lev < 1 || cap <= 0) {
      setSchemeErr("合规红线：杠杆 ≥ 1，日亏损熔断(%)与总回撤熔断(%) 必须大于 0");
      return;
    }
    const code = asStr(editingScheme.scheme_code);
    executeAuditedAction({
      action: "earn_scheme_risk.update",
      target: code,
      before: {
        max_leverage: asStr(editingScheme.max_leverage),
        daily_loss_limit_pct: asStr(editingScheme.daily_loss_limit_pct),
        max_drawdown_limit_pct: asStr(editingScheme.max_drawdown_limit_pct),
      },
      after: { max_leverage: maxLev, daily_loss_limit_pct: dailyLim, max_drawdown_limit_pct: ddLim },
      onExecute: () => {
        setEditingScheme(null);
        void loadAll();
        toast({ variant: "success", title: `方案 [${code}] 风控参数已更新并写入审计日志` });
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminUpdateEarnScheme(
          code,
          {
            max_leverage: maxLev,
            daily_loss_limit_pct: dailyLim,
            max_drawdown_limit_pct: ddLim,
            min_equity_usdt: minCap,
            enabled_by_default: true,
          },
          totpCode
        );
      },
    });
  };

  const handleOverrideReject = (proposalId: string): void => {
    executeAuditedAction({
      action: "ai_research.override_reject",
      target: proposalId,
      before: { status: "pending" },
      after: { status: "rejected" },
      onExecute: () => {
        void loadAll();
        toast({ variant: "success", title: `提案 ${proposalId} 已强制驳回` });
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminOverrideRejectResearch(
          proposalId,
          { note: "管理员审慎风控一票驳回" },
          totpCode
        );
      },
    });
  };

  const handleRunAutoTrainer = (): void => {
    setTrainerBusy(true);
    executeAuditedAction({
      action: "quant.auto_trainer.run_demo_benchmark_and_train",
      target: "lightquant_v2_moe",
      before: { promoted: Boolean(autoTrainerStatus?.promoted) },
      after: { trigger: "manual_demo_benchmark_train" },
      onExecute: () => {
        setTrainerBusy(false);
        void loadAll();
        toast({ variant: "success", title: "全策略/全模式模拟盘基准与防亏损闸门训练已触发完成" });
      },
      onExecuteAsync: async (totpCode) => {
        try {
          const res = await apiClient.adminRunAutoTrainer(totpCode);
          if (res.data) {
            setAutoTrainerStatus(res.data);
          }
        } finally {
          setTrainerBusy(false);
        }
      },
    });
  };

  const handleRefreshNews = (): void => {
    executeAuditedAction({
      action: "datahub.news.force_refresh",
      target: "global_turbulence_news",
      before: { total_deduped: asStr(newsReport?.total_deduped, "0") },
      after: { refresh: true },
      onExecute: () => {
        void loadAll();
        toast({ variant: "success", title: "全球加密/美股宏观动荡新闻全网采集与去重完成" });
      },
      onExecuteAsync: async (totpCode) => {
        const res = await apiClient.adminRefreshDatahubNews(totpCode);
        if (res.data) {
          setNewsReport(res.data);
        }
      },
    });
  };

  const proposals = Array.isArray(aiOverview?.proposals)
    ? (aiOverview.proposals as Record<string, unknown>[])
    : [];
  const trainerBenchmarks = Array.isArray(autoTrainerStatus?.benchmarks)
    ? (autoTrainerStatus.benchmarks as Record<string, unknown>[])
    : [];
  const rejectionReasons = Array.isArray(autoTrainerStatus?.rejection_reasons)
    ? (autoTrainerStatus.rejection_reasons as unknown[]).map((r) => String(r))
    : [];
  const newsItems = Array.isArray(newsReport?.items)
    ? (newsReport.items as Record<string, unknown>[])
    : [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold tracking-tight">数据仓 2.0 · 7 所健康度 · 8 大方案风控与 AI 研究监控</h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            所有冷启动导入、模板衰退重测、方案熔断参数修改与 AI 研究一票驳回均需 2FA 授权并写入审计日志。
          </p>
        </div>
        <Button size="sm" variant="outline" disabled={loading} onClick={() => void loadAll()}>
          <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新运维状态
        </Button>
      </div>

      {/* 1. 冷启动数据包与模板衰退审核 */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="flex items-center gap-2 text-sm">
              <Database className="h-4 w-4 text-[#00E5FF]" />
              DataHub 2.0 冷启动数据包与数据质量监控
            </CardTitle>
            <Button size="sm" variant="primary" onClick={handleSeedColdStart}>
              导入冷启动数据包
            </Button>
          </CardHeader>
          <CardContent className="text-xs">
            <pre className="max-h-44 overflow-auto rounded-lg border border-white/10 bg-black/30 p-3 lynx-mono-num text-[11px]">
              {JSON.stringify(datahubQuality ?? { status: "ready" }, null, 2)}
            </pre>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="flex items-center gap-2 text-sm">
              <ShieldAlert className="h-4 w-4 text-amber-400" />
              官方模板每周重测与衰退下架审核
            </CardTitle>
            <Button size="sm" variant="outline" onClick={handleEvaluateTemplates}>
              立即执行衰退巡检
            </Button>
          </CardHeader>
          <CardContent className="text-xs">
            <pre className="max-h-44 overflow-auto rounded-lg border border-white/10 bg-black/30 p-3 lynx-mono-num text-[11px]">
              {JSON.stringify(evidenceResult ?? { notice: "点击右上角触发官方影子盘实证对比与衰退降权" }, null, 2)}
            </pre>
          </CardContent>
        </Card>
      </div>

      {/* 2. 7 家交易所与 Hyperliquid DEX 健康度 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <Activity className="h-4 w-4 text-[#16C784]" />
            7 大交易所与 Hyperliquid 链上 DEX 连接健康度
          </CardTitle>
        </CardHeader>
        <CardContent className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {exchanges.map((ex) => (
            <div key={asStr(ex.exchange)} className="rounded-xl border border-white/10 bg-black/25 p-3 text-xs space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="font-bold">{asStr(ex.label)}</span>
                <Badge variant="profit">{asStr(ex.ws_status)}</Badge>
              </div>
              <div className="text-[11px] text-[var(--lynx-text-muted)]">
                类型: {asStr(ex.type)} · 统一保证金: {ex.unified_margin ? "支持" : "否"}
              </div>
              <div className="flex justify-between pt-1 lynx-mono-num text-[11px]">
                <span>延迟 {asStr(ex.rest_latency_ms)}ms</span>
                <span>绑定 {asStr(ex.bound_accounts)} 账户</span>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      {/* 3. 8 大赚U方案风控参数编辑器 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <Sliders className="h-4 w-4 text-[#7C3AED]" />
            8 大赚U方案硬风控参数编辑（严禁关闭熔断）
          </CardTitle>
        </CardHeader>
        <CardContent className="overflow-x-auto text-xs">
          <table className="w-full text-left">
            <thead className="border-b border-white/10 text-[var(--lynx-text-muted)]">
              <tr>
                <th className="py-2 pr-3">方案</th>
                <th className="py-2 pr-3">最大杠杆</th>
                <th className="py-2 pr-3">日亏损熔断</th>
                <th className="py-2 pr-3">总回撤熔断</th>
                <th className="py-2 pr-3">最小资金</th>
                <th className="py-2">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {schemes.map((s) => (
                <tr key={asStr(s.scheme_code)}>
                  <td className="py-2 pr-3 font-medium">{asStr(s.label_zh, asStr(s.scheme_code))}</td>
                  <td className="lynx-mono-num py-2 pr-3">{Number(s.max_leverage || 0)}x</td>
                  <td className="lynx-mono-num py-2 pr-3 text-amber-300">{Number(s.daily_loss_limit_pct || 0)}%</td>
                  <td className="lynx-mono-num py-2 pr-3 text-[#EA3943]">{Number(s.max_drawdown_limit_pct || 0)}%</td>
                  <td className="lynx-mono-num py-2 pr-3">{Number(s.min_equity_usdt || 0)} U</td>
                  <td className="py-2">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setEditingScheme(s);
                        setMaxLev(String(Number(s.max_leverage || 1)));
                        setDailyLim(String(Number(s.daily_loss_limit_pct || 1)));
                        setDdLim(String(Number(s.max_drawdown_limit_pct || 5)));
                        setMinCap(String(Number(s.min_equity_usdt || 10)));
                        setSchemeErr(null);
                      }}
                    >
                      编辑风控
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      {/* 4. AI 研究员多重检验监控 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <FlaskConical className="h-4 w-4 text-[#00E5FF]" />
            AI 量化研究员多重检验与人工审慎监督
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          <div className="flex flex-wrap gap-3">
            <Badge variant="cyan">累计队列: {asStr(aiOverview?.total_proposals_queued, "0")}</Badge>
            <Badge variant="warning">待人工审定: {asStr(aiOverview?.pending_review_count, "0")}</Badge>
            <Badge variant="profit">自动实盘拦截: 已全局强制锁定</Badge>
          </div>
          {proposals.map((p) => {
            const pid = asStr(p.proposal_id);
            return (
              <div key={pid} className="flex items-center justify-between rounded-lg border border-white/10 bg-black/25 p-3">
                <div>
                  <span className="font-bold">{asStr(p.title)}</span>
                  <span className="ml-2 text-[var(--lynx-text-muted)]">
                    试验次数 {asStr(p.multiple_testing_trials)} · 校正夏普 {asStr(p.adjusted_sharpe)}
                  </span>
                </div>
                <Button size="sm" variant="outline" onClick={() => { handleOverrideReject(pid); }}>
                  强制驳回
                </Button>
              </div>
            );
          })}
        </CardContent>
      </Card>

      {/* AI 全自动闭环训练 + 全策略/全模式模拟盘基准与防亏损闸门 */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-sm">
              <FlaskConical className="h-4 w-4 text-[#00E5FF]" />
              <span>AI 全自动模拟盘基准测试 &amp; 防亏损闭环训练（MoE）</span>
            </CardTitle>
            <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">
              遍历全模式（稳健/平衡/激进/智能）与核心策略在模拟盘的数据表现，严格通过净收益&gt;0、夏普达标、回撤≤15% 防亏损闸门后才允许覆盖线上权重。
            </p>
          </div>
          <Button variant="primary" size="sm" loading={trainerBusy} onClick={handleRunAutoTrainer}>
            <RefreshCw className="h-3.5 w-3.5" />
            运行全策略模拟盘基准 &amp; 防亏损训练
          </Button>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={Boolean(autoTrainerStatus?.promoted) ? "profit" : "warning"}>
              模型晋升闸门: {Boolean(autoTrainerStatus?.promoted) ? "PASS · 已晋升新权重" : "GUARDED · 保持旧基线 / 拒绝亏损权重"}
            </Badge>
            <Badge variant="cyan">
              闸门状态: {asStr(autoTrainerStatus?.gate_status, "not_trained")}
            </Badge>
            <Badge variant="default">
              评测组合数: {String(trainerBenchmarks.length)}
            </Badge>
          </div>
          {rejectionReasons.length > 0 ? (
            <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-2.5 text-[11px] text-amber-300">
              防亏损拦截原因：{rejectionReasons.join("；")}
            </div>
          ) : null}
          {trainerBenchmarks.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[11px]">
                <thead>
                  <tr className="border-b border-white/10 text-[var(--lynx-text-muted)]">
                    <th className="py-1.5 pr-3">策略</th>
                    <th className="py-1.5 pr-3">模式</th>
                    <th className="py-1.5 pr-3">模拟盘净收益</th>
                    <th className="py-1.5 pr-3">夏普</th>
                    <th className="py-1.5 pr-3">最大回撤</th>
                    <th className="py-1.5">防亏损判定</th>
                  </tr>
                </thead>
                <tbody>
                  {trainerBenchmarks.slice(0, 12).map((b, i) => {
                    const rowPass = Number(b.total_return_pct ?? 0) > 0 && Number(b.max_drawdown_pct ?? 100) <= 15 && Number(b.sharpe_ratio ?? 0) >= 0.5;
                    return (
                    <tr key={`${asStr(b.strategy_code)}-${asStr(b.trading_mode)}-${String(i)}`} className="border-b border-white/5">
                      <td className="py-1.5 pr-3 font-medium">{asStr(b.strategy_code)}</td>
                      <td className="py-1.5 pr-3">{asStr(b.trading_mode)}</td>
                      <td className={`lynx-mono-num py-1.5 pr-3 ${Number(b.total_return_pct ?? 0) >= 0 ? "text-[#16C784]" : "text-[#EA3943]"}`}>
                        {asStr(b.total_return_pct)}%
                      </td>
                      <td className="lynx-mono-num py-1.5 pr-3">{asStr(b.sharpe_ratio)}</td>
                      <td className="lynx-mono-num py-1.5 pr-3">{asStr(b.max_drawdown_pct)}%</td>
                      <td className="py-1.5">
                        <Badge variant={rowPass ? "profit" : "loss"}>
                          {rowPass ? "通过" : "拦截"}
                        </Badge>
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="text-[var(--lynx-text-muted)]">
              点击上方按钮可立即执行一次全策略、全模式的模拟盘完整基准压测并触发防亏损 MoE 闭环训练。
            </div>
          )}
        </CardContent>
      </Card>

      {/* 全球加密/美股/宏观动荡新闻去重与机器人风控消费监控 */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Database className="h-4 w-4 text-[#00E5FF]" />
              <span>全球动荡新闻全自动采集去重 &amp; AI/机器人联动监控</span>
            </CardTitle>
            <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">
              实时监测加密与股票/宏观突发新闻源去重率、市场动荡指数，并直接驱动小灵 AI 与 Autopilot 机器人动态减仓保护。
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={handleRefreshNews}>
            <RefreshCw className="h-3.5 w-3.5" />
            立即全网采集去重
          </Button>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={Boolean(newsReport?.halt_new_longs) ? "loss" : "profit"}>
              动荡等级: {asStr(newsReport?.turbulence_regime, "CALM")}
            </Badge>
            <Badge variant="cyan">
              建议仓位系数: {asStr(newsReport?.recommended_risk_multiplier, "1.0")}x
            </Badge>
            <Badge variant="default">
              已去重保留: {asStr(newsReport?.total_deduped, "0")} 条 / 原始 {asStr(newsReport?.raw_collected, "0")} 条
            </Badge>
          </div>
          {newsItems.length > 0 ? (
            <div className="space-y-1.5">
              {newsItems.slice(0, 5).map((item, idx) => (
                <div key={`${asStr(item.url_hash, String(idx))}-${String(idx)}`} className="flex items-center justify-between gap-2 rounded-lg border border-white/10 bg-black/25 px-3 py-2">
                  <span className="truncate font-medium">{asStr(item.title)}</span>
                  <Badge variant="cyan">{asStr(item.source, "feed")} · {asStr(item.category, "macro")}</Badge>
                </div>
              ))}
            </div>
          ) : null}
        </CardContent>
      </Card>

      <Dialog
        open={editingScheme !== null}
        onClose={() => {
          setEditingScheme(null);
        }}
        title={`编辑赚U方案硬风控: ${asStr(editingScheme?.label_zh)}`}
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最大杠杆</label>
              <input value={maxLev} onChange={(e) => { setMaxLev(e.target.value); }} className="lynx-mono-num w-full rounded border border-white/10 bg-black/30 px-2.5 py-1.5" />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">日亏损熔断 % (&gt;0)</label>
              <input value={dailyLim} onChange={(e) => { setDailyLim(e.target.value); }} className="lynx-mono-num w-full rounded border border-white/10 bg-black/30 px-2.5 py-1.5" />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">总回撤熔断 % (&gt;0)</label>
              <input value={ddLim} onChange={(e) => { setDdLim(e.target.value); }} className="lynx-mono-num w-full rounded border border-white/10 bg-black/30 px-2.5 py-1.5" />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最小资金门槛 (USDT)</label>
              <input value={minCap} onChange={(e) => { setMinCap(e.target.value); }} className="lynx-mono-num w-full rounded border border-white/10 bg-black/30 px-2.5 py-1.5" />
            </div>
          </div>
          {schemeErr ? <p className="text-[#EA3943]">{schemeErr}</p> : null}
          <div className="flex justify-end gap-2">
            <Button variant="outline" size="sm" onClick={() => { setEditingScheme(null); }}>取消</Button>
            <Button variant="primary" size="sm" onClick={handleSaveScheme}>提交并 2FA 审计</Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
