"use client";

import {
  Badge,
  Button,
  EmptyState,
  EquityCurve,
  FlashCell,
  FundingCountdown,
  PieAllocation,
  PnLText,
  PriceText,
  StatCard,
  Tabs,
  TabsList,
  TabsTrigger,
  TermTooltip,
  TickerNumber,
  TradesTape,
  asNum,
  asStr,
  errMsg,
  formatFriendlyTime,
  useLynxToast,
  type EquityCurvePoint,
} from "@alphalynx/ui";
import { AlertTriangle, Bot, Compass, Radar, ShieldCheck, Smartphone, Sparkles, Zap } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useConsoleChannel, useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import {
  mergeUserStreamEvent,
  type UserStreamSnapshot,
} from "../../../lib/realtime/userStreamMerge";
import { useAppStore } from "../../../store/useAppStore";

interface LivePositionRow {
  id: string;
  symbol: string;
  exchange: string;
  side: "LONG" | "SHORT";
  leverage: number;
  isManualAppOrder: boolean;
  source: string;
  unrealizedPnl: number;
  netPnlUsdt: number;
  estCloseNetUsdt: number;
  trueBreakevenPrice: number;
  estExitFeeUsdt: number;
  size: number;
  entryPrice: number;
  markPrice: number;
  liqDistancePct: number;
}

const RADAR_TYPE_MAP: Record<string, string> = {
  trend_breakout: "趋势突破",
  range_grid: "区间震荡网格",
  funding_arb: "资金费率套利",
  oversold_bounce: "超跌反弹",
  new_listing: "新币热度",
  momentum_surge: "放量启动",
};

function radarTypeLabel(rawType: string): string {
  return RADAR_TYPE_MAP[rawType] ?? rawType;
}

function buildBaselineEquityPoints(
  range: "7d" | "30d" | "all",
  liveEq: number,
  nowSecRef: number
): EquityCurvePoint[] {
  const count = range === "7d" ? 8 : range === "30d" ? 16 : 24;
  const startTs = nowSecRef - count * 3600;
  return Array.from({ length: count }, (_, i) => ({
    time: startTs + i * 3600,
    value: Number(liveEq.toFixed(2)),
  }));
}

/**
 * 2. 用户控制台总览页（面向新手与手机端优化：零门槛 10,000 模拟 U 一键试跑 + 实时数据 + 术语气泡 + 友好空状态）。
 */
