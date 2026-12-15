"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  Skeleton,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  asStr,
  useLynxToast,
} from "@alphalynx/ui";
import { Activity, FastForward, Play, ShieldAlert, Trophy } from "lucide-react";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { MESSAGES } from "../../../i18n/messages";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function RiskLabAndReplayPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const locale = useAppStore((s) => s.locale);
  const accessToken = useAppStore((s) => s.accessToken);
  const { toast } = useLynxToast();
  const msg = MESSAGES[locale];

  const [loadingScenarios, setLoadingScenarios] = useState(true);
  const [scenarios, setScenarios] = useState<Record<string, unknown>[]>([]);
  const [stressReports, setStressReports] = useState<Record<string, unknown>[]>([]);
  const [varResult, setVarResult] = useState<Record<string, unknown> | null>(null);
  const [runningStress, setRunningStress] = useState(false);

  // Market Replay State
  const [replaySessionId, setReplaySessionId] = useState<string | null>(null);
  const [replayState, setReplayState] = useState<Record<string, unknown> | null>(null);
  const [replaySpeed, setReplaySpeed] = useState(10);
  const [leaderboard, setLeaderboard] = useState<Record<string, unknown>[]>([]);
  const [orderQty, setOrderQty] = useState("0.05");

  const loadInitial = useCallback(async () => {
    setLoadingScenarios(true);
    try {
      const res = await apiClient.listStressScenarios();
      setScenarios(Array.isArray(res.data) ? res.data : []);
      if (accessToken) {
        const lbRes = await apiClient.getReplayLeaderboard("weekly-btc-crash");
        setLeaderboard(Array.isArray(lbRes.data) ? lbRes.data : []);
      }
    } catch {
      // 允许未登录或冷启动视图
    } finally {
      setLoadingScenarios(false);
    }
  }, [apiClient, accessToken]);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  const handleComputeVar = async (): Promise<void> => {
    if (!accessToken) {
      toast({ variant: "error", title: "请先登录后计算实时组合 VaR / CVaR" });
      return;
    }
    try {
      const res = await apiClient.calculatePortfolioVar({
        total_equity_usdt: "25000",
        positions: [
          {
            account_id: "acct-okx",
            exchange: "okx",
            symbol: "BTC/USDT:USDT",
            signed_quantity: "0.25",
            mark_price: "64000",
            leverage: "3",
          },
          {
            account_id: "acct-bn",
            exchange: "binance",
            symbol: "ETH/USDT:USDT",
            signed_quantity: "3.5",
            mark_price: "3200",
            leverage: "3",
          },
        ],
      });
      setVarResult(res.data);
      toast({ variant: "success", title: "跨账户组合 VaR / CVaR 计算完成" });
    } catch (err) {
      toast({
        variant: "error",
        title: "计算 VaR 失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    }
  };

  const handleRunAllBlackSwans = async (): Promise<void> => {
    if (!accessToken) {
      toast({ variant: "error", title: "请先登录执行黑天鹅压力测试" });
      return;
    }
    setRunningStress(true);
    try {
      const res = await apiClient.runStressTest({
        total_equity_usdt: "25000",
        positions: [
          {
            account_id: "acct-okx",
            exchange: "okx",
            symbol: "BTC/USDT:USDT",
            signed_quantity: "0.30",
            mark_price: "64000",
            leverage: "4",
          },
        ],
      });
      setStressReports(res.data.reports);
      toast({ variant: "success", title: "5 大历史黑天鹅情景压力测试完成" });
    } catch (err) {
      toast({
        variant: "error",
        title: "压力测试执行失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setRunningStress(false);
    }
  };

  const handleStartReplay = async (): Promise<void> => {
    if (!accessToken) {
      toast({ variant: "error", title: "请先登录启动行情回放模拟器" });
      return;
    }
    try {
      const res = await apiClient.createReplaySession({
        symbol: "BTC/USDT:USDT",
        initial_capital_usdt: "10000",
        speed_multiplier: replaySpeed,
        challenge_id: "weekly-btc-crash",
      });
      const sid = asStr(res.data.session_id);
      setReplaySessionId(sid);
      setReplayState(res.data);
      toast({ variant: "success", title: `回放练兵场已启动（${String(replaySpeed)}x 倍速）` });
    } catch (err) {
      toast({
        variant: "error",
        title: "启动回放失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    }
  };

  const handleStepReplay = async (barsCount: number): Promise<void> => {
    if (!replaySessionId) {
      return;
    }
    try {
      const res = await apiClient.stepReplaySession(replaySessionId, {
        bars_count: barsCount,
        speed_multiplier: replaySpeed,
      });
      setReplayState(res.data);
    } catch (err) {
      toast({
        variant: "error",
        title: "推进 K 线失败",
        description: err instanceof Error ? err.message : "请检查会话",
      });
    }
  };

  const handleManualReplayOrder = async (side: "buy" | "sell"): Promise<void> => {
    if (!replaySessionId) {
      return;
    }
    try {
      const res = await apiClient.replayManualOrder(replaySessionId, {
        side,
        quantity: orderQty || "0.05",
      });
      toast({
        variant: res.data.accepted ? "success" : "error",
        title: res.data.accepted ? "回放模拟委托已通过风控并成交" : "Lynx Shield 已拦截委托",
        description: asStr(res.data.reason),
      });
      setReplayState((prev) => ({ ...(prev ?? {}), last_order: res.data }));
    } catch (err) {
      toast({
        variant: "error",
        title: "回放下单失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    }
  };

  const handleSubmitChallenge = async (): Promise<void> => {
    if (!replaySessionId) {
      return;
    }
    try {
      await apiClient.submitReplayChallenge(replaySessionId, {
        challenge_id: "weekly-btc-crash",
        display_name: "灵犀实战训练者",
      });
      const lbRes = await apiClient.getReplayLeaderboard("weekly-btc-crash");
      setLeaderboard(Array.isArray(lbRes.data) ? lbRes.data : []);
      toast({ variant: "success", title: "成绩已提交至 Lynx Hub 挑战赛榜单" });
    } catch (err) {
      toast({
        variant: "error",
        title: "提交排行榜失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold tracking-tight">{msg.riskLabTitle}</h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          集成跨账户 VaR/CVaR 相关矩阵、5 大历史黑天鹅极端压测，以及 1–100x 倍速 Lynx Shield 守护回放练兵场。
        </p>
      </div>

      <Tabs defaultValue="var">
        <TabsList>
          <TabsTrigger value="var">组合 VaR 与相关矩阵</TabsTrigger>
          <TabsTrigger value="stress">黑天鹅压力测试</TabsTrigger>
          <TabsTrigger value="replay">1–100x 行情回放练兵场</TabsTrigger>
        </TabsList>

        <TabsContent value="var" className="space-y-4">
          <Card>
            <CardHeader className="flex flex-row items-center justify-between">
              <CardTitle className="flex items-center gap-2 text-sm">
                <Activity className="h-4 w-4 text-[#00E5FF]" />
                跨账户实时总敞口与 VaR / CVaR（95% / 99%）
              </CardTitle>
              <Button size="sm" variant="primary" onClick={() => void handleComputeVar()}>
                立即测算组合 VaR
              </Button>
            </CardHeader>
            <CardContent className="text-xs">
              {varResult ? (
                <div className="grid gap-3 sm:grid-cols-4">
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3">
                    <div className="text-[var(--lynx-text-muted)]">总净敞口 (USDT)</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold">{asStr(varResult.gross_exposure_usdt)}</div>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3">
                    <div className="text-[var(--lynx-text-muted)]">95% / 99% VaR</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold text-amber-300">
                      {asStr(varResult.var_95_usdt)} / {asStr(varResult.var_99_usdt)}
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3">
                    <div className="text-[var(--lynx-text-muted)]">99% CVaR (期望尾部损失)</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold text-[#EA3943]">
                      {asStr(varResult.cvar_99_usdt)}
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3">
                    <div className="text-[var(--lynx-text-muted)]">联动降仓状态</div>
                    <div className="mt-1">
                      <Badge variant={varResult.auto_deleverage_triggered ? "loss" : "profit"}>
                        {varResult.auto_deleverage_triggered ? "触发自动降杠杆" : "处于安全阈值内"}
                      </Badge>
                    </div>
                  </div>
                </div>
              ) : (
                <EmptyState
                  title="点击右上角测算实时组合风险"
                  description="汇总所有已绑定交易所账户、资金仓与机器人头寸的真实相关性与尾部损失分布"
                />
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="stress" className="space-y-4">
          <Card>
            <CardHeader className="flex flex-row items-center justify-between">
              <CardTitle className="flex items-center gap-2 text-sm">
                <ShieldAlert className="h-4 w-4 text-[#EA3943]" />
                5 大历史黑天鹅冲击（3·12 / LUNA / FTX / 8·5 / 10·11）
              </CardTitle>
              <Button size="sm" variant="primary" disabled={runningStress} onClick={() => void handleRunAllBlackSwans()}>
                {runningStress ? "冲击推演中..." : "一键全情景压力测试"}
              </Button>
            </CardHeader>
            <CardContent className="space-y-4 text-xs">
              {loadingScenarios ? (
                <Skeleton className="h-28 w-full" />
              ) : (
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                  {scenarios.map((sc) => (
                    <div key={asStr(sc.code)} className="rounded-xl border border-white/10 bg-black/25 p-3">
                      <div className="font-bold text-[#00E5FF]">{asStr(sc.name_zh)}</div>
                      <div className="mt-1 text-[11px] text-[var(--lynx-text-muted)]">{asStr(sc.description_zh)}</div>
                    </div>
                  ))}
                </div>
              )}

              {stressReports.length > 0 ? (
                <div className="grid gap-3 md:grid-cols-2">
                  {stressReports.map((rep) => (
                    <div key={asStr(rep.scenario_code)} className="rounded-xl border border-[#EA3943]/30 bg-black/30 p-3">
                      <div className="flex items-center justify-between">
                        <span className="font-bold">{asStr(rep.scenario_name)}</span>
                        <Badge variant={rep.survived ? "profit" : "loss"}>
                          {rep.survived ? "存活" : "面临强平冲击"}
                        </Badge>
                      </div>
                      <div className="mt-2 flex justify-between text-[11px]">
                        <span>冲击后预估亏损：{asStr(rep.estimated_loss_usdt)} USDT</span>
                        <span>回撤：{asStr(rep.stressed_drawdown_pct)}%</span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : null}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="replay" className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-3">
            <Card className="lg:col-span-2">
              <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="flex items-center gap-2 text-sm">
                  <FastForward className="h-4 w-4 text-[#00E5FF]" />
                  {msg.replayLabTitle}
                </CardTitle>
                <div className="flex items-center gap-2 text-xs">
                  <select
                    value={replaySpeed}
                    onChange={(e) => {
                      setReplaySpeed(Number(e.target.value));
                    }}
                    className="rounded-lg border border-white/10 bg-black/30 px-2 py-1"
                  >
                    {[1, 5, 10, 25, 50, 100].map((sp) => (
                      <option key={sp} value={sp}>
                        {sp}x 倍速
                      </option>
                    ))}
                  </select>
                  <Button size="sm" variant="primary" onClick={() => void handleStartReplay()}>
                    <Play className="mr-1 h-3.5 w-3.5" />
                    启动/重置回放
                  </Button>
                </div>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                {replaySessionId ? (
                  <>
                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-white/10 bg-black/30 p-3">
                      <span>会话: {replaySessionId}</span>
                      <Button size="sm" variant="outline" onClick={() => void handleStepReplay(1)}>
                        推演 +1 根 K 线
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => void handleStepReplay(5)}>
                        推演 +5 根 K 线
                      </Button>
                      <input
                        type="number"
                        value={orderQty}
                        onChange={(e) => {
                          setOrderQty(e.target.value);
                        }}
                        className="lynx-mono-num w-20 rounded border border-white/10 bg-black/30 px-2 py-1"
                      />
                      <Button size="sm" variant="primary" onClick={() => void handleManualReplayOrder("buy")}>
                        回放买入
                      </Button>
                      <Button size="sm" variant="danger" onClick={() => void handleManualReplayOrder("sell")}>
                        回放卖出
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => void handleSubmitChallenge()}>
                        提交挑战赛成绩
                      </Button>
                    </div>
                    <pre className="max-h-56 overflow-auto rounded-xl border border-white/10 bg-black/40 p-3 lynx-mono-num text-[11px]">
                      {JSON.stringify(replayState, null, 2)}
                    </pre>
                  </>
                ) : (
                  <EmptyState
                    title="准备进入历史极端行情演练场"
                    description="支持 1–100x 倍速推进真实历史 K 线并强制经过 Lynx Shield 审查，完成后可提交挑战赛排名"
                  />
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-sm">
                  <Trophy className="h-4 w-4 text-amber-400" />
                  Lynx Hub 回放挑战排行榜
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                {leaderboard.length === 0 ? (
                  <EmptyState title="暂无挑战记录" description="完成一次回放后提交成绩即可上榜" />
                ) : (
                  leaderboard.map((entry, idx) => (
                    <div
                      key={`${asStr(entry.user_id)}-${String(idx)}`}
                      className="flex items-center justify-between rounded-lg border border-white/10 bg-black/25 px-3 py-2"
                    >
                      <span>
                        #{idx + 1} {asStr(entry.display_name, asStr(entry.user_id))}
                      </span>
                      <span className="lynx-mono-num font-bold text-[#16C784]">
                        {asStr(entry.return_pct)}%
                      </span>
                    </div>
                  ))
                )}
              </CardContent>
            </Card>
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
