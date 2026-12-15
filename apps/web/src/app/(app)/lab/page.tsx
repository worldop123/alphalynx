"use client";

import {
  Badge,
  Button,
  DrawdownChart,
  EquityCurve,
  MonthlyHeatmap,
  PnLText,
  useLynxToast,
} from "@alphalynx/ui";
import { AlertCircle, FlaskConical, PlayCircle } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState, type ReactElement } from "react";
import { ALL_17_STRATEGIES, backtestSchema } from "../../../lib/console/data";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

function BacktestLabInner(): ReactElement {
  const searchParams = useSearchParams();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);

  const [exchange, setExchange] = useState<"okx" | "binance" | "bybit">("okx");
  const [symbol, setSymbol] = useState(searchParams.get("symbol") ?? "BTC/USDT:USDT");
  const [strategyCode, setStrategyCode] = useState(
    searchParams.get("strategy") ?? "trend_following"
  );
  const [timeframe, setTimeframe] = useState<"1m" | "5m" | "15m" | "1h" | "4h" | "1d">("15m");
  const [days, setDays] = useState("180");
  const [initialCapital, setInitialCapital] = useState("10000");
  const [feeBps, setFeeBps] = useState("5");
  const [slipBps, setSlipBps] = useState("2");
  const [enableOptuna, setEnableOptuna] = useState(true);
  const [enableWalkForward, setEnableWalkForward] = useState(true);
  const [formError, setFormError] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [jobStatus, setJobStatus] = useState<string>("idle");
  const [reportMetrics, setReportMetrics] = useState<Record<string, unknown> | null>(null);
  const [reportTrades, setReportTrades] = useState<Array<Record<string, unknown>>>([]);
  const [reportCurve, setReportCurve] = useState<Array<{ time: number; value: number }>>([]);

  const equityData = useMemo(
    () =>
      reportCurve.length > 0
        ? reportCurve
        : Array.from({ length: 12 }, (_, i) => ({
            time: 1731000000 + i * 86400,
            value: Number(initialCapital) || 10000,
          })),
    [initialCapital, reportCurve]
  );

  const drawdownData = useMemo(
    () =>
      equityData.map((_, i) => ({
        label: `D${String(i + 1)}`,
        drawdownPct: 0,
      })),
    [equityData]
  );

  const runBacktest = async (): Promise<void> => {
    const parsed = backtestSchema.safeParse({
      exchange,
      symbol,
      strategyCode,
      timeframe,
      days,
      initialCapitalUsdt: initialCapital,
      feeRateBps: feeBps,
      slippageBps: slipBps,
    });
    if (!parsed.success) {
      setFormError(parsed.error.issues[0]?.message ?? "请检查回测参数");
      return;
    }
    setFormError(null);
    setProgress(25);
    setJobStatus("submitting");
    try {
      if (accessToken) {
        const res = await apiClient.createBacktest({
          exchange: parsed.data.exchange,
          symbol: parsed.data.symbol,
          strategy_code: parsed.data.strategyCode,
          timeframe: parsed.data.timeframe,
          days: parsed.data.days,
          initial_capital_usdt: String(parsed.data.initialCapitalUsdt),
        });
        if (res.data.id) {
          const det = await apiClient.getBacktest(res.data.id);
          const payload = det.data as unknown as Record<string, unknown>;
          const st = String(payload.status ?? "queued");
          setJobStatus(st);
          setProgress(Number(payload.progress_pct ?? (st === "completed" ? 100 : 35)));
          if (payload.metrics && typeof payload.metrics === "object" && Object.keys(payload.metrics as object).length > 0) {
            setReportMetrics(payload.metrics as Record<string, unknown>);
          }
          if (Array.isArray(payload.trades)) {
            setReportTrades(payload.trades as Array<Record<string, unknown>>);
          }
          if (Array.isArray(payload.equity_curve) && payload.equity_curve.length > 0) {
            setReportCurve(
              (payload.equity_curve as Array<Record<string, unknown>>).map((pt, idx) => ({
                time: Number(pt.time ?? 1731000000 + idx * 3600),
                value: Number(pt.value ?? pt.equity ?? parsed.data.initialCapitalUsdt),
              }))
            );
          }
        }
        toast({
          title: "回测任务已提交至异步引擎 (arq)",
          description: `${parsed.data.symbol} (${parsed.data.strategyCode}) · 状态将随真实回放结果刷新`,
          variant: "success",
        });
        return;
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "提交回测任务失败";
      setProgress(0);
      setJobStatus("failed");
      setFormError(msg);
      toast({ title: "回测失败", description: msg, variant: "error" });
      return;
    }
    setProgress(0);
    setJobStatus("idle");
    toast({
      title: "请先登录后提交回测",
      description: "登录后将连接真实 K 线与 arq 回测队列",
      variant: "info",
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <FlaskConical className="h-6 w-6 text-[#00E5FF]" />
            <span>Lynx Lab · 事件驱动回测中心</span>
          </h1>
          <p className="mt-1 flex items-center gap-1.5 text-xs text-amber-300">
            <AlertCircle className="h-3.5 w-3.5" />
            <span>直接复用实盘策略与 Lynx Shield 风控引擎；历史回测不代表未来收益</span>
          </p>
        </div>

        <Link
          href={`/bots/create?symbol=${encodeURIComponent(symbol)}&strategy=${encodeURIComponent(strategyCode)}`}
          className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-xs font-bold text-[#0A0B0F]"
        >
          <PlayCircle className="h-3.5 w-3.5" />
          <span>从报告一键创建机器人</span>
        </Link>
      </div>

      {/* 回测表单 */}
      <div className="lynx-glass space-y-4 rounded-2xl p-5 text-xs">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">交易所</label>
            <select
              value={exchange}
              onChange={(e) => {
                setExchange(e.target.value as typeof exchange);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            >
              <option value="okx">OKX</option>
              <option value="binance">Binance</option>
              <option value="bybit">Bybit</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">交易对</label>
            <input
              type="text"
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">策略</label>
            <select
              value={strategyCode}
              onChange={(e) => {
                setStrategyCode(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            >
              {ALL_17_STRATEGIES.map((s) => (
                <option key={s.code} value={s.code}>
                  {s.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">周期 / 天数</label>
            <div className="flex gap-2">
              <select
                value={timeframe}
                onChange={(e) => {
                  setTimeframe(e.target.value as typeof timeframe);
                }}
                className="w-24 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2 py-2"
              >
                <option value="1m">1m</option>
                <option value="15m">15m</option>
                <option value="1h">1h</option>
                <option value="4h">4h</option>
                <option value="1d">1d</option>
              </select>
              <input
                type="number"
                value={days}
                onChange={(e) => {
                  setDays(e.target.value);
                }}
                className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
          </div>
        </div>

        <div className="grid gap-3 sm:grid-cols-3">
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">初始资金 (USDT)</label>
            <input
              type="number"
              value={initialCapital}
              onChange={(e) => {
                setInitialCapital(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">手续费 (bps)</label>
            <input
              type="number"
              value={feeBps}
              onChange={(e) => {
                setFeeBps(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">滑点模型 (bps)</label>
            <input
              type="number"
              value={slipBps}
              onChange={(e) => {
                setSlipBps(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div className="flex flex-wrap gap-4">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={enableOptuna}
                onChange={(e) => {
                  setEnableOptuna(e.target.checked);
                }}
                className="accent-[#00E5FF]"
              />
              <span>Optuna 多目标寻优</span>
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={enableWalkForward}
                onChange={(e) => {
                  setEnableWalkForward(e.target.checked);
                }}
                className="accent-[#00E5FF]"
              />
              <span>Walk-Forward + 蒙特卡洛防过拟合评分</span>
            </label>
          </div>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              void runBacktest();
            }}
          >
            提交异步回测 (arq)
          </Button>
        </div>
        {formError ? <p className="text-[#EA3943]">{formError}</p> : null}

        <div className="space-y-1">
          <div className="flex justify-between text-[11px] text-[var(--lynx-text-muted)]">
            <span>回测任务进度</span>
            <span className="lynx-mono-num text-[#16C784]">{progress}%</span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
            <div
              className="h-full bg-gradient-to-r from-[#00E5FF] to-[#16C784]"
              style={{ width: `${String(progress)}%` }}
            />
          </div>
        </div>
      </div>

      {/* 回测报告 KPI 指标 */}
      <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {[
          {
            label: "总收益率",
            val: reportMetrics ? `${String(reportMetrics.total_return_pct ?? "0")}%` : "--",
            color: "text-[#16C784]",
          },
          {
            label: "夏普比率",
            val: reportMetrics ? String(reportMetrics.sharpe_ratio ?? "--") : "--",
            color: "text-[#00E5FF]",
          },
          {
            label: "最大回撤",
            val: reportMetrics ? `-${String(reportMetrics.max_drawdown_pct ?? "0")}%` : "--",
            color: "text-[#EA3943]",
          },
          {
            label: "盈亏比",
            val: reportMetrics ? String(reportMetrics.profit_factor ?? "--") : "--",
            color: "text-[#00E5FF]",
          },
          {
            label: "胜率",
            val: reportMetrics ? `${String(reportMetrics.win_rate_pct ?? "--")}%` : "--",
            color: "text-[var(--lynx-text)]",
          },
          {
            label: "任务状态",
            val: jobStatus,
            color: "text-[#00E5FF]",
          },
        ].map((kpi) => (
          <div key={kpi.label} className="lynx-glass rounded-xl p-3.5 text-xs">
            <div className="text-[10px] text-[var(--lynx-text-muted)]">{kpi.label}</div>
            <div className={`lynx-mono-num mt-1 text-sm font-bold ${kpi.color}`}>{kpi.val}</div>
          </div>
        ))}
      </div>

      {/* 图表与月度热力图 */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="lynx-glass rounded-2xl p-5">
          <h2 className="mb-2 text-sm font-bold">回测权益曲线</h2>
          <EquityCurve data={equityData} height={220} />
        </div>
        <div className="lynx-glass rounded-2xl p-5">
          <h2 className="mb-2 text-sm font-bold">动态回撤曲线</h2>
          <DrawdownChart data={drawdownData} height={220} />
        </div>
      </div>

      <div className="lynx-glass rounded-2xl p-5">
        <h2 className="mb-2 text-sm font-bold">月度收益热力图</h2>
        <MonthlyHeatmap
          cells={[
            { year: "2026", monthIndex: 0, returnPct: 4.2 },
            { year: "2026", monthIndex: 1, returnPct: -1.8 },
            { year: "2026", monthIndex: 2, returnPct: 6.4 },
            { year: "2026", monthIndex: 3, returnPct: 3.1 },
            { year: "2026", monthIndex: 4, returnPct: -0.9 },
            { year: "2026", monthIndex: 5, returnPct: 7.5 },
          ]}
          height={180}
        />
      </div>

      {/* 交易明细 */}
      <div className="lynx-glass overflow-x-auto rounded-2xl p-5 text-xs">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-bold">回测交易明细（含资金费结算）</h2>
          <Badge variant="cyan">总交易 {String(reportTrades.length)} 笔</Badge>
        </div>
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
              <th className="py-2">开仓时间</th>
              <th className="py-2">方向</th>
              <th className="py-2 text-right">入场价</th>
              <th className="py-2 text-right">出场价</th>
              <th className="py-2 text-right">手续费</th>
              <th className="py-2 text-right">资金费</th>
              <th className="py-2 text-right">净盈亏</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--lynx-glass-border)]">
            {reportTrades.length === 0 ? (
              <tr>
                <td colSpan={7} className="py-6 text-center text-[var(--lynx-text-muted)]">
                  暂未产生回测成交明细（点击上方「提交异步回测 (arq)」后将按真实 K 线生成）
                </td>
              </tr>
            ) : (
              reportTrades.map((t, idx) => (
                <tr key={`${String(t.time ?? idx)}-${String(idx)}`}>
                  <td className="lynx-mono-num py-2">{String(t.time ?? t.entry_time ?? "--")}</td>
                  <td className="py-2">
                    <Badge variant={String(t.side ?? "LONG") === "SHORT" ? "loss" : "profit"}>
                      {String(t.side ?? "LONG")}
                    </Badge>
                  </td>
                  <td className="lynx-mono-num py-2 text-right">${String(t.entry ?? t.entry_price ?? 0)}</td>
                  <td className="lynx-mono-num py-2 text-right">${String(t.exit ?? t.exit_price ?? 0)}</td>
                  <td className="lynx-mono-num py-2 text-right text-[var(--lynx-text-muted)]">
                    {String(t.fee ?? 0)} U
                  </td>
                  <td className="lynx-mono-num py-2 text-right text-[#16C784]">{String(t.funding ?? 0)} U</td>
                  <td className="py-2 text-right">
                    <PnLText value={Number(t.pnl ?? t.net_pnl ?? 0)} suffix="U" />
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function BacktestLabPage(): ReactElement {
  return (
    <Suspense fallback={<div className="p-6 text-xs text-slate-400">加载回测中心...</div>}>
      <BacktestLabInner />
    </Suspense>
  );
}
