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
  env: string;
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
  contractSize: number;
  entryPrice: number;
  markPrice: number;
  liqDistancePct: number;
}

interface DatahubNewsSummary {
  updated_at?: string;
  fear_greed_value?: number;
  fear_greed_label?: string;
  turbulence_regime?: string;
  recommended_risk_multiplier?: number;
  avg_sentiment_score?: number;
  max_turbulence_score?: number;
  ai_context_summary?: string;
  items?: Array<{
    title?: string;
    category?: string;
    source?: string;
    published_at?: string;
    turbulence_score?: number;
  }>;
}

function nextFundingEpochMs(): number {
  const step = 8 * 3600 * 1000;
  return Math.ceil((Date.now() + 1000) / step) * step;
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
  const [apiBotsList, setApiBotsList] = useState<Array<Record<string, unknown>>>([]);
  const [apiAccountsList, setApiAccountsList] = useState<Array<Record<string, unknown>>>([]);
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
  const [apiBtcFundingPct, setApiBtcFundingPct] = useState<number>(0);
  const [datahubNews, setDatahubNews] = useState<DatahubNewsSummary | null>(null);
  const [apiRecentTrades, setApiRecentTrades] = useState<
    Array<{ id: string; price: number; size: number; side: "buy" | "sell"; timeLabel: string }>
  >([]);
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
      const [qRes, tRes, pRes, nRes] = await Promise.allSettled([
        apiClient.getMarketQuotes(),
        apiClient.getMarketTrades("okx", "BTC/USDT:USDT", 8),
        accessToken ? Promise.resolve(null) : apiClient.getPublicRadarPreview(),
        apiClient.getDatahubNews(5),
      ]);
      if (cancelled) {
        return;
      }
      if (qRes.status === "fulfilled" && Array.isArray(qRes.value.data.quotes)) {
        const btc = qRes.value.data.quotes.find((q) => q.base === "BTC");
        if (btc?.price) {
          setApiBtcPrice(btc.price);
        }
        if (typeof btc?.fundingPct === "number") {
          setApiBtcFundingPct(btc.fundingPct);
        }
      }
      if (tRes.status === "fulfilled" && Array.isArray(tRes.value.data)) {
        setApiRecentTrades(tRes.value.data);
      }
      if (nRes.status === "fulfilled" && nRes.value.data && typeof nRes.value.data === "object") {
        setDatahubNews(nRes.value.data as unknown as DatahubNewsSummary);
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
    setLiveEquitySeries([]);
    void Promise.allSettled([
      apiClient.listBots(),
      apiClient.listRadarOpportunities(),
      apiClient.getTerminalWorkspace(),
      apiClient.listExchangeAccounts(),
      apiClient.getAccountEquityCurve(range === "all" ? "90d" : range, environment),
    ]).then(([botsRes, radRes, wsRes, accRes, eqRes]) => {
      if (cancelled) {
        return;
      }
      if (botsRes.status === "fulfilled" && Array.isArray(botsRes.value.data)) {
        setApiBotsList(botsRes.value.data as unknown as Array<Record<string, unknown>>);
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
            positions.map((p, idx) => {
              const contracts = asNum(p.contracts ?? p.size, 0);
              const contractSize = Math.max(0.000001, asNum(p.contract_size, 1));
              const entryPx = asNum(p.entry_price, 0);
              const markPx = asNum(p.mark_price, 0);
              const rawUpnl = asNum(p.gross_unrealized_pnl_usdt ?? p.unrealized_pnl, 0);
              const liqPx = asNum(p.liquidation_price, 0);
              const estLiqDist =
                liqPx > 0 && markPx > 0
                  ? Math.min(999, (Math.abs(markPx - liqPx) / markPx) * 100)
                  : asNum(p.liq_distance_pct ?? p.liquidation_distance_pct, 0);
              const notional = contracts * contractSize * (markPx > 0 ? markPx : entryPx);
              const feeEst = asNum(p.est_exit_fee_usdt, notional * 0.0005);
              return {
                id: asStr(p.id, `pos-${String(idx)}`),
                symbol: asStr(p.symbol, "BTC/USDT:USDT"),
                exchange: asStr(p.exchange, "okx"),
                env: asStr(p.env, "demo"),
                side: asStr(p.side, "long").toUpperCase() === "SHORT" ? "SHORT" : "LONG",
                leverage: asNum(p.leverage, 1),
                isManualAppOrder: Boolean(p.is_manual ?? false),
                source: asStr(p.source, Boolean(p.is_manual ?? false) ? "👤 外部手动" : "🤖 机器人执行"),
                unrealizedPnl: rawUpnl,
                netPnlUsdt: asNum(p.net_pnl_usdt ?? rawUpnl, rawUpnl),
                estCloseNetUsdt: asNum(p.est_close_net_usdt ?? (rawUpnl - feeEst), rawUpnl - feeEst),
                trueBreakevenPrice: asNum(p.true_breakeven_price ?? entryPx, entryPx),
                estExitFeeUsdt: Number(feeEst.toFixed(4)),
                size: contracts,
                contractSize,
                entryPrice: entryPx,
                markPrice: markPx,
                liqDistancePct: Number(estLiqDist.toFixed(1)),
              };
            })
          );
        }
      }
      if (accRes.status === "fulfilled" && Array.isArray(accRes.value.data)) {
        setApiAccountsList(accRes.value.data as unknown as Array<Record<string, unknown>>);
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
  }, [accessToken, apiClient, environment, range]);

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
      setApiBotsList((prev) => [
        ...prev,
        {
          id: res.data.id,
          environment: "shadow",
          status: "running",
          allocated_equity_usdt: "500",
          current_equity_usdt: "500",
        },
      ]);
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

  const scopedBots = useMemo(() => {
    if (environment === "live") return apiBotsList.filter((b) => asStr(b.environment) === "live");
    if (environment === "demo") return apiBotsList.filter((b) => asStr(b.environment) === "demo");
    if (environment === "testnet") return apiBotsList.filter((b) => asStr(b.environment) === "testnet");
    return apiBotsList.filter((b) => asStr(b.environment) === "shadow");
  }, [apiBotsList, environment]);

  const scopedAccounts = useMemo(() => {
    if (environment === "shadow") return [];
    const matched = apiAccountsList.filter((a) => asStr(a.env) === environment);
    return matched.length > 0 ? matched : apiAccountsList.filter((a) => asStr(a.env) === "demo");
  }, [apiAccountsList, environment]);

  const exchangeCount = scopedAccounts.length;

  const displayedPositions = useMemo(() => {
    const scopedApi = apiPositions.filter((p) =>
      environment === "shadow" ? p.exchange === "shadow" : p.env === environment
    );
    const streamScoped = (userStream.data?.accounts ?? []).filter((acc) => acc.env === environment);
    const posMap = new Map<string, LivePositionRow>();
    for (const rp of scopedApi) {
      posMap.set(`${rp.symbol.toUpperCase()}:${rp.side}`, rp);
    }
    for (const acc of streamScoped) {
      for (const p of acc.positions ?? []) {
        const sym = asStr(p.symbol, "");
        if (!sym) continue;
        const sideStr = asStr(p.side, "LONG").toUpperCase();
        const sideNorm: "LONG" | "SHORT" = sideStr === "SHORT" || sideStr === "SELL" ? "SHORT" : "LONG";
        const key = `${sym.toUpperCase()}:${sideNorm}`;
        const prev = posMap.get(key);
        const contracts = asNum(p.contracts ?? p.size, prev?.size ?? 0);
        const contractSize = Math.max(
          0.000001,
          asNum(p.contract_size, prev?.contractSize ?? 1)
        );
        const rawLiq = p.liquidation_distance_pct ?? p.liq_distance_pct;
        const liqNum =
          rawLiq !== undefined && rawLiq !== null
            ? Math.min(999, Number(asNum(rawLiq, prev?.liqDistancePct ?? 0).toFixed(1)))
            : (prev?.liqDistancePct ?? 0);
        if (prev) {
          posMap.set(key, {
            ...prev,
            size: contracts > 0 ? contracts : prev.size,
            contractSize,
            markPrice: asNum(p.mark_price, prev.markPrice) || prev.markPrice,
            unrealizedPnl: asNum(p.unrealized_pnl_usdt ?? p.gross_unrealized_pnl_usdt, prev.unrealizedPnl),
            liqDistancePct: liqNum,
          });
        } else if (contracts > 0) {
          const entryPx = asNum(p.entry_price, 0);
          const markPx = asNum(p.mark_price, entryPx);
          const notional = contracts * contractSize * (markPx > 0 ? markPx : entryPx);
          const feeEst = asNum(p.est_exit_fee_usdt, notional * 0.0005);
          const rawUpnl = asNum(p.unrealized_pnl_usdt ?? p.gross_unrealized_pnl_usdt, 0);
          posMap.set(key, {
            id: asStr(p.id, `${acc.account_id}-${sym}-${sideNorm}`),
            symbol: sym,
            exchange: asStr(p.exchange ?? acc.exchange, "okx"),
            env: acc.env,
            side: sideNorm,
            leverage: asNum(p.leverage, 1),
            isManualAppOrder: Boolean(p.is_manual ?? false),
            source: asStr(p.source, Boolean(p.is_manual) ? "👤 外部手动" : "🤖 机器人执行"),
            unrealizedPnl: rawUpnl,
            netPnlUsdt: asNum(p.net_pnl_usdt ?? rawUpnl, rawUpnl),
            estCloseNetUsdt: asNum(p.est_close_net_usdt ?? (rawUpnl - feeEst), rawUpnl - feeEst),
            trueBreakevenPrice: asNum(p.true_breakeven_price ?? entryPx, entryPx),
            estExitFeeUsdt: Number(feeEst.toFixed(4)),
            size: contracts,
            contractSize,
            entryPrice: entryPx,
            markPrice: markPx,
            liqDistancePct: liqNum,
          });
        }
      }
    }

    return Array.from(posMap.values()).map((pos) => {
      const baseCoin = (pos.symbol.split("/")[0]?.split("-")[0] ?? "").toUpperCase();
      const liveMark = livePriceByBase.get(baseCoin);
      if (!liveMark || liveMark <= 0 || pos.entryPrice <= 0 || pos.size <= 0) {
        return pos;
      }
      const signedDiff = pos.side === "LONG" ? liveMark - pos.entryPrice : pos.entryPrice - liveMark;
      const newUpnl = signedDiff * pos.size * pos.contractSize;
      const feeEst = pos.estExitFeeUsdt > 0 ? pos.estExitFeeUsdt : pos.size * pos.contractSize * liveMark * 0.0005;
      const pnlDelta = newUpnl - pos.unrealizedPnl;
      return {
        ...pos,
        markPrice: liveMark,
        estExitFeeUsdt: Number(feeEst.toFixed(4)),
        unrealizedPnl: Number(newUpnl.toFixed(4)),
        netPnlUsdt: Number((pos.netPnlUsdt + pnlDelta).toFixed(4)),
        estCloseNetUsdt: Number((pos.estCloseNetUsdt + pnlDelta).toFixed(4)),
      };
    });
  }, [apiPositions, environment, livePriceByBase, userStream.data?.accounts]);

  const restScopedEquity = useMemo(
    () =>
      scopedAccounts.reduce((sum, acc) => {
        const eq = Number(acc.cached_equity_usdt ?? 0);
        return sum + (Number.isFinite(eq) && eq > 0 ? eq : 0);
      }, 0),
    [scopedAccounts]
  );
  const streamScopedAccounts = useMemo(
    () => (userStream.data?.accounts ?? []).filter((acc) => acc.env === environment),
    [environment, userStream.data?.accounts]
  );
  const streamScopedEquity = useMemo(
    () =>
      streamScopedAccounts.reduce((sum, acc) => {
        const eq = Number(acc.pnl?.equity_usdt ?? 0);
        return sum + (Number.isFinite(eq) && eq > 0 ? eq : 0);
      }, 0),
    [streamScopedAccounts]
  );
  const scopedBotsAllocated = useMemo(
    () =>
      scopedBots.reduce((sum, b) => sum + (Number(b.allocated_equity_usdt) || 0), 0),
    [scopedBots]
  );
  const scopedBotsEquity = useMemo(
    () =>
      scopedBots.reduce(
        (sum, b) => sum + (Number(b.current_equity_usdt) || Number(b.allocated_equity_usdt) || 0),
        0
      ),
    [scopedBots]
  );
  const liveEquity =
    streamScopedEquity > 0
      ? streamScopedEquity
      : restScopedEquity > 0
        ? restScopedEquity
        : scopedBotsEquity;

  const streamScopedDaily = useMemo(
    () =>
      streamScopedAccounts.reduce((sum, acc) => {
        const dp = Number(acc.pnl?.daily_pnl_usdt ?? acc.pnl?.today_pnl_usdt ?? 0);
        return sum + (Number.isFinite(dp) ? dp : 0);
      }, 0),
    [streamScopedAccounts]
  );
  const scopedBotsDailyPnl = useMemo(
    () => scopedBots.reduce((sum, b) => sum + (Number(b.daily_pnl_usdt) || 0), 0),
    [scopedBots]
  );
  const todayPnl = streamScopedAccounts.some((acc) => acc.pnl?.daily_pnl_usdt !== undefined)
    ? streamScopedDaily
    : scopedBotsDailyPnl;

  const cumulativePnl = useMemo(
    () =>
      scopedBots.reduce((sum, b) => {
        const realized = Number(b.realized_pnl_usdt ?? 0);
        const unrealized = Number(b.unrealized_pnl_usdt ?? 0);
        const fees = Math.abs(Number(b.total_fees_usdt ?? 0));
        const funding = Number(b.total_funding_usdt ?? 0);
        return sum + (realized + unrealized - fees + funding);
      }, 0),
    [scopedBots]
  );
  const maxBotDrawdownPct = useMemo(
    () =>
      scopedBots.reduce((mx, b) => Math.max(mx, Number(b.max_drawdown_pct ?? 0)), 0),
    [scopedBots]
  );
  const todayReturnPct = liveEquity > 0 ? (todayPnl / liveEquity) * 100 : 0;
  const runningBotsCount = scopedBots.filter((b) => asStr(b.status) === "running").length;
  const totalBotsCount = scopedBots.length;
  const btcPrice = livePriceByBase.get("BTC") ?? apiBtcPrice;
  const btcFundingPct = useMemo(() => {
    const qBtc = (quotesStream.data?.quotes ?? []).find(
      (q) => (q.base ?? q.symbol?.split("/")[0] ?? "").toUpperCase() === "BTC"
    );
    return typeof qBtc?.fundingPct === "number" ? qBtc.fundingPct : apiBtcFundingPct;
  }, [apiBtcFundingPct, quotesStream.data?.quotes]);
  const [fundingAnchorMs] = useState<number>(() => nextFundingEpochMs());

  const exchangeSlices = useMemo(() => {
    const nonZeroAccs = scopedAccounts
      .map((a) => ({
        name: asStr(a.label ?? a.exchange, "交易所账户"),
        value: Number(a.cached_equity_usdt ?? 0),
      }))
      .filter((a) => a.value > 0);
    if (nonZeroAccs.length >= 2) {
      return nonZeroAccs;
    }
    if (scopedBots.length > 0) {
      const byCoin = new Map<string, number>();
      for (const b of scopedBots) {
        const coin = asStr(b.symbol, "USDT").split("/")[0]?.split("-")[0] ?? "OTHER";
        const alloc = Number(b.allocated_equity_usdt ?? 0);
        if (alloc > 0) byCoin.set(coin, (byCoin.get(coin) ?? 0) + alloc);
      }
      const coinSlices = Array.from(byCoin.entries())
        .map(([coin, val]) => ({ name: `${coin} 策略配置 (${val.toFixed(0)}U)`, value: val }))
        .sort((a, b) => b.value - a.value);
      if (liveEquity > scopedBotsAllocated + 10) {
        const freeU = Number((liveEquity - scopedBotsAllocated).toFixed(2));
        coinSlices.push({ name: `未占用余额 (${freeU.toFixed(0)}U)`, value: freeU });
      }
      if (coinSlices.length > 0) return coinSlices;
    }
    return nonZeroAccs;
  }, [liveEquity, scopedAccounts, scopedBots, scopedBotsAllocated]);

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
            <Badge
              variant={
                todayReturnPct <= -3
                  ? "loss"
                  : todayReturnPct <= -1.5
                    ? "warning"
                    : "profit"
              }
            >
              {todayReturnPct <= -3
                ? `已触发日熔断 · 今日 ${todayReturnPct.toFixed(2)}%（上限 -3%）`
                : todayReturnPct < 0
                  ? `健康 · 今日回撤 ${Math.abs(todayReturnPct).toFixed(2)}%（上限 3%）`
                  : `健康 · 今日盈亏 +${todayReturnPct.toFixed(2)}%（日熔断 3%）`}
            </Badge>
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
              ? `当前环境: ${environment === "live" ? "实盘" : environment === "demo" ? "官方模拟盘" : "测试网"} · 已连 ${String(exchangeCount)} 个对应账户`
              : "暂未绑定对应环境账户，可使用 10,000 模拟 U 体验"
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
          <div className="mt-2 text-[11px] text-[#16C784]">
            机器人实测最高回撤 {maxBotDrawdownPct.toFixed(2)}% · 熔断上限 12%
          </div>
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
                      持仓量：
                      <span className="lynx-mono-num text-[var(--lynx-text)]">
                        {Number((pos.size * pos.contractSize).toFixed(6))}
                        {pos.contractSize !== 1 ? ` (${pos.size}张)` : ""}
                      </span>{" "}
                      · 开仓价 <PriceText value={pos.entryPrice} />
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
              <Badge variant={datahubNews?.turbulence_regime === "elevated" || (datahubNews?.fear_greed_value ?? 50) <= 25 ? "warning" : "purple"}>
                {datahubNews?.fear_greed_value !== undefined
                  ? `FNG ${String(datahubNews.fear_greed_value)} (${datahubNews.fear_greed_label ?? ""})`
                  : "实时新闻聚合"}
              </Badge>
            </div>
            <p className="text-xs leading-relaxed text-[var(--lynx-text)]">
              {datahubNews?.ai_context_summary
                ? datahubNews.ai_context_summary
                : "正在从 CoinDesk / Cointelegraph / MarketWatch / Finnhub 拉取最新加密与宏观市场情绪，计算机器人仓位风控系数..."}
            </p>
            <p className="mt-2 text-[11px] text-[var(--lynx-text-muted)]">
              {datahubNews?.recommended_risk_multiplier !== undefined
                ? `当前仓位风控系数：${String(datahubNews.recommended_risk_multiplier)}x · 更新于 ${datahubNews.updated_at ? formatFriendlyTime(new Date(datahubNews.updated_at).getTime()).relative : "刚刚"}`
                : "提示：AI 分析仅作参考辅助，任何交易均存在市场波动风险。"}
            </p>
          </div>
          <div className="mt-4 flex items-center justify-between border-t border-[var(--lynx-glass-border)] pt-3 text-xs">
            <Link href="/council" className="text-[#00E5FF] hover:underline">
              查看专家详细讨论 →
            </Link>
            <Link href="/datahub" className="text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]">
              完整舆情数据源
            </Link>
          </div>
        </div>

        <div className="space-y-3">
          <div className="lynx-glass rounded-xl p-3.5">
            <div className="mb-1.5 flex items-center justify-between text-xs text-[var(--lynx-text-muted)]">
              <TermTooltip term="资金费率">
                <span>BTC 永续资金费率结算倒计时</span>
              </TermTooltip>
            </div>
            <FundingCountdown fundingRatePct={btcFundingPct} nextFundingAtMs={fundingAnchorMs} />
          </div>
          <div className="lynx-glass rounded-xl p-4 text-xs">
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 font-semibold text-amber-500">
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>实时动荡要闻提醒</span>
              </span>
              <Badge variant={datahubNews?.turbulence_regime === "elevated" ? "warning" : "cyan"}>
                {datahubNews?.turbulence_regime ? `动荡度: ${datahubNews.turbulence_regime}` : "实时采集"}
              </Badge>
            </div>
            <ul className="mt-2.5 space-y-1.5 text-[11px] text-[var(--lynx-text-muted)]">
              {(datahubNews?.items ?? []).slice(0, 2).length > 0 ? (
                (datahubNews?.items ?? []).slice(0, 2).map((item, idx) => (
                  <li key={`${item.title ?? "news"}-${String(idx)}`} className="flex items-start justify-between gap-2">
                    <span className="line-clamp-1 text-[var(--lynx-text)]" title={item.title ?? ""}>
                      {item.title ?? "实时快讯"}
                    </span>
                    <span className="lynx-mono-num shrink-0 text-[10px] text-[var(--lynx-text-muted)]">
                      {item.source ?? item.category ?? "快讯"}
                    </span>
                  </li>
                ))
              ) : (
                <li className="text-[var(--lynx-text-muted)]">正在同步全球加密与宏观日历事件...</li>
              )}
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
}
