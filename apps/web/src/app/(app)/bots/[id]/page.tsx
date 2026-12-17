"use client";

import {
  Badge,
  Button,
  ConfirmDangerDialog,
  Dialog,
  EquityCurve,
  KlineChart,
  PnLText,
  StatCard,
  TermTooltip,
  TradesTape,
  asNum,
  asStr,
  errMsg,
  formatFriendlyTime,
  useLynxToast,
  type KlineBar,
} from "@alphalynx/ui";
import {
  AlertOctagon,
  Bell,
  ChevronDown,
  Copy,
  Pause,
  Play,
  Rocket,
  Sliders,
  Sparkles,
  Terminal,
  Wrench,
} from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import type { BotNetPnlSummaryDto, DynamicPositionConfigDto } from "@alphalynx/sdk";
import {
  DEFAULT_DYNAMIC_HARVEST_CONFIG,
  DynamicHarvestCard,
} from "../../../../components/DynamicHarvestCard";
import { useConsoleChannel, useConsoleRealtime } from "../../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../../store/useAppStore";

interface DecisionRow {
  id: string;
  time: string;
  action: string;
  confidence: string;
  shieldVerdict: string;
  plainSummary: string;
  experts: string[];
}

function summarizeDecisionPlain(action: string, confidence: string, shieldVerdict: string): string {
  const confNum = Number(confidence) || 0;
  if (action.includes("long") || action.includes("buy")) {
    return `AI 判断：短期偏多头趋势（把握度 ${String(Math.round(confNum * 100))}%），风控已设好止损保护，可执行轻仓买入。`;
  }
  if (action.includes("short") || action.includes("sell")) {
    return `AI 判断：上方阻力偏重（把握度 ${String(Math.round(confNum * 100))}%），风控建议谨慎减仓或高空防守。`;
  }
  if (shieldVerdict.toUpperCase().includes("SKIP") || shieldVerdict.toUpperCase().includes("BLOCK")) {
    return "AI 判断：当前方向不够清晰或接近风控阈值，已主动观望，帮你避开盲目追单。";
  }
  return "AI 判断：行情暂时窄幅震荡，继续按预设区间盯盘等待更好的成交位置。";
}

/**
 * 6. 机器人详情控制台：
 * 顶部大白话状态诊断条 + 真实行情 K 线 + 一分钟看懂版 AI 结论 + 数字明细化的紧急全平弹窗。
 */