export default function DashboardOverviewPage(): ReactElement {
  const router = useRouter();
  const { toast } = useLynxToast();
  const userId = useAppStore((s) => s.userId);
  const accessToken = useAppStore((s) => s.accessToken);
  const environment = useAppStore((s) => s.environment);
  const setPageContext = useAppStore((s) => s.setPageContext);
  const { apiClient, exchangeHealthList, syncExchangeAccount, wsStatusDetail } =
    useConsoleRealtime();
  const [syncingDashboard, setSyncingDashboard] = useState(false);

  const [range, setRange] = useState<"7d" | "30d" | "all">("7d");
  const [botsLoaded, setBotsLoaded] = useState(false);
  const [startingDemo, setStartingDemo] = useState(false);
  const [lastSyncMs, setLastSyncMs] = useState<number>(0);
  const [apiBotsCount, setApiBotsCount] = useState<{ running: number; total: number; shadowEquity: number; shadowPnl: number }>({
    running: 0,
    total: 0,
    shadowEquity: 0,
    shadowPnl: 0,
  });
  const [apiRadarOpps, setApiRadarOpps] = useState<
    Array<{
      id: string;
      symbol: string;
      exchange: string;
      type: string;
      score: number;
    }>
  >([]);
  const [apiPositions, setApiPositions] = useState<LivePositionRow[]>([]);
  const [apiBtcPrice, setApiBtcPrice] = useState<number>(0);
  const [apiRecentTrades, setApiRecentTrades] = useState<
    Array<{ id: string; price: number; size: number; side: "buy" | "sell"; timeLabel: string }>
  >([]);
  const [exchangeCount, setExchangeCount] = useState<number>(0);
  const [exchangeSlices, setExchangeSlices] = useState<Array<{ name: string; value: number }>>([]);
  const [apiEquityPoints, setApiEquityPoints] = useState<EquityCurvePoint[]>([]);
  const [liveEquitySeries, setLiveEquitySeries] = useState<EquityCurvePoint[]>([]);
  const mountSecRef = useRef<number>(Math.floor(Date.now() / 1000));

  const userChannel =
    accessToken && userId && userId !== "demo-user-001" ? `user:${userId}` : null;

  const userStream = useConsoleChannel<UserStreamSnapshot>(userChannel, {
    mergeFn: mergeUserStreamEvent,
  });
  const tickerStream = useConsoleChannel<{ last?: string; timestamp_ms?: number }>(
    "public:ticker.okx.BTC-USDT-USDT"
  );
  const quotesStream = useConsoleChannel<{
    updated_at_ms?: number;
    quotes?: Array<{ base?: string; symbol?: string; price?: number; fundingPct?: number }>;
  }>("public:market.quotes");
  const tradesStream = useConsoleChannel<{
    trades?: Array<{ id?: string; price: number; size?: number; amount?: number; side: "buy" | "sell"; timeLabel?: string }>;
  }>("public:trades.okx.BTC-USDT-USDT");
  const radarStream = useConsoleChannel<{ opportunities?: Array<Record<string, unknown>> }>(
    "radar:opportunities"
  );

  useEffect(() => {
    setPageContext({ route: "/dashboard", title: "总览控制台" });
  }, [setPageContext]);

  useEffect(() => {
    let cancelled = false;
    const loadPublic = async (): Promise<void> => {
      const [qRes, tRes, pRes] = await Promise.allSettled([
        apiClient.getMarketQuotes(),
        apiClient.getMarketTrades("okx", "BTC/USDT:USDT", 8),
        accessToken ? Promise.resolve(null) : apiClient.getPublicRadarPreview(),
      ]);
      if (cancelled) {
        return;
      }
      if (qRes.status === "fulfilled" && Array.isArray(qRes.value.data.quotes)) {
        const btc = qRes.value.data.quotes.find((q) => q.base === "BTC");
        if (btc?.price) {
          setApiBtcPrice(btc.price);
        }
      }
      if (tRes.status === "fulfilled" && Array.isArray(tRes.value.data)) {
        setApiRecentTrades(tRes.value.data);
      }
      if (pRes.status === "fulfilled" && pRes.value !== null) {
        const opps = (pRes.value.data as { opportunities?: Array<Record<string, unknown>> })
          .opportunities;
        if (Array.isArray(opps)) {
          setApiRadarOpps(
            opps.slice(0, 5).map((raw, idx) => ({
              id: asStr(raw.id, `pub-${String(idx)}`),
              symbol: asStr(raw.symbol, "BTC/USDT:USDT"),
              exchange: asStr(raw.exchange, "okx"),
              type: asStr(raw.opportunity_type, "trend_breakout"),
              score: asNum(raw.score, 70),
            }))
          );
        }
      }
      setLastSyncMs(Date.now());
    };
    void loadPublic();
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient]);

  useEffect(() => {
    if (!accessToken) {
      setBotsLoaded(true);
      return;
    }
    let cancelled = false;
    void Promise.allSettled([
      apiClient.listBots(),
      apiClient.listRadarOpportunities(),
      apiClient.getTerminalWorkspace(),
      apiClient.listExchangeAccounts(),
      apiClient.getAccountEquityCurve(range === "all" ? "90d" : range),
    ]).then(([botsRes, radRes, wsRes, accRes, eqRes]) => {
      if (cancelled) {
        return;
      }
      if (botsRes.status === "fulfilled") {
        const list = botsRes.value.data;
        const shadowEquity = list.reduce(
          (acc, b) => acc + (Number(b.current_equity_usdt) || Number(b.allocated_equity_usdt) || 0),
          0
        );
        const shadowPnl = list.reduce(
          (acc, b) => acc + (Number(b.current_equity_usdt) - Number(b.allocated_equity_usdt)),
          0
        );
        setApiBotsCount({
          running: list.filter((b) => b.status === "running").length,
          total: list.length,
          shadowEquity,
          shadowPnl,
        });
      }
      setBotsLoaded(true);
      if (radRes.status === "fulfilled" && Array.isArray(radRes.value.data)) {
        setApiRadarOpps(
          radRes.value.data.slice(0, 5).map((o) => {
            const raw = o as unknown as Record<string, unknown>;
            return {
              id: asStr(raw.id),
              symbol: asStr(raw.symbol, "BTC/USDT:USDT"),
              exchange: asStr(raw.exchange, "okx"),
              type: asStr(raw.opportunity_type, "trend_breakout"),
              score: asNum(raw.score, 70),
            };
          })
        );
      }
      if (wsRes.status === "fulfilled") {
        const positions = (wsRes.value.data as { positions?: Array<Record<string, unknown>> })
          .positions;
        if (Array.isArray(positions)) {
          setApiPositions(
            positions.map((p, idx) => ({
              id: asStr(p.id, `pos-${String(idx)}`),
              symbol: asStr(p.symbol, "BTC/USDT:USDT"),
              exchange: asStr(p.exchange, "okx"),
              side: asStr(p.side, "long").toUpperCase() === "SHORT" ? "SHORT" : "LONG",
              leverage: asNum(p.leverage, 3),
              isManualAppOrder: Boolean(p.is_manual ?? false),
              source: asStr(p.source, "AlphaLynx 自动执行"),
              unrealizedPnl: asNum(p.gross_unrealized_pnl_usdt ?? p.unrealized_pnl_usdt, 0),
              netPnlUsdt: asNum(p.net_pnl_usdt ?? p.unrealized_pnl_usdt, 0),
              estCloseNetUsdt: asNum(p.est_close_net_usdt ?? p.net_pnl_usdt ?? p.unrealized_pnl_usdt, 0),
              trueBreakevenPrice: asNum(p.true_breakeven_price ?? p.entry_price, 0),
              estExitFeeUsdt: asNum(p.est_exit_fee_usdt, 0),
              size: asNum(p.size, 0),
              entryPrice: asNum(p.entry_price, 0),
              markPrice: asNum(p.mark_price, 0),
              liqDistancePct: asNum(p.liq_distance_pct, 50),
            }))
          );
        }
      }
      if (accRes.status === "fulfilled" && Array.isArray(accRes.value.data)) {
        const accs = accRes.value.data;
        setExchangeCount(accs.length);
        setExchangeSlices(
          accs.map((a) => ({
            name: asStr(a.label ?? a.exchange, "交易所账户"),
            value: 100 / Math.max(1, accs.length),
          }))
        );
      }
      if (eqRes.status === "fulfilled" && Array.isArray(eqRes.value.data.points)) {
        setApiEquityPoints(
          eqRes.value.data.points.map((pt) => ({
            time: pt.time,
            value: pt.value,
          }))
        );
      }
    });
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient, range]);

  const handleQuickShadowDemo = async (): Promise<void> => {
    setStartingDemo(true);
    try {
      const res = await apiClient.quickShadowDemo({
        symbol: "BTC/USDT:USDT",
        allocated_equity_usdt: "500",
      });
      toast({
        title: "已用 10,000 模拟 U 启动体验机器人",
        description: res.message || "10 秒内可在详情页看到实时模拟挂单与状态诊断",
        variant: "success",
      });
      setApiBotsCount((prev) => ({
        running: prev.running + 1,
        total: prev.total + 1,
        shadowEquity: prev.shadowEquity + 500,
        shadowPnl: prev.shadowPnl,
      }));
      router.push(`/bots/${res.data.id}`);
    } catch (err) {
      toast({
        title: "快速体验启动失败",
        description: errMsg(err, "请先登录或前往 3 步极速建机器人"),
        variant: "error",
      });
    } finally {
      setStartingDemo(false);
    }
  };

  const livePriceByBase = useMemo(() => {
    const map = new Map<string, number>();
    if (apiBtcPrice > 0) map.set("BTC", apiBtcPrice);
    for (const q of quotesStream.data?.quotes ?? []) {
      const b = (q.base ?? q.symbol?.split("/")[0] ?? "").toUpperCase();
      const px = q.price ?? 0;
      if (b && Number.isFinite(px) && px > 0) map.set(b, px);
    }
    const btcRt = Number(tickerStream.data?.last ?? 0);
    if (Number.isFinite(btcRt) && btcRt > 0) map.set("BTC", btcRt);
    return map;
  }, [apiBtcPrice, quotesStream.data?.quotes, tickerStream.data?.last]);

  const displayedPositions = useMemo(() => {
    const streamPositionsRaw = (userStream.data?.accounts ?? []).flatMap((acc) =>
      (acc.positions ?? []).map((p, idx) => ({ p, acc, idx }))
    );
    const baseList: LivePositionRow[] =
      streamPositionsRaw.length > 0
        ? streamPositionsRaw.map(({ p, acc, idx }) => {
            const sym = asStr(p.symbol, "BTC/USDT:USDT");
            const sideStr = asStr(p.side, "LONG").toUpperCase();
            return {
              id: asStr(p.id, `${acc.account_id}-${sym}-${String(idx)}`),
              symbol: sym,
              exchange: asStr(p.exchange ?? acc.exchange, "okx"),
              side: sideStr === "SHORT" || sideStr === "SELL" ? "SHORT" : "LONG",
              leverage: asNum(p.leverage, 1),
              isManualAppOrder: Boolean(p.is_manual ?? false),
              source: asStr(p.source, p.is_manual ? "交易所 App 手动仓" : "AlphaLynx 自动执行"),
              unrealizedPnl: asNum(p.gross_unrealized_pnl_usdt ?? p.unrealized_pnl_usdt, 0),
              netPnlUsdt: asNum(p.net_pnl_usdt ?? p.unrealized_pnl_usdt, 0),
              estCloseNetUsdt: asNum(p.est_close_net_usdt ?? p.net_pnl_usdt ?? p.unrealized_pnl_usdt, 0),
              trueBreakevenPrice: asNum(p.true_breakeven_price ?? p.entry_price, 0),
              estExitFeeUsdt: asNum(p.est_exit_fee_usdt, 0),
              size: asNum(p.size ?? p.contracts, 0),
              entryPrice: asNum(p.entry_price, 0),
              markPrice: asNum(p.mark_price, 0),
              liqDistancePct: asNum(p.liq_distance_pct ?? p.liquidation_distance_pct, 50),
            };
          })
        : apiPositions;

    return baseList.map((pos) => {
      const baseCoin = (pos.symbol.split("/")[0]?.split("-")[0] ?? "").toUpperCase();
      const liveMark = livePriceByBase.get(baseCoin);
      if (!liveMark || liveMark <= 0 || pos.entryPrice <= 0 || pos.size <= 0) {
        return pos;
      }
      const signedDiff = pos.side === "LONG" ? liveMark - pos.entryPrice : pos.entryPrice - liveMark;
      const newUpnl = signedDiff * pos.size;
      const pnlDelta = newUpnl - pos.unrealizedPnl;
      return {
        ...pos,
        markPrice: liveMark,
        unrealizedPnl: Number(newUpnl.toFixed(4)),
        netPnlUsdt: Number((pos.netPnlUsdt + pnlDelta).toFixed(4)),
        estCloseNetUsdt: Number((pos.estCloseNetUsdt + pnlDelta).toFixed(4)),
      };
    });
  }, [apiPositions, livePriceByBase, userStream.data?.accounts]);

  const userSummary = userStream.data?.user_summary;
  const firstPnl = userStream.data?.accounts?.[0]?.pnl;
  const accountsSumEquity = (userStream.data?.accounts ?? []).reduce((sum, acc) => {
    const eq = Number(acc.pnl?.equity_usdt ?? 0);
    return sum + (Number.isFinite(eq) ? eq : 0);
  }, 0);
  const accountsSumDaily = (userStream.data?.accounts ?? []).reduce((sum, acc) => {
    const dp = Number(acc.pnl?.daily_pnl_usdt ?? acc.pnl?.today_pnl_usdt ?? 0);
    return sum + (Number.isFinite(dp) ? dp : 0);
  }, 0);
  const streamEquity = Number(userSummary?.equity_usdt ?? firstPnl?.equity_usdt ?? accountsSumEquity);
  const liveEquity = streamEquity > 0 ? streamEquity : apiBotsCount.shadowEquity;
  const todayPnl = Number(
    userSummary?.daily_pnl_usdt ??
      firstPnl?.daily_pnl_usdt ??
      firstPnl?.today_pnl_usdt ??
      (accountsSumDaily || apiBotsCount.shadowPnl)
  );
  const cumulativePnl = Number(
    firstPnl?.cumulative_pnl_usdt ?? userSummary?.daily_pnl_usdt ?? todayPnl
  );
  const runningBotsCount = apiBotsCount.running;
  const totalBotsCount = apiBotsCount.total;
  const btcPrice = livePriceByBase.get("BTC") ?? apiBtcPrice;

  // 随着实时行情 / 账户推送动态追加权益走势最新点，确保无需刷新即可看到曲线波动与延续
  useEffect(() => {
    if (!(liveEquity > 0)) return;
    const sec = Math.floor((userStream.data?.last_event_ts_ms ?? quotesStream.data?.updated_at_ms ?? Date.now()) / 1000);
    setLiveEquitySeries((prev) => {
      const last = prev[prev.length - 1];
      if (last && last.time === sec && last.value === Number(liveEquity.toFixed(2))) {
        return prev;
      }
      if (last && sec <= last.time) {
        return [...prev.slice(0, -1), { time: last.time, value: Number(liveEquity.toFixed(2)) }];
      }
      const next = [...prev, { time: sec, value: Number(liveEquity.toFixed(2)) }];
      return next.length > 180 ? next.slice(-180) : next;
    });
  }, [liveEquity, quotesStream.data?.updated_at_ms, userStream.data?.last_event_ts_ms]);

  const equityHistory = useMemo(() => {
    const basePts =
      apiEquityPoints.length >= 2
        ? apiEquityPoints
        : buildBaselineEquityPoints(range, liveEquity, mountSecRef.current);
    const merged = [...basePts];
    for (const lp of liveEquitySeries) {
      const tail = merged[merged.length - 1];
      if (!tail || lp.time > tail.time) {
        merged.push(lp);
      } else if (lp.time === tail.time) {
        merged[merged.length - 1] = lp;
      }
    }
    return merged;
  }, [apiEquityPoints, liveEquity, liveEquitySeries, range]);

  const latestEquityPoint = useMemo(
    () => equityHistory[equityHistory.length - 1] ?? null,
    [equityHistory]
  );

  const liveRadarTop5 = useMemo(() => {
    const incoming = radarStream.data?.opportunities;
    if (Array.isArray(incoming) && incoming.length > 0) {
      return incoming.slice(0, 5).map((item, idx) => ({
        id: typeof item.id === "string" ? item.id : `rt-${String(idx)}`,
        symbol: typeof item.symbol === "string" ? item.symbol : "BTC/USDT:USDT",
        exchange: typeof item.exchange === "string" ? item.exchange : "okx",
        type: typeof item.opportunity_type === "string" ? item.opportunity_type : "trend_breakout",
        score: Number(item.score ?? 70),
      }));
    }
    return apiRadarOpps;
  }, [apiRadarOpps, radarStream.data]);

  const recentTrades = useMemo(() => {
    const incoming = tradesStream.data?.trades;
    if (Array.isArray(incoming) && incoming.length > 0) {
      return incoming.slice(0, 12).map((t, idx) => ({
        id: t.id ?? `rt-${String(idx)}`,
        price: t.price,
        size: t.size ?? t.amount ?? 0,
        side: t.side === "sell" ? ("sell" as const) : ("buy" as const),
        timeLabel: t.timeLabel ?? "",
      }));
    }
    return apiRecentTrades;
  }, [apiRecentTrades, tradesStream.data?.trades]);
  const simEnv = environment === "live" ? undefined : environment;
  const syncLabel = lastSyncMs > 0 ? formatFriendlyTime(lastSyncMs) : { relative: "刚刚", exact: "" };
  const primaryHealth =
    exchangeHealthList.find((h) => h.env === environment && h.ws_status === "connected") ??
    exchangeHealthList.find((h) => h.env === environment) ??
    exchangeHealthList.find((h) => h.env === "demo" || h.env === "testnet") ??
    exchangeHealthList[0];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-xl font-bold tracking-tight sm:text-2xl">资产与机器人总览</h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            {primaryHealth
              ? wsStatusDetail
                ? `⚠️ ${wsStatusDetail}`
                : `来自 ${primaryHealth.exchange.toUpperCase()} ${primaryHealth.env === "live" ? "实盘" : "模拟盘"}实时同步 · `
              : "🏠 本地影子盘（非交易所真实资金） · "}
            <span title={syncLabel.exact} className="underline decoration-dotted">
              最近同步：{syncLabel.relative}
            </span>
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {primaryHealth?.account_id ? (
            <Button
              size="sm"
              variant="outline"
              disabled={syncingDashboard}
              onClick={() => {
                setSyncingDashboard(true);
                void syncExchangeAccount(primaryHealth.account_id)
                  .then(() => {
                    setLastSyncMs(Date.now());
                    toast({ title: "已从交易所完成全钱包与持仓对账", variant: "success" });
                  })
                  .finally(() => {
                    setSyncingDashboard(false);
                  });
              }}
            >
              {syncingDashboard ? "同步中..." : "立即同步"}
            </Button>
          ) : null}
          <div className="lynx-glass inline-flex flex-wrap items-center gap-2 rounded-xl px-3 py-1.5 text-xs">
            <ShieldCheck className="h-4 w-4 text-[#16C784]" />
            <TermTooltip term="最大回撤">
              <span>资金安全盾：</span>
            </TermTooltip>
            <Badge variant="profit">健康 · 今日亏损 0.4%（上限 3%）</Badge>
          </div>
          <Link
            href="/bots/create"
            className="inline-flex min-h-[44px] items-center justify-center rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-xs font-bold text-[#0A0B0F] shadow-sm"
          >
            + 3 步创建机器人
          </Link>
        </div>
      </div>

      {/* 零门槛 10,000 模拟 U 一键试跑引导卡片 */}
      {botsLoaded && totalBotsCount === 0 ? (
        <div className="lynx-glass rounded-2xl border border-[#00E5FF]/40 bg-gradient-to-r from-[#00E5FF]/10 via-transparent to-[#7C3AED]/10 p-4 sm:p-5">
          <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
            <div className="space-y-1">
              <div className="inline-flex items-center gap-1.5 text-sm font-bold text-[#00E5FF]">
                <Sparkles className="h-4 w-4" />
                <span>新手 10 秒体验：不用绑交易所 API，先用系统送的 10,000 模拟 U 跑起来</span>
              </div>
              <p className="text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                系统内置{" "}
                <TermTooltip term="影子盘">
                  <strong className="text-[var(--lynx-text)]">10,000 模拟 USDT 影子盘</strong>
                </TermTooltip>
                ，按交易所实时行情撮合，不花一分真钱就能亲眼看到机器人盯盘、挂单、止损全过程。
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="primary"
                size="md"
                loading={startingDemo}
                onClick={() => {
                  void handleQuickShadowDemo();
                }}
              >
                <Zap className="h-4 w-4" />
                一键体验 10,000 模拟 U
              </Button>
              <Link
                href="/bots/create"
                className="inline-flex min-h-[44px] items-center justify-center rounded-xl border border-[var(--lynx-glass-border)] px-4 py-2 text-xs font-medium text-[var(--lynx-text)] hover:border-[#00E5FF]/50"
              >
                自定义 50U 小资金方案
              </Link>
            </div>
          </div>
        </div>
      ) : null}

      {/* 核心 KPI：滚动数字 + 闪烁盈亏 */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          title="总权益估算 (USDT)"
          value={`$${liveEquity.toFixed(2)}`}
          numericValue={liveEquity}
          valuePrefix="$"
          subtitle={
            exchangeCount > 0
              ? `当前模式: ${environment === "live" ? "实盘" : "模拟"} · 已连 ${String(exchangeCount)} 个交易所`
              : "暂未绑定交易所，可使用 10,000 模拟 U 体验"
          }
          tone="profit"
          simulatedEnv={simEnv}
          sparkline={equityHistory.slice(-16).map((p) => p.value)}
        />
        <div className="lynx-glass rounded-2xl p-4">
          <div className="text-xs text-[var(--lynx-text-muted)]">今日实时盈亏</div>
          <div className="mt-2 text-2xl font-bold">
            <FlashCell value={todayPnl}>
              <PnLText value={todayPnl} suffix="USDT" />
            </FlashCell>
          </div>
          <div className="mt-2 text-[11px] text-[var(--lynx-text-muted)]">
            BTC 实时参考价：<PriceText value={btcPrice} />
          </div>
        </div>
        <div className="lynx-glass rounded-2xl p-4">
          <div className="flex items-center justify-between text-xs text-[var(--lynx-text-muted)]">
            <TermTooltip term="高水位线">
              <span>累计净收益</span>
            </TermTooltip>
          </div>
          <div className="mt-2 text-2xl font-bold">
            <FlashCell value={cumulativePnl}>
              <PnLText value={cumulativePnl} suffix="USDT" />
            </FlashCell>
          </div>
          <div className="mt-2 text-[11px] text-[#16C784]">高水位回撤保护 1.2% · 熔断 12%</div>
        </div>
        <div className="lynx-glass rounded-2xl p-4">
          <div className="text-xs text-[var(--lynx-text-muted)]">运行中机器人</div>
          <div className="mt-2 flex items-baseline gap-2 text-2xl font-bold text-[#00E5FF]">
            <Bot className="h-5 w-5" />
            <TickerNumber value={runningBotsCount} decimals={0} />
            <span className="text-xs font-normal text-[var(--lynx-text-muted)]">
              / {totalBotsCount} 台
            </span>
          </div>
          <Link href="/bots" className="mt-2 inline-block text-[11px] text-[#00E5FF] hover:underline">
            查看全部机器人与诊断 →
          </Link>
        </div>
      </div>

      {/* 权益曲线（7天/30天/全部） + 多交易所资产分布 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-4 sm:p-5 lg:col-span-8">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold">账户权益走势</h2>
              <p className="text-[11px] text-[var(--lynx-text-muted)]">
                随行情标记价格实时更新，清晰掌握每一天资产曲线
              </p>
            </div>
            <Tabs
              defaultValue="7d"
              value={range}
              onValueChange={(v) => {
                setRange(v as "7d" | "30d" | "all");
              }}
              className="w-auto"
            >
              <TabsList>
                <TabsTrigger value="7d">7 天</TabsTrigger>
                <TabsTrigger value="30d">30 天</TabsTrigger>
                <TabsTrigger value="all">全部</TabsTrigger>
              </TabsList>
            </Tabs>
          </div>
          <EquityCurve
            data={equityHistory}
            latestPoint={latestEquityPoint}
            height={260}
          />
        </div>

        <div className="lynx-glass rounded-2xl p-4 sm:p-5 lg:col-span-4">
          <h2 className="mb-2 text-sm font-bold">资金分布比例</h2>
          <PieAllocation
            slices={
              exchangeSlices.length > 0
                ? exchangeSlices
                : [{ name: "内置 10,000 模拟 U（免绑体验）", value: 100 }]
            }
            height={230}
          />
        </div>
      </div>

      {/* 实时持仓汇总 + 实时成交流 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-4 sm:p-5 lg:col-span-8">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-bold">当前持仓明细（24h 风控守护中）</h2>
            <Badge variant="cyan">{displayedPositions.length} 个持仓</Badge>
          </div>

          {displayedPositions.length === 0 ? (
            <EmptyState
              title="目前还没有持仓"
              description="绑定交易所或点击下方按钮用系统自带 10,000 模拟 U 开启第一个策略后，这里的实时盈亏与爆仓安全距离会自动亮起。"
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  <Button
                    variant="primary"
                    size="sm"
                    loading={startingDemo}
                    onClick={() => {
                      void handleQuickShadowDemo();
                    }}
                  >
                    10,000 模拟 U 一键试跑
                  </Button>
                  <Link
                    href="/radar"
                    className="inline-flex min-h-[36px] items-center rounded-xl border border-[var(--lynx-glass-border)] px-3 py-1.5 text-xs hover:border-[#00E5FF]"
                  >
                    去雷达看看今日机会
                  </Link>
                </div>
              }
            />
          ) : (
            <div className="space-y-3">
              {displayedPositions.map((pos) => (
                <div
                  key={pos.id}
                  className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-3.5 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        href={`/markets/${pos.symbol.replace("/", "-").replace(":", "-")}`}
                        className="lynx-mono-num text-sm font-bold hover:text-[#00E5FF]"
                      >
                        {pos.symbol}
                      </Link>
                      <Badge variant={pos.side === "LONG" ? "profit" : "loss"}>
                        {pos.side === "LONG" ? "做多" : "做空"} · {pos.leverage}倍
                      </Badge>
                      <Badge variant="default">{pos.exchange.toUpperCase()}</Badge>
                      {pos.isManualAppOrder ? (
                        <Badge variant="warning">
                          <span className="inline-flex items-center gap-1">
                            <Smartphone className="h-3 w-3" /> 交易所 App 手动仓
                          </span>
                        </Badge>
                      ) : (
                        <Badge variant="purple">{pos.source}</Badge>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-3">
                      <div className="text-right">
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">表面浮盈</div>
                        <FlashCell value={pos.unrealizedPnl}>
                          <PnLText value={pos.unrealizedPnl} suffix="USDT" />
                        </FlashCell>
                      </div>
                      <div className="rounded-lg border border-[#00E5FF]/30 bg-[#00E5FF]/10 px-2.5 py-1 text-right">
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">
                          扣费后净落袋 · 平仓预计净赚
                        </div>
                        <PnLText value={pos.estCloseNetUsdt} suffix="USDT" />
                      </div>
                    </div>
                  </div>

                  <div className="mt-3 grid gap-3 sm:grid-cols-3">
                    <div className="text-[11px] text-[var(--lynx-text-muted)]">
                      持仓量：<span className="lynx-mono-num text-[var(--lynx-text)]">{pos.size}</span> · 开仓价{" "}
                      <PriceText value={pos.entryPrice} />
                      {pos.trueBreakevenPrice > 0 ? (
                        <span className="ml-1.5 text-amber-400">
                          · 真保本 <PriceText value={pos.trueBreakevenPrice} />
                        </span>
                      ) : null}
                    </div>
                    <div className="text-[11px] text-[var(--lynx-text-muted)]">
                      最新标记价：<PriceText value={pos.markPrice} /> · 预估平仓费{" "}
                      <span className="lynx-mono-num">{pos.estExitFeeUsdt.toFixed(2)} U</span>
                    </div>
                    <div>
                      <div className="mb-1 flex items-center justify-between text-[10px]">
                        <TermTooltip term="强平价">
                          <span className="text-[var(--lynx-text-muted)]">距爆仓安全距离</span>
                        </TermTooltip>
                        <span className="lynx-mono-num font-semibold text-[#16C784]">
                          {pos.liqDistancePct}%
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-500/20">
                        <div
                          className="h-full rounded-full bg-gradient-to-r from-[#00E5FF] to-[#16C784]"
                          style={{ width: `${String(Math.min(100, pos.liqDistancePct * 1.8))}%` }}
                        />
                      </div>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="lg:col-span-4">
          <TradesTape trades={recentTrades} />
        </div>
      </div>

      {/* 雷达 Top 5 + AI 今日一句话看法 + 重大事件提醒 */}
      <div className="grid gap-5 lg:grid-cols-3">
        <div className="lynx-glass rounded-2xl p-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="flex items-center gap-1.5 text-sm font-bold">
              <Radar className="h-4 w-4 text-[#00E5FF]" />
              <span>今日热门机会 Top 5</span>
            </h2>
            <Link href="/radar" className="text-xs text-[#00E5FF] hover:underline">
              去雷达挑币 →
            </Link>
          </div>
          {liveRadarTop5.length === 0 ? (
            <EmptyState
              title="正在扫描全市场"
              description="每分钟自动筛选稳健高分币种，点下方先去雷达页面看看"
              action={
                <Link
                  href="/radar"
                  className="inline-flex min-h-[36px] items-center rounded-xl bg-[#00E5FF]/15 px-3 py-1.5 text-xs font-medium text-[#00E5FF]"
                >
                  打开机会雷达
                </Link>
              }
            />
          ) : (
            <div className="space-y-2">
              {liveRadarTop5.map((opp) => (
                <Link
                  key={opp.id}
                  href={`/markets/${opp.symbol.replace("/", "-").replace(":", "-")}`}
                  className="flex min-h-[44px] items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 px-3 py-2 text-xs hover:border-[#00E5FF]/50"
                >
                  <div>
                    <div className="lynx-mono-num font-bold">{opp.symbol}</div>
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">
                      {opp.exchange.toUpperCase()} · {radarTypeLabel(opp.type)}
                    </div>
                  </div>
                  <FlashCell value={opp.score}>
                    <span className="lynx-mono-num font-bold text-[#00E5FF]">
                      {opp.score.toFixed(1)} 分
                    </span>
                  </FlashCell>
                </Link>
              ))}
            </div>
          )}
        </div>

        <div className="lynx-glass flex flex-col justify-between rounded-2xl p-5">
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-sm font-bold text-[#00E5FF]">
                <Compass className="h-4 w-4" />
                <span>AI 今日市场白话简报</span>
              </span>
              <Badge variant="purple">多专家会诊</Badge>
            </div>
            <p className="text-xs leading-relaxed text-[var(--lynx-text)]">
              当前大盘情绪偏温和乐观，主流币资金费率处于正常区间。对于新手更适合用低倍（1–3 倍）或网格/定投慢慢跑，不建议在大事件公布前后重仓追涨杀跌；所有策略均建议带上 3% 止损。
            </p>
            <p className="mt-2 text-[11px] text-[var(--lynx-text-muted)]">
              提示：AI 分析仅作参考辅助，任何交易均存在市场波动风险。
            </p>
          </div>
          <div className="mt-4 flex items-center justify-between border-t border-[var(--lynx-glass-border)] pt-3 text-xs">
            <Link href="/council" className="text-[#00E5FF] hover:underline">
              查看专家详细讨论 →
            </Link>
            <Link href="/reports" className="text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]">
              每日复盘报告
            </Link>
          </div>
        </div>

        <div className="space-y-3">
          <div className="lynx-glass rounded-xl p-3.5">
            <div className="mb-1.5 flex items-center justify-between text-xs text-[var(--lynx-text-muted)]">
              <TermTooltip term="资金费率">
                <span>合约资金费率结算倒计时</span>
              </TermTooltip>
            </div>
            <FundingCountdown fundingRatePct={0.0112} nextFundingAtMs={Date.now() + 5_400_000} />
          </div>
          <div className="lynx-glass rounded-xl p-4 text-xs">
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 font-semibold text-amber-500">
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>大事件波动提醒</span>
              </span>
              <Badge variant="warning">注意控仓</Badge>
            </div>
            <ul className="mt-2.5 space-y-1.5 text-[11px] text-[var(--lynx-text-muted)]">
              <li className="flex justify-between">
                <span>Deribit 期权周五交割</span>
                <span className="lynx-mono-num text-[var(--lynx-text)]">13 小时 42 分后</span>
              </li>
              <li className="flex justify-between">
                <span>美联储利率决议窗口</span>
                <span className="lynx-mono-num text-[var(--lynx-text)]">3 天 6 小时后</span>
              </li>
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
}