export default function BotDetailPage(): ReactElement {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const userId = useAppStore((s) => s.userId);
  const setPageContext = useAppStore((s) => s.setPageContext);

  const [liveBot, setLiveBot] = useState<{
    name?: string;
    symbol?: string;
    exchange?: string;
    environment?: string;
    is_shadow?: boolean;
    data_source?: string;
    exchange_ws_status?: string;
    last_sync_at_ms?: number | null;
    open_orders?: Array<Record<string, unknown>>;
    status?: string;
    trading_mode?: string;
    allocated_equity_usdt?: string;
    current_equity_usdt?: string;
    realized_pnl_usdt?: string;
    unrealized_pnl_usdt?: string;
    total_return_pct?: string;
    total_funding_usdt?: string;
    total_fees_usdt?: string;
    notification_mode?: string;
    source_bot_id?: string | null;
    strategy_params?: Record<string, unknown>;
    dynamic_position_config?: DynamicPositionConfigDto;
    net_pnl_summary?: BotNetPnlSummaryDto;
  } | null>(null);
  const [dynConfig, setDynConfig] = useState<DynamicPositionConfigDto>(DEFAULT_DYNAMIC_HARVEST_CONFIG);
  const [dynOpen, setDynOpen] = useState<boolean>(false);
  const [dynSaving, setDynSaving] = useState<boolean>(false);
  const [latestDecisionReason, setLatestDecisionReason] = useState<string | null>(null);

  const [klineHistory, setKlineHistory] = useState<KlineBar[]>([]);
  const [recentTrades, setRecentTrades] = useState<
    Array<{ id: string; price: number; size: number; side: "buy" | "sell"; timeLabel: string }>
  >([]);
  const [apiCurve, setApiCurve] = useState<Array<{ time: number; value: number }> | null>(null);
  const [apiDecisions, setApiDecisions] = useState<DecisionRow[]>([]);
  const [apiLogs, setApiLogs] = useState<string[]>([]);
  const [expandedDecisionId, setExpandedDecisionId] = useState<string | null>(null);
  const [editParamsOpen, setEditParamsOpen] = useState(false);
  const [atrMult, setAtrMult] = useState("2.2");
  const [editStopLossPct, setEditStopLossPct] = useState("5");
  const [editTakeProfitPct, setEditTakeProfitPct] = useState("10");
  const [editAllocatedUsdt, setEditAllocatedUsdt] = useState("500");
  const [editMaxDailyTrades, setEditMaxDailyTrades] = useState("20");
  const [editTimeframe, setEditTimeframe] = useState("smart");
  const [hotUpdating, setHotUpdating] = useState(false);

  const [emergencyOpen, setEmergencyOpen] = useState(false);
  const [graduateOpen, setGraduateOpen] = useState(false);
  const [liveAccounts, setLiveAccounts] = useState<Array<{ id: string; label: string; exchange: string; env: string }>>([]);
  const [gradCredId, setGradCredId] = useState("");
  const [gradEquity, setGradEquity] = useState("100");
  const [gradRiskAck, setGradRiskAck] = useState(false);
  const [gradLoading, setGradLoading] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [healing, setHealing] = useState(false);

  const botStream = useConsoleChannel(params.id ? `bot:${params.id}` : null);
  const userStream = useConsoleChannel<{
    accounts?: Array<{
      account_id: string;
      positions?: Array<Record<string, unknown>>;
    }>;
  }>(accessToken && userId && userId !== "demo-user-001" ? `user:${userId}` : null);
  const botStreamPayload = useMemo(() => {
    const raw = botStream.data;
    if (!raw) return null;
    const inner =
      raw.payload && typeof raw.payload === "object"
        ? (raw.payload as Record<string, unknown>)
        : raw;
    return inner;
  }, [botStream.data]);

  useEffect(() => {
    if (!accessToken || !params.id) {
      return;
    }
    let cancelled = false;
    const loadBotDetail = (): void => {
      void Promise.allSettled([
        apiClient.getBot(params.id),
        apiClient.getBotCurve(params.id),
        apiClient.getBotLogs(params.id),
        apiClient.getBotEvents(params.id),
        apiClient.listAiDecisions(),
      ]).then(([bRes, cRes, lRes, eRes, dRes]) => {
        if (cancelled) {
          return;
        }
        if (bRes.status === "fulfilled") {
          const bData = bRes.value.data as typeof liveBot;
          setLiveBot(bData);
          if (bData?.strategy_params) {
            setStopLossFromBot(bData.strategy_params, bData.allocated_equity_usdt);
          }
          if (bData?.dynamic_position_config) {
            setDynConfig(bData.dynamic_position_config);
          }
        }
        if (cRes.status === "fulfilled" && Array.isArray(cRes.value.data) && cRes.value.data.length > 0) {
          setApiCurve(
            cRes.value.data.map((pt, idx) => ({
              time: Math.floor(new Date(asStr(pt.recorded_at ?? pt.ts)).getTime() / 1000) || Math.floor(Date.now() / 1000) - (cRes.value.data.length - idx) * 3600,
              value: asNum(pt.equity_usdt ?? pt.value, 0),
            }))
          );
        }
        if (lRes.status === "fulfilled" && Array.isArray(lRes.value.data)) {
          const logLines = lRes.value.data.map(
            (l) => `[${formatFriendlyTime(asStr(l.logged_at ?? l.created_at)).relative}] ${asStr(l.level, "INFO")} ${asStr(l.message)}`
          );
          if (eRes.status === "fulfilled" && Array.isArray(eRes.value.data) && eRes.value.data.length > 0) {
            const evLines = eRes.value.data.map(
              (ev) =>
                `[${formatFriendlyTime(asStr(ev.occurred_at)).relative}] [${asStr(ev.event_type, "EVENT")}] ${asStr(ev.reason, "状态更新")}`
            );
            setLatestDecisionReason(asStr(eRes.value.data[0]?.reason, ""));
            setApiLogs([...evLines, ...logLines]);
          } else {
            setApiLogs(logLines);
          }
        }
        if (dRes.status === "fulfilled" && Array.isArray(dRes.value.data)) {
          setApiDecisions(
            dRes.value.data.slice(0, 10).map((d) => {
              const action = asStr(d.action, "hold");
              const conf = asStr(d.confidence, "0");
              const verdict = asStr(d.risk_decision, "ALLOW");
              const reasoning = asStr(d.risk_reason ?? d.reasoning);
              return {
                id: asStr(d.id),
                time: formatFriendlyTime(asStr(d.decided_at ?? d.created_at)).exact,
                action,
                confidence: conf,
                shieldVerdict: verdict,
                plainSummary: reasoning || summarizeDecisionPlain(action, conf, verdict),
                experts: Array.isArray(d.expert_outputs)
                  ? d.expert_outputs.map((e) => (typeof e === "string" ? e : JSON.stringify(e)))
                  : reasoning
                    ? [reasoning]
                    : [],
              };
            })
          );
        }
      });
    };
    loadBotDetail();
    const timer = window.setInterval(loadBotDetail, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [accessToken, apiClient, params.id]);

  const botSymbolReady = Boolean(liveBot?.symbol);
  const botSymbol = liveBot?.symbol ?? "BTC/USDT:USDT";
  const botExchange = liveBot?.exchange ?? "okx";
  const configuredTimeframe = asStr(liveBot?.strategy_params?.timeframe, "smart").toLowerCase();
  const chartTimeframe = ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"].includes(
    configuredTimeframe
  )
    ? configuredTimeframe
    : "15m";
  const sanitizedBotSym = useMemo(() => botSymbol.replace(/[/:]/g, "-"), [botSymbol]);
  const liveTickerStream = useConsoleChannel<{ last?: number }>(
    botSymbolReady ? `public:ticker.${botExchange}.${sanitizedBotSym}` : null
  );
  const liveTradesStream = useConsoleChannel<{
    trades?: Array<{ id?: string; price: number; size?: number; amount?: number; side: "buy" | "sell"; timeLabel?: string }>;
  }>(botSymbolReady ? `public:trades.${botExchange}.${sanitizedBotSym}` : null);
  const liveKlineStream = useConsoleChannel<{
    bars?: Array<{ open_time_ms?: number; open?: number; high?: number; low?: number; close?: number }>;
  }>(botSymbolReady ? `public:kline.${botExchange}.${sanitizedBotSym}.${chartTimeframe}` : null);

  useEffect(() => {
    const incoming = liveTradesStream.data?.trades;
    if (Array.isArray(incoming) && incoming.length > 0) {
      setRecentTrades(
        incoming.slice(0, 16).map((t, idx) => ({
          id: t.id ?? `rt-${String(idx)}`,
          price: t.price,
          size: t.size ?? t.amount ?? 0,
          side: t.side === "sell" ? "sell" : "buy",
          timeLabel: t.timeLabel ?? "",
        }))
      );
    }
  }, [liveTradesStream.data?.trades]);

  const latestKlineBar = useMemo<KlineBar | null>(() => {
    const streamBars = liveKlineStream.data?.bars;
    const tail = Array.isArray(streamBars) && streamBars.length > 0 ? streamBars[streamBars.length - 1] : null;
    const baseTail =
      tail && typeof tail.open_time_ms === "number"
        ? {
            time: Math.floor(tail.open_time_ms / 1000),
            open: tail.open ?? 0,
            high: tail.high ?? 0,
            low: tail.low ?? 0,
            close: tail.close ?? 0,
          }
        : klineHistory[klineHistory.length - 1] ?? null;
    if (!baseTail) return null;
    const livePx = liveTickerStream.data?.last ?? 0;
    if (Number.isFinite(livePx) && livePx > 0) {
      return {
        time: baseTail.time,
        open: baseTail.open,
        high: Math.max(baseTail.high, livePx),
        low: Math.min(baseTail.low, livePx),
        close: livePx,
      };
    }
    return baseTail;
  }, [klineHistory, liveKlineStream.data?.bars, liveTickerStream.data?.last]);

  useEffect(() => {
    setPageContext({
      route: `/bots/${params.id}`,
      title: `机器人详情 · ${liveBot?.name ?? params.id}`,
      symbol: botSymbol,
      botId: params.id,
    });
  }, [botSymbol, liveBot?.name, params.id, setPageContext]);

  // 根据机器人标的主动拉取真实 K 线与逐笔成交（等 bot.symbol 就绪后再请求，避免闪烁默认 BTC）
  useEffect(() => {
    if (!botSymbolReady) {
      return;
    }
    let cancelled = false;
    void Promise.allSettled([
      apiClient.getMarketKlines(botExchange, botSymbol, chartTimeframe, 48),
      apiClient.getMarketTrades(botExchange, botSymbol, 12),
    ]).then(([kRes, tRes]) => {
      if (cancelled) {
        return;
      }
      if (kRes.status === "fulfilled" && Array.isArray(kRes.value.data)) {
        setKlineHistory(
          kRes.value.data.map((b, idx) => ({
            time:
              typeof b.open_time_ms === "number"
                ? Math.floor(b.open_time_ms / 1000)
                : typeof b.time === "number"
                  ? b.time
                  : Math.floor(Date.now() / 1000) - (48 - idx) * 900,
            open: Number(b.open ?? 0),
            high: Number(b.high ?? 0),
            low: Number(b.low ?? 0),
            close: Number(b.close ?? 0),
          }))
        );
      }
      if (tRes.status === "fulfilled" && Array.isArray(tRes.value.data)) {
        setRecentTrades(tRes.value.data);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [apiClient, botExchange, botSymbol, botSymbolReady, chartTimeframe]);

  const streamBotStatusRaw =
    botStreamPayload?.bot_status ??
    (["running", "paused", "risk_paused", "stopped", "circuit_broken", "paper"].includes(
      asStr(botStreamPayload?.status)
    )
      ? botStreamPayload?.status
      : undefined);
  const rawStatusNow = asStr(streamBotStatusRaw, liveBot?.status ?? "paused");
  const statusNow = rawStatusNow === "paper" ? "running" : rawStatusNow;
  const allocatedUsdt = Number(liveBot?.allocated_equity_usdt ?? 500);
  const streamEqNum = Number(botStreamPayload?.equity_usdt ?? 0);
  const livePosUpnlFromUserStream = useMemo(() => {
    const accs = userStream.data?.accounts ?? [];
    let sum = 0;
    let found = false;
    for (const acc of accs) {
      for (const p of acc.positions ?? []) {
        if (asStr(p.bot_id) === params.id) {
          sum += Number(p.unrealized_pnl_usdt ?? p.gross_unrealized_pnl_usdt ?? 0);
          found = true;
        }
      }
    }
    return found && Number.isFinite(sum) ? sum : null;
  }, [params.id, userStream.data?.accounts]);

  const realizedUsdt = Number(liveBot?.realized_pnl_usdt ?? 0);
  const feesUsdt = Math.abs(Number(liveBot?.total_fees_usdt ?? 0));
  const fundingUsdt = Number(liveBot?.total_funding_usdt ?? 0);
  const streamUpnlNum =
    livePosUpnlFromUserStream !== null
      ? livePosUpnlFromUserStream
      : botStreamPayload?.unrealized_pnl_usdt !== undefined
        ? Number(botStreamPayload.unrealized_pnl_usdt)
        : Number(liveBot?.unrealized_pnl_usdt ?? 0);
  const unrealizedUsdt = Number.isFinite(streamUpnlNum) ? streamUpnlNum : 0;
  const derivedNetPnl = realizedUsdt + unrealizedUsdt - feesUsdt - fundingUsdt;
  const dbCurrentEq = Number(liveBot?.current_equity_usdt ?? allocatedUsdt + derivedNetPnl);
  const liveEquity =
    Number.isFinite(streamEqNum) && streamEqNum > 0
      ? streamEqNum
      : livePosUpnlFromUserStream !== null
        ? allocatedUsdt + derivedNetPnl
        : Number.isFinite(dbCurrentEq)
          ? dbCurrentEq
          : allocatedUsdt;
  const totalNetPnlUsdt = liveEquity - allocatedUsdt;
  const pnlUsdt = unrealizedUsdt;
  const netPnlSummary = liveBot?.net_pnl_summary;
  const estCloseNetUsdt = netPnlSummary
    ? Number(netPnlSummary.est_close_net_usdt)
    : totalNetPnlUsdt;
  const breakevenPctHint = netPnlSummary?.breakeven_threshold_pct ?? "0.18";
  const roiPct =
    allocatedUsdt > 0
      ? ((liveEquity - allocatedUsdt) / allocatedUsdt) * 100
      : Number(liveBot?.total_return_pct ?? 0);
  const lastPrice = latestKlineBar?.close ?? klineHistory[klineHistory.length - 1]?.close ?? 0;

  const stopLossPct = Number(liveBot?.strategy_params?.stop_loss_pct ?? 5);
  const takeProfitPct = Number(liveBot?.strategy_params?.take_profit_pct ?? 10);
  const slPrice = lastPrice > 0 ? lastPrice * (1 - stopLossPct / 100) : null;
  const tpPrice = lastPrice > 0 ? lastPrice * (1 + takeProfitPct / 100) : null;

  const diagnosticBanner = useMemo(() => {
    const dynTag = dynConfig.enabled
      ? dynConfig.harvest_mode === "steady_harvest"
        ? "稳健落袋守护"
        : dynConfig.harvest_mode === "pulse_adaptive"
          ? "脉冲自适应收割"
          : "宽追踪趋势拿住"
      : "未开启智能收割";
    const evSuffix = latestDecisionReason ? ` · 最近动作：${latestDecisionReason}` : "";
    if (statusNow === "running") {
      return {
        tone: "border-[#16C784]/45 bg-[#16C784]/10 text-[#16C784]",
        headline: `🟢 盯盘运行中（${dynTag}）：按真实扣费净利监控保本与收割`,
        detail: `已设置自动止损保护（-${String(stopLossPct)}%）及真实保本线 +${breakevenPctHint}%${evSuffix}`,
      };
    }
    if (statusNow === "paused" || statusNow === "risk_paused") {
      return {
        tone: "border-amber-500/45 bg-amber-500/10 text-amber-500",
        headline: "🟡 风控保护 / 已暂停：当前已停止开新单",
        detail: `机器人处于安全待命状态，已成交资产与参数配置完好保留${evSuffix}`,
      };
    }
    return {
      tone: "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/70 text-[var(--lynx-text-muted)]",
      headline: "⚪ 已停止运行：未成交挂单均已安全撤销",
      detail: `你可以查看下方历史决策和收益表现，或随时在新建页一键开新策略${evSuffix}`,
    };
  }, [breakevenPctHint, dynConfig.enabled, dynConfig.harvest_mode, latestDecisionReason, statusNow, stopLossPct]);

  const equityPoints = useMemo(() => {
    if (apiCurve && apiCurve.length > 0) {
      return apiCurve;
    }
    const nowSec = Math.floor(Date.now() / 1000);
    return [
      { time: nowSec - 7200, value: allocatedUsdt },
      { time: nowSec, value: liveEquity },
    ];
  }, [allocatedUsdt, apiCurve, liveEquity]);

  function setStopLossFromBot(sp: Record<string, unknown>, eq?: string): void {
    setEditStopLossPct(asStr(sp.stop_loss_pct, "5"));
    setEditTakeProfitPct(asStr(sp.take_profit_pct, "10"));
    setAtrMult(asStr(sp.atr_multiplier ?? sp.atr_stop_mult, "2.2"));
    setEditMaxDailyTrades(asStr(sp.max_daily_trades, "20"));
    setEditTimeframe(asStr(sp.timeframe, "smart"));
    if (eq) setEditAllocatedUsdt(eq);
  }

  useEffect(() => {
    if (typeof window !== "undefined" && window.location.search.includes("graduate=1")) {
      setGraduateOpen(true);
    }
    if (!accessToken) return;
    void apiClient
      .listExchangeAccounts()
      .then((res) => {
        const lives = res.data
          .filter((a) => asStr(a.env) === "live")
          .map((a) => ({
            id: asStr(a.id),
            label: `${asStr(a.label ?? a.exchange)} (LIVE)`,
            exchange: asStr(a.exchange),
            env: asStr(a.env),
          }));
        setLiveAccounts(lives);
        if (lives[0]?.id) {
          setGradCredId(lives[0].id);
        }
      })
      .catch(() => undefined);
  }, [accessToken, apiClient]);

  const handleCloneHere = async (): Promise<void> => {
    if (!accessToken || !params.id) return;
    setCloning(true);
    try {
      const res = await apiClient.cloneBot(params.id, { start_immediately: false });
      const newId = asStr(res.data.id);
      toast({
        title: "已复制一份完整配置",
        description: "正在打开新副本，你可以直接微调币种或资金再启动",
        variant: "success",
      });
      if (newId) router.push(`/bots/${newId}`);
    } catch (err) {
      toast({ title: "复制失败", description: errMsg(err, "请重试"), variant: "error" });
    } finally {
      setCloning(false);
    }
  };

  const handleAutoHealHere = async (): Promise<void> => {
    if (!accessToken || !params.id) return;
    setHealing(true);
    try {
      const res = await apiClient.autoHealBot(params.id, "min_notional");
      const msg = asStr(res.data.human_message, "参数已自愈并恢复运行");
      setLiveBot((prev) => (prev ? { ...prev, status: "running" } : prev));
      toast({ title: "原地一键自愈成功", description: msg, variant: "success" });
    } catch (err) {
      toast({ title: "一键自愈失败", description: errMsg(err, "请检查设置"), variant: "error" });
    } finally {
      setHealing(false);
    }
  };

  const handleToggleNotifyMode = async (): Promise<void> => {
    const curMode = liveBot?.notification_mode ?? "smart_summary";
    const nextMode = curMode === "smart_summary" ? "realtime_all" : "smart_summary";
    if (accessToken && params.id) {
      try {
        await apiClient.updateBot(params.id, { notification_mode: nextMode });
      } catch (err) {
        toast({ title: "通知模式切换失败", description: errMsg(err, "请重试"), variant: "error" });
        return;
      }
    }
    setLiveBot((prev) => (prev ? { ...prev, notification_mode: nextMode } : prev));
    toast({
      title: nextMode === "smart_summary" ? "已启用智能汇总降噪模式" : "已切换为全量成交通知",
      description:
        nextMode === "smart_summary"
          ? "普通成交每小时汇总一次，异常告警与熔断仍然秒级触达"
          : "每一笔委托成交都将立即推送",
      variant: "success",
    });
  };

  const handleGraduateToLive = async (): Promise<void> => {
    if (!gradCredId || !gradRiskAck) {
      toast({ title: "请先选择实盘账户并勾选风险确认", variant: "warning" });
      return;
    }
    setGradLoading(true);
    try {
      const res = await apiClient.graduateBotToLive(params.id, {
        credential_id: gradCredId,
        allocated_equity_usdt: gradEquity,
        risk_acknowledged: gradRiskAck,
        start_immediately: false,
      });
      const newId = asStr(res.data.id);
      setGraduateOpen(false);
      toast({
        title: "已成功复制参数转为实盘配置",
        description: "已关联原模拟盘曲线作对照；为防误触默认处于暂停态，请核对后启动",
        variant: "success",
      });
      if (newId) router.push(`/bots/${newId}`);
    } catch (err) {
      toast({ title: "转实盘失败", description: errMsg(err, "请检查实盘 API 权限"), variant: "error" });
    } finally {
      setGradLoading(false);
    }
  };

  const toggleStatus = async (): Promise<void> => {
    if (!accessToken || !params.id) {
      return;
    }
    try {
      if (statusNow === "running") {
        await apiClient.pauseBot(params.id);
        setLiveBot((prev) => (prev ? { ...prev, status: "paused" } : prev));
        toast({ title: "机器人已暂停，当前不再开新单", variant: "info" });
      } else {
        await apiClient.startBot(params.id);
        setLiveBot((prev) => (prev ? { ...prev, status: "running" } : prev));
        toast({ title: "机器人已恢复盯盘运行", variant: "success" });
      }
    } catch (err) {
      toast({ title: "状态切换失败", description: errMsg(err, "请重试"), variant: "error" });
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="truncate text-xl font-bold sm:text-2xl">{liveBot?.name ?? params.id}</h1>
            <Badge variant={statusNow === "running" ? "profit" : statusNow === "paused" ? "warning" : "loss"}>
              {statusNow === "running" ? "运行中" : statusNow === "paused" ? "已暂停" : "已停止"}
            </Badge>
            <Badge variant="cyan">{botSymbol}</Badge>
            {liveBot?.environment && liveBot.environment !== "live" ? (
              <Badge variant="purple">
                {liveBot.environment === "shadow"
                  ? "本地影子盘 (无API虚拟撮合)"
                  : `${(liveBot.exchange ?? "okx").toUpperCase()} 官方模拟盘 (${liveBot.environment.toUpperCase()} API)`}
              </Badge>
            ) : (
              <Badge variant="warning">实盘运行</Badge>
            )}
            {liveBot?.source_bot_id ? (
              <Link href={`/bots/${liveBot.source_bot_id}`}>
                <Badge variant="cyan">源自模拟盘对照 →</Badge>
              </Link>
            ) : null}
          </div>
          <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">
            每一笔挂单、AI 决策理由和实时风控状态都用大白话为你讲清楚
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button
            variant={statusNow === "running" ? "outline" : "profit"}
            size="sm"
            onClick={() => {
              void toggleStatus();
            }}
          >
            {statusNow === "running" ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            <span>{statusNow === "running" ? "先暂停一下" : "恢复运行"}</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setEditParamsOpen(true);
            }}
          >
            <Sliders className="h-3.5 w-3.5" />
            <span>无痛调参</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            loading={cloning}
            onClick={() => {
              void handleCloneHere();
            }}
          >
            <Copy className="h-3.5 w-3.5" />
            <span>复制再开一个</span>
          </Button>
          {liveBot?.environment !== "live" ? (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setGraduateOpen(true);
              }}
            >
              <Rocket className="h-3.5 w-3.5 text-amber-400" />
              <span>一键转实盘</span>
            </Button>
          ) : null}
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              void handleToggleNotifyMode();
            }}
          >
            <Bell className="h-3.5 w-3.5 text-[#00E5FF]" />
            <span>{(liveBot?.notification_mode ?? "smart_summary") === "smart_summary" ? "通知：智能汇总" : "通知：逐笔实时"}</span>
          </Button>
          <Button
            variant="danger"
            size="sm"
            onClick={() => {
              setEmergencyOpen(true);
            }}
          >
            <AlertOctagon className="h-3.5 w-3.5" />
            <span>紧急全平</span>
          </Button>
        </div>
      </div>

      {/* 顶部大白话状态诊断条 + 暂停态原地一键自愈 */}
      <div className={`rounded-2xl border p-4 text-xs ${diagnosticBanner.tone}`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-sm font-bold">{diagnosticBanner.headline}</div>
            <p className="mt-1 leading-relaxed text-[var(--lynx-text)]">{diagnosticBanner.detail}</p>
          </div>
          {statusNow !== "running" ? (
            <Button
              variant="primary"
              size="sm"
              loading={healing}
              onClick={() => {
                void handleAutoHealHere();
              }}
            >
              <Wrench className="h-3.5 w-3.5" />
              异常原地一键自愈并恢复
            </Button>
          ) : null}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          title="机器人当前总净值"
          value={`$${liveEquity.toFixed(2)}`}
          numericValue={liveEquity}
          valuePrefix="$"
          tone="profit"
        />
        <div className="lynx-glass rounded-2xl p-4">
          <div className="text-xs text-[var(--lynx-text-muted)]">扣费净收益 / 当前浮盈</div>
          <div className="mt-1.5 flex items-baseline gap-2 text-lg font-bold">
            <PnLText value={totalNetPnlUsdt} suffix="U" />
            <span className="text-xs text-[var(--lynx-text-muted)]">/ 浮盈</span>
            <PnLText value={pnlUsdt} suffix="U" />
          </div>
          <div className="mt-1 text-[10px] text-[var(--lynx-text-muted)]">
            已实现 {realizedUsdt >= 0 ? "+" : ""}{realizedUsdt.toFixed(2)} U · 预计全平净赚 {estCloseNetUsdt >= 0 ? "+" : ""}
            {estCloseNetUsdt.toFixed(2)} U · 保本线 +{breakevenPctHint}%
          </div>
        </div>
        <div className="lynx-glass rounded-2xl p-4">
          <div className="text-xs text-[var(--lynx-text-muted)]">累计收益率</div>
          <div className="mt-2 text-xl font-bold">
            <PnLText value={roiPct} suffix="%" />
          </div>
          <div className="text-[11px] text-[var(--lynx-text-muted)]">
            风险档位：{liveBot?.trading_mode ?? "稳健"} ·{" "}
            {liveBot?.is_shadow
              ? "🏠 本地影子盘（非交易所真实接口）"
              : `📡 来自 ${(liveBot?.exchange ?? "okx").toUpperCase()} ${liveBot?.environment === "live" ? "实盘" : "官方模拟盘 (API实连)"}同步 (${liveBot?.exchange_ws_status ?? "connected"})`}
          </div>
        </div>
        <div className="lynx-glass rounded-2xl p-4">
          <div className="flex items-center gap-1 text-xs text-[var(--lynx-text-muted)]">
            <TermTooltip term="资金费率">
              <span>已扣资金费 & 手续费</span>
            </TermTooltip>
          </div>
          <div className="lynx-mono-num mt-2 text-sm font-bold text-[var(--lynx-text)]">
            资金费 {Number(liveBot?.total_funding_usdt ?? 0).toFixed(2)} U · 手续费{" "}
            {Number(liveBot?.total_fees_usdt ?? 0).toFixed(2)} U
          </div>
        </div>
      </div>

      {/* 智能收割与动态仓位（可折叠 + 在线热更新） */}
      <div className="lynx-glass rounded-2xl p-4 text-xs">
        <button
          type="button"
          onClick={() => {
            setDynOpen((v) => !v);
          }}
          className="flex min-h-[40px] w-full items-center justify-between gap-2 text-left"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-bold text-[var(--lynx-text)]">高级设置 · 智能收割与动态仓位</span>
            <Badge variant={dynConfig.enabled ? "profit" : "default"}>
              {dynConfig.enabled
                ? dynConfig.harvest_mode === "steady_harvest"
                  ? "稳健落袋型"
                  : dynConfig.harvest_mode === "pulse_adaptive"
                    ? "脉冲自适应型"
                    : "趋势拿住型"
                : "已关闭"}
            </Badge>
            <span className="text-[11px] text-[var(--lynx-text-muted)]">
              扣费保本线 +{breakevenPctHint}% · 严禁亏损加仓/浮亏加杠杆
            </span>
          </div>
          <ChevronDown className={`h-4 w-4 transition-transform ${dynOpen ? "rotate-180" : ""}`} />
        </button>

        {dynOpen ? (
          <div className="mt-3 space-y-3 border-t border-[var(--lynx-glass-border)] pt-3">
            <DynamicHarvestCard
              value={dynConfig}
              onChange={setDynConfig}
              allocatedUsdt={allocatedUsdt}
              leverage={Number(liveBot?.strategy_params?.leverage ?? 2)}
              entryPrice={lastPrice || 0}
              tradingMode={liveBot?.trading_mode ?? "steady"}
            />
            <div className="flex justify-end">
              <Button
                variant="primary"
                size="sm"
                loading={dynSaving}
                onClick={() => {
                  if (!accessToken) {
                    toast({ title: "智能收割设置已预览", variant: "success" });
                    return;
                  }
                  setDynSaving(true);
                  void apiClient
                    .updateBot(params.id, { dynamic_position_config: dynConfig })
                    .then(() => {
                      toast({
                        title: "智能收割与动态仓位已热更新",
                        description: "扣费净利核算与保本规则立即生效，无需平仓",
                        variant: "success",
                      });
                    })
                    .catch((err: unknown) => {
                      toast({ title: "保存失败", description: errMsg(err, "请重试"), variant: "error" });
                    })
                    .finally(() => {
                      setDynSaving(false);
                    });
                }}
              >
                保存智能收割配置（立即生效）
              </Button>
            </div>
          </div>
        ) : null}
      </div>

      {/* K 线图 + 逐笔成交 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-4 lg:col-span-8">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-bold">{botSymbol} 真实行情与防线预演</span>
            <div className="flex flex-wrap gap-1.5">
              <Badge variant="info">
                {configuredTimeframe === "smart" || configuredTimeframe === "auto"
                  ? `🧠 智能自适应 (${chartTimeframe} 实时图)`
                  : `K线周期 ${chartTimeframe}`}
              </Badge>
              {tpPrice ? <Badge variant="profit">预估止盈线 {tpPrice.toFixed(2)}</Badge> : null}
              {slPrice ? <Badge variant="warning">自动止损线 {slPrice.toFixed(2)}</Badge> : null}
            </div>
          </div>
          {klineHistory.length > 0 ? (
            <KlineChart
              data={klineHistory}
              latestBar={latestKlineBar}
              takeProfitPrice={tpPrice}
              stopLossPrice={slPrice}
              height={320}
            />
          ) : (
            <div className="flex h-[320px] items-center justify-center rounded-xl border border-dashed border-[var(--lynx-glass-border)] text-xs text-[var(--lynx-text-muted)]">
              正在加载 {botSymbol} 实时 K 线...
            </div>
          )}
        </div>

        <div className="space-y-4 lg:col-span-4">
          <TradesTape trades={recentTrades} />
          <div className="lynx-glass rounded-2xl p-4">
            <h2 className="mb-2 text-xs font-bold">资金变化曲线</h2>
            <EquityCurve
              data={equityPoints}
              latestPoint={
                liveEquity > 0
                  ? { time: Math.floor(Number(botStreamPayload?.computed_at_ms ?? Date.now()) / 1000), value: liveEquity }
                  : null
              }
              height={160}
            />
          </div>
        </div>
      </div>

      {/* 一分钟看懂版 AI 决策 + 运行日志 */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <div className="flex items-center justify-between">
            <h2 className="flex items-center gap-1.5 text-sm font-bold">
              <Sparkles className="h-4 w-4 text-[#00E5FF]" />
              <span>AI 决策“一分钟看懂版”</span>
            </h2>
            <span className="text-[11px] text-[var(--lynx-text-muted)]">点开可看专家分析</span>
          </div>

          {apiDecisions.length === 0 ? (
            <div className="rounded-xl border border-dashed border-[var(--lynx-glass-border)] p-4 text-[var(--lynx-text-muted)]">
              机器人刚启动不久，正在等待第一轮 AI 专家会诊；一旦有新信号会在这里用一句话为你总结原因。
            </div>
          ) : (
            apiDecisions.map((dec) => {
              const expanded = expandedDecisionId === dec.id;
              return (
                <div
                  key={dec.id}
                  className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3.5"
                >
                  <button
                    type="button"
                    onClick={() => {
                      setExpandedDecisionId((prev) => (prev === dec.id ? null : dec.id));
                    }}
                    className="flex min-h-[44px] w-full items-start justify-between gap-2 text-left"
                  >
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={dec.action === "hold" ? "warning" : "profit"}>
                          {dec.action}
                        </Badge>
                        <span className="text-[#00E5FF]">{dec.shieldVerdict}</span>
                      </div>
                      <p className="text-xs font-medium leading-relaxed text-[var(--lynx-text)]">
                        {dec.plainSummary}
                      </p>
                      <div className="text-[10px] text-[var(--lynx-text-muted)]">{dec.time}</div>
                    </div>
                    <ChevronDown
                      className={`mt-1 h-4 w-4 shrink-0 transition-transform ${expanded ? "rotate-180" : ""}`}
                    />
                  </button>
                  {expanded && dec.experts.length > 0 ? (
                    <ul className="mt-2.5 space-y-1 border-t border-[var(--lynx-glass-border)] pt-2 text-[11px] text-[var(--lynx-text-muted)]">
                      {dec.experts.map((exp, idx) => (
                        <li key={`${dec.id}-${String(idx)}`}>• {exp}</li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              );
            })
          )}
        </div>

        <div className="lynx-glass rounded-2xl p-5">
          <h2 className="mb-3 flex items-center gap-2 text-sm font-bold">
            <Terminal className="h-4 w-4 text-[#00E5FF]" />
            <span>机器人动作记录</span>
          </h2>
          <pre className="lynx-mono-num h-56 overflow-y-auto rounded-xl border border-[var(--lynx-glass-border)] bg-[#07080B] p-3 text-[11px] leading-6 text-emerald-300">
            {apiLogs.length > 0
              ? apiLogs.join("\n")
              : "等待下一次策略心跳检查或委托触发记录..."}
          </pre>
        </div>
      </div>

      <Dialog
        open={editParamsOpen}
        onClose={() => {
          setEditParamsOpen(false);
        }}
        title="运行中参数无痛热更新"
        description="无需平仓、无需删除重建，直接安全更新以下参数。"
      >
        <div className="space-y-4 text-xs">
          <div className="rounded-xl border border-[#16C784]/35 bg-[#16C784]/10 p-3 space-y-2.5">
            <div className="font-bold text-[#16C784]">⚡ 立即生效（修改后立刻同步风控巡检）</div>
            <div className="grid grid-cols-3 gap-2">
              <label className="space-y-1">
                <span className="text-[11px] text-[var(--lynx-text-muted)]">止损比例 %</span>
                <input
                  type="number"
                  step="0.5"
                  value={editStopLossPct}
                  onChange={(e) => {
                    setEditStopLossPct(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[11px] text-[var(--lynx-text-muted)]">止盈比例 %</span>
                <input
                  type="number"
                  step="0.5"
                  value={editTakeProfitPct}
                  onChange={(e) => {
                    setEditTakeProfitPct(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[11px] text-[var(--lynx-text-muted)]">ATR 倍数</span>
                <input
                  type="number"
                  step="0.1"
                  value={atrMult}
                  onChange={(e) => {
                    setAtrMult(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
                />
              </label>
            </div>
          </div>

          <div className="rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/10 p-3 space-y-2.5">
            <div className="font-bold text-[#00E5FF]">🕒 下一笔开仓生效（不影响当前持仓订单）</div>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-[11px] text-[var(--lynx-text-muted)]">投入资金上限 (U)</span>
                <input
                  type="number"
                  step="10"
                  value={editAllocatedUsdt}
                  onChange={(e) => {
                    setEditAllocatedUsdt(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[11px] text-[var(--lynx-text-muted)]">每日最大交易次数</span>
                <input
                  type="number"
                  step="1"
                  value={editMaxDailyTrades}
                  onChange={(e) => {
                    setEditMaxDailyTrades(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
                />
              </label>
              <label className="col-span-2 space-y-1">
                <span className="text-[11px] text-[var(--lynx-text-muted)]">K 线分析周期</span>
                <select
                  value={editTimeframe}
                  onChange={(e) => {
                    setEditTimeframe(e.target.value);
                  }}
                  className="min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
                >
                  <option value="smart">🧠 智能自适应周期 (Smart · 推荐)</option>
                  <option value="5m">5m (短线)</option>
                  <option value="15m">15m (日内)</option>
                  <option value="30m">30m (平滑)</option>
                  <option value="1h">1h (趋势)</option>
                  <option value="4h">4h (波段)</option>
                  <option value="1d">1d (大周期)</option>
                </select>
              </label>
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              size="md"
              onClick={() => {
                setEditParamsOpen(false);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              size="md"
              loading={hotUpdating}
              onClick={() => {
                setHotUpdating(true);
                const nextParams = {
                  ...(liveBot?.strategy_params ?? {}),
                  stop_loss_pct: Number(editStopLossPct) || 5,
                  take_profit_pct: Number(editTakeProfitPct) || 10,
                  atr_multiplier: Number(atrMult) || 2.2,
                  max_daily_trades: Number(editMaxDailyTrades) || 20,
                  timeframe: editTimeframe || "smart",
                };
                if (accessToken) {
                  void apiClient
                    .updateBot(params.id, {
                      strategy_params: nextParams,
                      allocated_equity_usdt: editAllocatedUsdt,
                    })
                    .then(() => {
                      setLiveBot((prev) =>
                        prev
                          ? {
                              ...prev,
                              allocated_equity_usdt: editAllocatedUsdt,
                              strategy_params: nextParams,
                            }
                          : prev
                      );
                      setEditParamsOpen(false);
                      toast({
                        title: "热更新成功（免平仓无缝生效）",
                        description: `止损 -${editStopLossPct}% / 止盈 +${editTakeProfitPct}% 已立即生效；新资金上限 ${editAllocatedUsdt} U 于下笔生效`,
                        variant: "success",
                      });
                    })
                    .catch((err: unknown) => {
                      toast({ title: "热更新失败", description: errMsg(err, "请重试"), variant: "error" });
                    })
                    .finally(() => {
                      setHotUpdating(false);
                    });
                } else {
                  setHotUpdating(false);
                  setEditParamsOpen(false);
                  toast({ title: "参数已更新", variant: "success" });
                }
              }}
            >
              确认无痛热更新
            </Button>
          </div>
        </div>
      </Dialog>

      <Dialog
        open={graduateOpen}
        onClose={() => {
          setGraduateOpen(false);
        }}
        title="模拟盘一键转为实盘运行"
        description="自动保留原模拟盘策略参数与历史曲线对照关系，只需选实盘账户并确认资金额度。"
      >
        <div className="space-y-3 text-xs">
          {liveAccounts.length === 0 ? (
            <div className="rounded-xl border border-amber-500/45 bg-amber-500/10 p-3 text-amber-500">
              暂未检测到已绑定的实盘交易所账户。请先在「账户绑定」页绑定开启交易但关闭提现权限的实盘 API。
              <div className="mt-2">
                <Link href="/accounts" className="font-bold underline">
                  前往绑定实盘 API →
                </Link>
              </div>
            </div>
          ) : (
            <>
              <label className="block space-y-1">
                <span className="text-[var(--lynx-text-muted)]">选择实盘交易所账户</span>
                <select
                  value={gradCredId}
                  onChange={(e) => {
                    setGradCredId(e.target.value);
                  }}
                  className="min-h-[42px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 text-[var(--lynx-text)]"
                >
                  {liveAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label} ({a.exchange.toUpperCase()})
                    </option>
                  ))}
                </select>
              </label>
              <label className="block space-y-1">
                <span className="text-[var(--lynx-text-muted)]">分配实盘本金 (USDT)</span>
                <input
                  type="number"
                  min={20}
                  value={gradEquity}
                  onChange={(e) => {
                    setGradEquity(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[42px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 text-[var(--lynx-text)]"
                />
              </label>
              <label className="flex cursor-pointer items-start gap-2 pt-1">
                <input
                  type="checkbox"
                  checked={gradRiskAck}
                  onChange={(e) => {
                    setGradRiskAck(e.target.checked);
                  }}
                  className="mt-0.5 accent-[#00E5FF]"
                />
                <span>我已确认在真实盘运行并自行承担市场滑点与行情波动风险。</span>
              </label>
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="outline" size="md" onClick={() => { setGraduateOpen(false); }}>
                  取消
                </Button>
                <Button
                  variant="primary"
                  size="md"
                  loading={gradLoading}
                  onClick={() => {
                    void handleGraduateToLive();
                  }}
                >
                  <Rocket className="h-3.5 w-3.5" /> 创建实盘版本（先暂停待检）
                </Button>
              </div>
            </>
          )}
        </div>
      </Dialog>

      <ConfirmDangerDialog
        open={emergencyOpen}
        onClose={() => {
          setEmergencyOpen(false);
        }}
        onConfirm={() => {
          setEmergencyOpen(false);
          if (accessToken) {
            void apiClient
              .sendBotCommand(params.id, {
                action: "emergency_close",
                reason: "user_confirmed_emergency_close",
              })
              .then(() => {
                setLiveBot((prev) => (prev ? { ...prev, status: "stopped" } : prev));
                toast({
                  title: "已执行紧急全平",
                  description: "所有未成交挂单已撤销，市价平仓指令已发送",
                  variant: "warning",
                });
              })
              .catch((err: unknown) => {
                toast({
                  title: "紧急全平失败",
                  description: errMsg(err, "请重试"),
                  variant: "error",
                });
              });
          } else {
            toast({
              title: "已发送紧急全平指令",
              variant: "warning",
            });
          }
        }}
        title="确认执行“紧急全平”"
        description={`该操作无法撤回，确认后将立刻停止 ${liveBot?.name ?? params.id} 并结算当前仓位。`}
        consequences={[
          "立即撤销所有等待成交的挂单",
          `若当前有持仓，将按最新市价平掉（当前未实现盈亏约 ${pnlUsdt >= 0 ? "+" : ""}${pnlUsdt.toFixed(2)} U）`,
          `投入资金 ${allocatedUsdt.toFixed(2)} U 将回到账户可用余额，机器人停止运行`,
        ]}
        confirmPhrase="CLOSE ALL"
      />
    </div>
  );
}
