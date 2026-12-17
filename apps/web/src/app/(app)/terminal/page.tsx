"use client";

import { resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  ConfirmDangerDialog,
  EmptyState,
  KlineChart,
  OrderBook,
  PnLText,
  PriceText,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  TermTooltip,
  TradesTape,
  asStr,
  errMsg,
  formatSmartPrice,
  useLynxToast,
  type DepthLevel,
  type KlineBar,
  type TapeTrade,
} from "@alphalynx/ui";
import { Coins, Keyboard, Layers, ShieldAlert, Sparkles } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { AmountUnitInput } from "../../../components/AmountUnitInput";
import { SymbolSelector, type MarketCatalogItem } from "../../../components/SymbolSelector";
import { useConsoleChannel, useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import {
  mergeUserStreamEvent,
  type UserStreamSnapshot,
} from "../../../lib/realtime/userStreamMerge";
import { useAppStore } from "../../../store/useAppStore";

interface TerminalAccountLeg {
  id: string;
  label: string;
  exchange: string;
  env: string;
  enabled: boolean;
  ratioPct: number;
}

interface TerminalOrderItem {
  id: string;
  symbol: string;
  exchange: string;
  env: string;
  side: "buy" | "sell";
  orderType: string;
  quantity: string;
  price: string;
  tp1Price: string | null;
  slPrice: string | null;
  liqPrice: string | null;
  marginUsdt: string;
  maxLossUsdt: string;
  status: string;
  riskReason: string;
  isManual?: boolean;
  sourceLabel?: string;
  dataSource?: string;
}

interface TerminalPositionItem {
  id: string;
  symbol: string;
  exchange: string;
  env: string;
  side: string;
  size: string;
  entryPrice: string;
  markPrice: string;
  unrealizedPnl: string;
  leverage: string;
  isManual: boolean;
  source: string;
  dataSource: string;
}

interface LiveTerminalQuote {
  symbol: string;
  price: number;
  change24h: number;
  fundingPct: number;
}

export default function LynxTerminalPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient, syncExchangeAccount } = useConsoleRealtime();
  const userId = useAppStore((s) => s.userId);
  const accessToken = useAppStore((s) => s.accessToken);
  const environment = useAppStore((s) => s.environment);
  const setPageContext = useAppStore((s) => s.setPageContext);

  const [mobileTab, setMobileTab] = useState<"chart" | "book" | "order">("chart");
  const [selectedSymbol, setSelectedSymbol] = useState("BTC/USDT:USDT");
  const [watchlistOnly, setWatchlistOnly] = useState(false);
  const [watchlist, setWatchlist] = useState<string[]>(["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]);
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [orderType, setOrderType] = useState<"limit" | "market" | "conditional">("limit");
  const [sizeMode, setSizeMode] = useState<"usdt" | "risk_usdt" | "qty" | "pct">("usdt");
  const [priceInput, setPriceInput] = useState("");
  const [usdtAmountInput, setUsdtAmountInput] = useState("100");
  const [qtyInput, setQtyInput] = useState("0.05");
  const [riskUsdtInput, setRiskUsdtInput] = useState("100");
  const [selectedCatalogItem, setSelectedCatalogItem] = useState<MarketCatalogItem | null>(null);
  const [fundingDiag, setFundingDiag] = useState<{
    sufficient: boolean;
    active_available_usdt: number;
    suggested_max_usdt: number;
    human_message: string;
    other_sources: Array<{ type: string; id: string; label: string; available_usdt: number; hint: string }>;
  } | null>(null);
  const [leverage, setLeverage] = useState("3");
  const [slInput, setSlInput] = useState("");
  const [tp1Input, setTp1Input] = useState("");
  const [tp2Input, setTp2Input] = useState("");
  const [trailingStopPct, setTrailingStopPct] = useState("1.5");
  const [cancelAllOpen, setCancelAllOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [syncingNow, setSyncingNow] = useState(false);
  const [positions, setPositions] = useState<TerminalPositionItem[]>([]);
  const syncedSymbolRef = useRef<string>("");

  const [liveQuotes, setLiveQuotes] = useState<LiveTerminalQuote[]>([]);
  const [klines, setKlines] = useState<KlineBar[]>([]);
  const [depthData, setDepthData] = useState<{ bids: DepthLevel[]; asks: DepthLevel[] }>({ bids: [], asks: [] });
  const [tradesData, setTradesData] = useState<TapeTrade[]>([]);
  const [accounts, setAccounts] = useState<TerminalAccountLeg[]>([]);
  const [orders, setOrders] = useState<TerminalOrderItem[]>([]);

  const sanitizedChannelSym = useMemo(
    () => selectedSymbol.replace(/[/:]/g, "-"),
    [selectedSymbol]
  );
  const activeTickerSub = useConsoleChannel<{ last?: number; symbol?: string }>(
    `public:ticker.okx.${sanitizedChannelSym}`
  );
  const activeOrderbookSub = useConsoleChannel<{
    bids?: Array<{ price: number; size: number } | [number, number]>;
    asks?: Array<{ price: number; size: number } | [number, number]>;
  }>(`public:orderbook.okx.${sanitizedChannelSym}`);
  const activeTradesSub = useConsoleChannel<{ trades?: TapeTrade[] }>(
    `public:trades.okx.${sanitizedChannelSym}`
  );
  const activeKlineSub = useConsoleChannel<{
    bars?: Array<{ open_time_ms?: number; open?: number; high?: number; low?: number; close?: number }>;
  }>(`public:kline.okx.${sanitizedChannelSym}.15m`);
  const quotesSub = useConsoleChannel<{ quotes?: LiveTerminalQuote[] }>("public:market.quotes");

  useEffect(() => {
    const incomingQuotes = quotesSub.data?.quotes;
    if (Array.isArray(incomingQuotes) && incomingQuotes.length > 0) {
      setLiveQuotes(incomingQuotes);
    }
  }, [quotesSub.data?.quotes]);

  useEffect(() => {
    const ob = activeOrderbookSub.data;
    if (!ob || (!Array.isArray(ob.bids) && !Array.isArray(ob.asks))) return;
    let cumBid = 0;
    const bids: DepthLevel[] = (ob.bids ?? []).map((b) => {
      const price = Array.isArray(b) ? b[0] : b.price;
      const size = Array.isArray(b) ? b[1] : b.size;
      cumBid += size;
      return { price, size, total: Number(cumBid.toFixed(4)) };
    });
    let cumAsk = 0;
    const asks: DepthLevel[] = (ob.asks ?? []).map((a) => {
      const price = Array.isArray(a) ? a[0] : a.price;
      const size = Array.isArray(a) ? a[1] : a.size;
      cumAsk += size;
      return { price, size, total: Number(cumAsk.toFixed(4)) };
    });
    if (bids.length > 0 || asks.length > 0) {
      setDepthData({ bids, asks });
    }
  }, [activeOrderbookSub.data]);

  useEffect(() => {
    const incomingTrades = activeTradesSub.data?.trades;
    if (Array.isArray(incomingTrades) && incomingTrades.length > 0) {
      setTradesData(
        incomingTrades.slice(0, 20).map((t, idx) => ({
          id: t.id || `rt-${String(idx)}`,
          price: t.price,
          size: t.size,
          side: t.side === "sell" ? "sell" : "buy",
          timeLabel: t.timeLabel,
        }))
      );
    }
  }, [activeTradesSub.data?.trades]);

  const baseMarketRow = liveQuotes.find((r) => r.symbol === selectedSymbol);
  const refPrice = Number(activeTickerSub.data?.last ?? baseMarketRow?.price ?? (priceInput || "0"));

  const latestKlineBar = useMemo<KlineBar | null>(() => {
    const streamBars = activeKlineSub.data?.bars;
    const tail =
      Array.isArray(streamBars) && streamBars.length > 0
        ? streamBars[streamBars.length - 1]
        : null;
    const baseTail =
      tail && typeof tail.open_time_ms === "number"
        ? {
            time: Math.floor(tail.open_time_ms / 1000),
            open: tail.open ?? 0,
            high: tail.high ?? 0,
            low: tail.low ?? 0,
            close: tail.close ?? 0,
          }
        : klines[klines.length - 1] ?? null;
    if (!baseTail) return null;
    const livePx = activeTickerSub.data?.last ?? baseMarketRow?.price ?? 0;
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
  }, [activeKlineSub.data?.bars, activeTickerSub.data?.last, baseMarketRow?.price, klines]);

  useEffect(() => {
    if (baseMarketRow?.price && syncedSymbolRef.current !== selectedSymbol) {
      const px = baseMarketRow.price;
      const dec = px < 10 ? 4 : 2;
      setPriceInput(px.toFixed(dec));
      setSlInput((px * 0.98).toFixed(dec));
      setTp1Input((px * 1.03).toFixed(dec));
      setTp2Input((px * 1.06).toFixed(dec));
      syncedSymbolRef.current = selectedSymbol;
    }
  }, [baseMarketRow?.price, selectedSymbol]);

  const marketList = useMemo(() => {
    const baseRows = liveQuotes.slice(0, 18).map((r) => ({
      symbol: r.symbol,
      price: r.symbol === selectedSymbol && activeTickerSub.data?.last ? activeTickerSub.data.last : r.price,
      change24h: r.change24h,
      fundingPct: r.fundingPct,
    }));
    return watchlistOnly ? baseRows.filter((r) => watchlist.includes(r.symbol)) : baseRows;
  }, [activeTickerSub.data?.last, liveQuotes, selectedSymbol, watchlist, watchlistOnly]);

  useEffect(() => {
    let cancelled = false;
    const loadPublicMarket = async (): Promise<void> => {
      const [qRes, kRes, obRes, trRes] = await Promise.allSettled([
        apiClient.getMarketQuotes(),
        apiClient.getMarketKlines("okx", selectedSymbol, "15m", 80),
        apiClient.getMarketOrderbook("okx", selectedSymbol, 12),
        apiClient.getMarketTrades("okx", selectedSymbol, 20),
      ]);
      if (cancelled) {
        return;
      }
      if (qRes.status === "fulfilled" && Array.isArray(qRes.value.data.quotes)) {
        setLiveQuotes(qRes.value.data.quotes);
      }
      if (kRes.status === "fulfilled" && Array.isArray(kRes.value.data) && kRes.value.data.length > 0) {
        setKlines(
          kRes.value.data.map((bar, idx) => ({
            time:
              typeof bar.open_time_ms === "number"
                ? Math.floor(bar.open_time_ms / 1000)
                : Math.floor(Date.now() / 1000) - (60 - idx) * 900,
            open: Number(bar.open ?? 0),
            high: Number(bar.high ?? 0),
            low: Number(bar.low ?? 0),
            close: Number(bar.close ?? 0),
          }))
        );
      }
      if (obRes.status === "fulfilled") {
        let cumBid = 0;
        const bids: DepthLevel[] = obRes.value.data.bids.map((b) => {
          cumBid += b.size;
          return { price: b.price, size: b.size, total: Number(cumBid.toFixed(3)) };
        });
        let cumAsk = 0;
        const asks: DepthLevel[] = obRes.value.data.asks.map((a) => {
          cumAsk += a.size;
          return { price: a.price, size: a.size, total: Number(cumAsk.toFixed(3)) };
        });
        setDepthData({ bids, asks });
      }
      if (trRes.status === "fulfilled" && Array.isArray(trRes.value.data)) {
        setTradesData(trRes.value.data);
      }
    };
    void loadPublicMarket();
    return () => {
      cancelled = true;
    };
  }, [apiClient, selectedSymbol]);

  const applyWorkspaceSnapshot = useCallback((wsData: Record<string, unknown>) => {
    const rawOpen = Array.isArray(wsData.open_orders)
      ? (wsData.open_orders as Array<Record<string, unknown>>)
      : [];
    const rawHist = Array.isArray(wsData.order_history)
      ? (wsData.order_history as Array<Record<string, unknown>>)
      : [];
    const seen = new Set<string>();
    const combined: TerminalOrderItem[] = [];
    for (const o of [...rawOpen, ...rawHist]) {
      const idVal = asStr(o.id ?? o.order_id);
      if (!idVal || seen.has(idVal)) continue;
      seen.add(idVal);
      combined.push({
        id: idVal,
        symbol: asStr(o.symbol),
        exchange: asStr(o.exchange, "okx"),
        env: asStr(o.env, "demo"),
        side: asStr(o.side, "buy") === "sell" ? "sell" : "buy",
        orderType: asStr(o.order_type, "limit"),
        quantity: asStr(o.quantity ?? o.amount, "0"),
        price: asStr(o.price ?? o.average_price ?? o.stop_price, "0"),
        tp1Price: o.tp1_price ? asStr(o.tp1_price) : null,
        slPrice: o.sl_price ?? o.stop_price ? asStr(o.sl_price ?? o.stop_price) : null,
        liqPrice: null,
        marginUsdt: asStr(o.margin_usdt ?? o.estimated_margin_usdt, "0"),
        maxLossUsdt: asStr(o.max_loss_usdt, "0"),
        status: asStr(o.status, "open"),
        riskReason: asStr(o.risk_reason, "交易所真实同步"),
        isManual: Boolean(o.is_manual ?? false),
        sourceLabel: asStr(
          o.source_label,
          o.is_manual ? "👤 外部手动" : "⚡ 交易终端"
        ),
        dataSource: asStr(o.data_source, `${asStr(o.exchange, "okx")}_${asStr(o.env, "demo")}`),
      });
    }
    setOrders(combined);

    const rawPos = Array.isArray(wsData.positions)
      ? (wsData.positions as Array<Record<string, unknown>>)
      : [];
    setPositions(
      rawPos.map((p, idx) => ({
        id: asStr(p.id, `pos-${String(idx)}`),
        symbol: asStr(p.symbol),
        exchange: asStr(p.exchange, "okx"),
        env: asStr(p.env, "demo"),
        side: asStr(p.side, "long").toUpperCase(),
        size: asStr(p.size ?? p.contracts, "0"),
        entryPrice: asStr(p.entry_price, "0"),
        markPrice: asStr(p.mark_price, "0"),
        unrealizedPnl: asStr(p.unrealized_pnl ?? p.unrealized_pnl_usdt, "0"),
        leverage: asStr(p.leverage, "1"),
        isManual: Boolean(p.is_manual ?? false),
        source: asStr(p.source, p.is_manual ? "👤 外部手动" : "🤖 机器人"),
        dataSource: asStr(p.data_source, "exchange"),
      }))
    );
  }, []);

  const userStream = useConsoleChannel<UserStreamSnapshot>(
    accessToken && userId && userId !== "demo-user-001" ? `user:${userId}` : null,
    { mergeFn: mergeUserStreamEvent }
  );

  useEffect(() => {
    const d = userStream.data;
    if (!d || !accessToken || !Array.isArray(d.accounts) || d.accounts.length === 0) return;
    const streamPositions = d.accounts.flatMap((acc) => acc.positions ?? []);
    const streamOrders = d.accounts.flatMap((acc) => acc.open_orders ?? []);
    if (streamPositions.length > 0 || streamOrders.length > 0) {
      applyWorkspaceSnapshot({
        positions: streamPositions,
        open_orders: streamOrders,
        order_history: [],
      });
    }
  }, [accessToken, applyWorkspaceSnapshot, userStream.data]);

  const liveMarkByBase = useMemo(() => {
    const map = new Map<string, number>();
    for (const q of liveQuotes) {
      const b = q.symbol.split("/")[0]?.split("-")[0]?.toUpperCase();
      if (b && q.price > 0) map.set(b, q.price);
    }
    const curBase = selectedSymbol.split("/")[0]?.split("-")[0]?.toUpperCase();
    const activePx = activeTickerSub.data?.last ?? 0;
    if (curBase && Number.isFinite(activePx) && activePx > 0) {
      map.set(curBase, activePx);
    }
    return map;
  }, [activeTickerSub.data?.last, liveQuotes, selectedSymbol]);

  const livePositions = useMemo(() => {
    return positions.map((p) => {
      const baseCoin = (p.symbol.split("/")[0]?.split("-")[0] ?? "").toUpperCase();
      const liveMark = liveMarkByBase.get(baseCoin);
      const sz = Number(p.size);
      const ep = Number(p.entryPrice);
      if (!liveMark || liveMark <= 0 || ep <= 0 || sz <= 0) return p;
      const isShort = p.side === "SHORT" || p.side === "SELL";
      const upnl = (isShort ? ep - liveMark : liveMark - ep) * sz;
      return {
        ...p,
        markPrice: liveMark.toFixed(liveMark < 10 ? 4 : 2),
        unrealizedPnl: upnl.toFixed(2),
      };
    });
  }, [liveMarkByBase, positions]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    let cancelled = false;
    void Promise.allSettled([
      apiClient.listExchangeAccounts(),
      apiClient.getTerminalWorkspace(),
    ]).then(([accRes, wsRes]) => {
      if (cancelled) {
        return;
      }
      if (accRes.status === "fulfilled" && Array.isArray(accRes.value.data)) {
        const rawAccs = accRes.value.data;
        if (rawAccs.length > 0) {
          const matchIdx = rawAccs.findIndex((a) => {
            const ae = asStr(a.env, "demo").toLowerCase();
            return environment === "live" ? ae === "live" : ae !== "live";
          });
          const defaultIdx = matchIdx >= 0 ? matchIdx : 0;
          setAccounts(
            rawAccs.map((a, idx) => ({
              id: asStr(a.id),
              label: asStr(a.label ?? a.exchange, "Account"),
              exchange: asStr(a.exchange, "okx"),
              env: asStr(a.env, "demo"),
              enabled: idx === defaultIdx,
              ratioPct: idx === defaultIdx ? 100 : 0,
            }))
          );
        }
      }
      if (wsRes.status === "fulfilled") {
        applyWorkspaceSnapshot(wsRes.value.data);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient, applyWorkspaceSnapshot, environment]);

  const previewMetrics = useMemo(() => {
    const entry = orderType === "market" ? refPrice : Number(priceInput || refPrice);
    const sl = Number(slInput || 0);
    const lev = Math.max(1, Number(leverage || 1));
    let qty = Number(qtyInput || 0);
    if (sizeMode === "usdt" && entry > 0) {
      qty = Number((Number(usdtAmountInput || 0) / entry).toFixed(4));
    } else if (sizeMode === "risk_usdt" && sl > 0 && Math.abs(entry - sl) > 0) {
      qty = Number((Number(riskUsdtInput || 0) / Math.abs(entry - sl)).toFixed(4));
    } else if (sizeMode === "pct") {
      qty = Number(((10000 * 0.1 * lev) / Math.max(1, entry)).toFixed(4));
    }
    const notional = entry * qty;
    const margin = notional / lev;
    const maxLoss = sl > 0 ? Math.abs(entry - sl) * qty : margin;
    const liqPx =
      lev <= 1
        ? null
        : side === "buy"
          ? Math.max(0, entry * (1 - 1 / lev + 0.005))
          : entry * (1 + 1 / lev - 0.005);
    return {
      qty: Number.isFinite(qty) ? qty.toFixed(4) : "0.0000",
      margin: Number.isFinite(margin) ? margin.toFixed(2) : "0.00",
      maxLoss: Number.isFinite(maxLoss) ? maxLoss.toFixed(2) : "0.00",
      liqPx: liqPx !== null && Number.isFinite(liqPx) ? formatSmartPrice(liqPx) : "—",
    };
  }, [leverage, orderType, priceInput, qtyInput, refPrice, riskUsdtInput, side, sizeMode, slInput, usdtAmountInput]);

  // 终端资金跨账户智能诊断
  useEffect(() => {
    if (!accessToken) {
      setFundingDiag(null);
      return;
    }
    const enabledAcc = accounts.find((a) => a.enabled);
    const needed = Number(previewMetrics.margin) || Number(usdtAmountInput) || 0;
    if (!enabledAcc || needed <= 0) {
      setFundingDiag(null);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void apiClient
        .diagnoseFunding({
          required_usdt: needed,
          account_id: enabledAcc.id,
          environment: enabledAcc.env,
        })
        .then((res) => {
          if (!cancelled) setFundingDiag(res.data);
        })
        .catch(() => undefined);
    }, 350);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [accessToken, accounts, apiClient, previewMetrics.margin, usdtAmountInput]);

  useEffect(() => {
    setPageContext({
      route: "/terminal",
      title: "手动交易终端",
      symbol: selectedSymbol,
    });
  }, [selectedSymbol, setPageContext]);

  const handlePlaceOrder = useCallback(async () => {
    const activeAccounts = accounts.filter((a) => a.enabled && a.ratioPct > 0);
    if (activeAccounts.length === 0) {
      toast({ title: "请至少选择一个交易账户", variant: "error" });
      return;
    }
    setSubmitting(true);
    try {
      const apiBase = resolveRuntimeApiOrigin();
      if (accessToken) {
        const res = await fetch(`${apiBase}/api/v1/terminal/orders`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${accessToken}`,
          },
          body: JSON.stringify({
            accounts: activeAccounts.map((a) => ({
              exchange_account_id: a.id,
              ratio_pct: String(a.ratioPct),
            })),
            symbol: selectedSymbol,
            market_type: selectedSymbol.includes(":")
              ? selectedSymbol.includes(":26") || selectedSymbol.includes(":27")
                ? "delivery"
                : "linear_perp"
              : selectedSymbol.endsWith("-C") || selectedSymbol.endsWith("-P")
                ? "option"
                : "spot",
            side,
            order_type: orderType,
            quantity: previewMetrics.qty,
            price: orderType === "market" ? null : priceInput,
            reference_price: String(refPrice),
            leverage,
            sl_price: slInput || null,
            tp1_price: tp1Input || null,
            tp1_ratio_pct: "50",
            tp2_price: tp2Input || null,
            tp2_ratio_pct: "30",
            trailing_stop_pct: trailingStopPct || null,
          }),
        });
        if (!res.ok) {
          const err = (await res.json().catch(() => ({}))) as { message?: string };
          throw new Error(err.message ?? "LynxShield 风控拦截或下单失败");
        }
      }
      const totalRatio = activeAccounts.reduce((acc, a) => acc + a.ratioPct, 0);
      const newRows: TerminalOrderItem[] = activeAccounts.map((a) => ({
        id: `term-${String(Date.now())}-${a.id}`,
        symbol: selectedSymbol,
        exchange: a.exchange,
        env: environment === "live" ? "live" : a.env,
        side,
        orderType,
        quantity: ((Number(previewMetrics.qty) * a.ratioPct) / totalRatio).toFixed(4),
        price: orderType === "market" ? refPrice.toFixed(2) : priceInput,
        tp1Price: tp1Input || null,
        slPrice: slInput || null,
        liqPrice: previewMetrics.liqPx === "—" ? null : previewMetrics.liqPx,
        marginUsdt: ((Number(previewMetrics.margin) * a.ratioPct) / totalRatio).toFixed(2),
        maxLossUsdt: ((Number(previewMetrics.maxLoss) * a.ratioPct) / totalRatio).toFixed(2),
        status: "open",
        riskReason: "LynxShield 风控核准放行",
      }));
      setOrders((prev) => [...newRows, ...prev]);
      toast({
        title: `已提交 ${String(newRows.length)} 笔多账户联动委托`,
        description: `${selectedSymbol} ${side.toUpperCase()} 均已通过 LynxShield 审核`,
        variant: "success",
      });
    } catch (err) {
      toast({
        title: "下单被拒绝",
        description: err instanceof Error ? err.message : "请检查风控参数",
        variant: "error",
      });
    } finally {
      setSubmitting(false);
    }
  }, [
    accessToken,
    accounts,
    environment,
    leverage,
    orderType,
    previewMetrics,
    priceInput,
    toast,
    refPrice,
    selectedSymbol,
    side,
    slInput,
    tp1Input,
    tp2Input,
    trailingStopPct,
  ]);

  // 键盘快捷键：B 切换买入 / S 切换卖出 / Esc 全部撤单弹窗
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      const tag = (ev.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        if (ev.key === "Escape") {
          setCancelAllOpen(true);
        }
        return;
      }
      if (ev.key.toLowerCase() === "b") {
        setSide("buy");
        toast({ title: "快捷键 [B] 已切换为做多买入", variant: "info" });
      } else if (ev.key.toLowerCase() === "s") {
        setSide("sell");
        toast({ title: "快捷键 [S] 已切换为做空卖出", variant: "info" });
      } else if (ev.key === "Escape") {
        setCancelAllOpen(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [toast]);

  const handleChartDrag = useCallback(
    (kind: "tp" | "sl", newPrice: number) => {
      if (kind === "tp") {
        setTp1Input(String(newPrice));
      } else {
        setSlInput(String(newPrice));
      }
      const firstOpen = orders.find((o) => o.status === "open");
      if (accessToken && firstOpen) {
        void apiClient
          .dragAmendOrderTpSl(
            firstOpen.id,
            kind === "tp" ? { tp1_price: String(newPrice) } : { sl_price: String(newPrice) }
          )
          .catch((err: unknown) => {
            toast({
              title: "拖拽改价失败",
              description: errMsg(err, "请检查风控距离"),
              variant: "error",
            });
          });
      }
      setOrders((prev) =>
        prev.map((o, idx) =>
          idx === 0 && o.status === "open"
            ? { ...o, [kind === "tp" ? "tp1Price" : "slPrice"]: String(newPrice) }
            : o
        )
      );
    },
    [accessToken, apiClient, orders, toast]
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-bold text-[var(--lynx-text)]">手动智能交易终端</h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            全交易所实时搜索选币 · 人话 USDT/币数/比例换算 · 图上拖拽改止盈止损
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-0.5 text-[11px]">
            {(
              [
                { label: "现货", sym: "BTC/USDT" },
                { label: "合约", sym: "BTC/USDT:USDT" },
                { label: "期权", sym: "BTC-261225-95000-C" },
              ] as const
            ).map((mt) => {
              const isSelected =
                (mt.label === "现货" && !selectedSymbol.includes(":") && !selectedSymbol.endsWith("-C") && !selectedSymbol.endsWith("-P")) ||
                (mt.label === "合约" && selectedSymbol.includes(":")) ||
                (mt.label === "期权" && (selectedSymbol.endsWith("-C") || selectedSymbol.endsWith("-P")));
              return (
                <button
                  key={mt.label}
                  type="button"
                  onClick={() => {
                    syncedSymbolRef.current = "";
                    setSelectedSymbol(mt.sym);
                  }}
                  className={`rounded-md px-2.5 py-1 font-medium transition ${
                    isSelected ? "bg-[#00E5FF] text-[#0B0F17]" : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                  }`}
                >
                  {mt.label}
                </button>
              );
            })}
          </div>
          <div className="w-56">
            <SymbolSelector
              exchange={accounts[0]?.exchange ?? "okx"}
              marketType={
                selectedSymbol.endsWith("-C") || selectedSymbol.endsWith("-P")
                  ? "option"
                  : selectedSymbol.includes(":")
                    ? "linear_perp"
                    : "spot"
              }
              capitalUsdt={Number(usdtAmountInput) || 100}
              value={selectedSymbol}
              onChange={(sym, item) => {
                setSelectedSymbol(sym);
                if (item) {
                  setSelectedCatalogItem(item);
                  setPriceInput(String(item.price));
                }
              }}
              onItemResolved={(item) => {
                setSelectedCatalogItem(item);
              }}
            />
          </div>
          <Badge variant="info" className="hidden sm:inline-flex">
            <Keyboard className="mr-1 h-3 w-3" /> B 买 / S 卖 / Esc 撤单
          </Badge>
          <Button
            variant="danger"
            size="sm"
            onClick={() => {
              setCancelAllOpen(true);
            }}
          >
            一键撤销全部挂单
          </Button>
        </div>
      </div>

      {/* 手机端专属：热门币种 2 列栅格切换 + 图表 / 盘口 / 下单 三页签 */}
      <div className="space-y-2 md:hidden">
        <div className="grid grid-cols-2 gap-1.5">
          {(marketList.length > 0 ? marketList.slice(0, 4) : [{ symbol: selectedSymbol, price: refPrice, change24h: 0 }]).map((m) => (
            <button
              key={`mob-${m.symbol}`}
              type="button"
              onClick={() => {
                setSelectedSymbol(m.symbol);
                setPriceInput(String(m.price));
              }}
              className={`min-h-[44px] rounded-xl border px-3 py-1.5 text-left text-xs ${
                selectedSymbol === m.symbol
                  ? "border-[#00E5FF] bg-[#00E5FF]/15 text-[#00E5FF]"
                  : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/70 text-[var(--lynx-text)]"
              }`}
            >
              <div className="lynx-mono-num truncate font-bold">{m.symbol.replace(":USDT", "")}</div>
              <div className="lynx-mono-num text-[10px] text-[var(--lynx-text-muted)]">
                {formatSmartPrice(m.price)}
              </div>
            </button>
          ))}
        </div>
        <div className="grid grid-cols-3 gap-1.5 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/80 p-1">
          {[
            { id: "chart" as const, label: "K 线图表" },
            { id: "book" as const, label: "盘口成交" },
            { id: "order" as const, label: "快速下单" },
          ].map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => {
                setMobileTab(t.id);
              }}
              className={`min-h-[44px] rounded-lg text-xs font-bold transition ${
                mobileTab === t.id
                  ? "bg-[#00E5FF] text-[#0A0B0F]"
                  : "text-[var(--lynx-text-muted)]"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {/* 三栏交易主工作区 */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* 左栏：自选与全市场实时行情表（桌面及平板显示） */}
        <Card className="hidden md:block xl:col-span-3">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between">
              <CardTitle className="text-sm">实时行情</CardTitle>
              <Button
                size="sm"
                variant={watchlistOnly ? "primary" : "ghost"}
                onClick={() => {
                  setWatchlistOnly((v) => !v);
                }}
              >
                {watchlistOnly ? "仅自选" : "全市场"}
              </Button>
            </div>
          </CardHeader>
          <CardContent className="max-h-[540px] space-y-1 overflow-y-auto pr-1">
            {marketList.map((m) => {
              const selected = m.symbol === selectedSymbol;
              const starred = watchlist.includes(m.symbol);
              return (
                <div
                  key={m.symbol}
                  onClick={() => {
                    setSelectedSymbol(m.symbol);
                    setPriceInput(String(m.price));
                  }}
                  className={`flex min-h-[44px] cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-xs transition ${
                    selected ? "bg-[#00E5FF]/15 ring-1 ring-[#00E5FF]/40" : "hover:bg-white/5"
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-1.5">
                    <button
                      type="button"
                      aria-label={`收藏 ${m.symbol}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        setWatchlist((prev) =>
                          prev.includes(m.symbol)
                            ? prev.filter((x) => x !== m.symbol)
                            : [...prev, m.symbol]
                        );
                      }}
                      className={`inline-flex h-8 w-8 items-center justify-center rounded ${starred ? "text-amber-400" : "text-[var(--lynx-text-muted)]"}`}
                    >
                      ★
                    </button>
                    <span className="lynx-mono-num truncate font-medium text-[var(--lynx-text)]">
                      {m.symbol}
                    </span>
                  </div>
                  <div className="text-right font-mono">
                    <PriceText value={m.price} />
                    <div className="text-[10px]">
                      <PnLText value={m.change24h} suffix="%" />
                    </div>
                  </div>
                </div>
              );
            })}
          </CardContent>
        </Card>

        {/* 中栏：实时 K 线（支持拖拽 TP/SL）+ 深度 + 逐笔成交 */}
        <div
          className={`space-y-4 xl:col-span-6 ${
            mobileTab === "order" ? "hidden md:block" : "block"
          }`}
        >
          <Card className={mobileTab === "book" ? "hidden md:block" : "block"}>
            <CardHeader className="pb-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-3">
                  <CardTitle className="font-mono text-base">{selectedSymbol}</CardTitle>
                  <PriceText value={refPrice} className="text-lg font-bold" />
                </div>
                <span className="text-[11px] text-[#00E5FF]">拖动左侧 ⇅ TP / ⇅ SL 可直接改止盈止损</span>
              </div>
            </CardHeader>
            <CardContent>
              <KlineChart
                data={klines}
                latestBar={latestKlineBar}
                takeProfitPrice={tp1Input ? Number(tp1Input) : null}
                stopLossPrice={slInput ? Number(slInput) : null}
                liquidationPrice={previewMetrics.liqPx !== "—" ? Number(previewMetrics.liqPx) : null}
                onTpSlDrag={handleChartDrag}
                height={320}
              />
            </CardContent>
          </Card>

          <div
            className={`grid-cols-1 gap-4 md:grid md:grid-cols-2 ${
              mobileTab === "book" ? "grid" : "hidden"
            }`}
          >
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs uppercase tracking-wider text-[var(--lynx-text-muted)]">
                  买卖盘口挂单
                </CardTitle>
              </CardHeader>
              <CardContent>
                <OrderBook bids={depthData.bids} asks={depthData.asks} />
              </CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-xs uppercase tracking-wider text-[var(--lynx-text-muted)]">
                  最新实时成交
                </CardTitle>
              </CardHeader>
              <CardContent>
                <TradesTape trades={tradesData} />
              </CardContent>
            </Card>
          </div>
        </div>

        {/* 右栏：多账户切换/联动拆单 + 智能止盈止损下单面板 */}
        <Card
          className={`xl:col-span-3 ${
            mobileTab === "order" ? "block" : "hidden md:block"
          }`}
        >
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-sm">
              <Layers className="h-4 w-4 text-[#00E5FF]" /> 智能风控下单面板
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            {/* 多账户选择与比例配比 */}
            <div className="space-y-1.5 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2.5">
              <div className="font-medium text-[var(--lynx-text)]">选择下单账户（支持多户按比例同开）</div>
              {accounts.length === 0 ? (
                <div className="text-[11px] text-[var(--lynx-text-muted)]">
                  暂未绑定交易所账户，可前往“交易所 API”绑定，或去“新建机器人”用 10,000 模拟 U。
                </div>
              ) : (
                accounts.map((acc) => (
                  <div key={acc.id} className="flex min-h-[40px] items-center justify-between gap-2">
                    <label className="flex items-center gap-1.5 text-[var(--lynx-text)]">
                      <input
                        type="checkbox"
                        checked={acc.enabled}
                        onChange={(e) => {
                          setAccounts((prev) =>
                            prev.map((x) => (x.id === acc.id ? { ...x, enabled: e.target.checked } : x))
                          );
                        }}
                      />
                      <span className="truncate">{acc.label}</span>
                    </label>
                    <input
                      type="number"
                      inputMode="decimal"
                      min={0}
                      max={100}
                      value={acc.ratioPct}
                      onChange={(e) => {
                        setAccounts((prev) =>
                          prev.map((x) =>
                            x.id === acc.id ? { ...x, ratioPct: Number(e.target.value || 0) } : x
                          )
                        );
                      }}
                      className="lynx-mono-num min-h-[36px] w-16 rounded border border-[var(--lynx-glass-border)] bg-[var(--lynx-bg)] px-1.5 py-0.5 text-right text-[var(--lynx-text)]"
                    />
                  </div>
                ))
              )}
            </div>

            <div className="grid grid-cols-2 gap-2">
              <Button
                variant={side === "buy" ? "profit" : "ghost"}
                className="min-h-[44px]"
                onClick={() => {
                  setSide("buy");
                }}
              >
                看涨买入 / 做多
              </Button>
              <Button
                variant={side === "sell" ? "danger" : "ghost"}
                className="min-h-[44px]"
                onClick={() => {
                  setSide("sell");
                }}
              >
                看跌卖出 / 做空
              </Button>
            </div>

            <div className="grid grid-cols-3 gap-1">
              {(["limit", "market", "conditional"] as const).map((t) => (
                <Button
                  key={t}
                  size="sm"
                  className="min-h-[40px]"
                  variant={orderType === t ? "primary" : "ghost"}
                  onClick={() => {
                    setOrderType(t);
                  }}
                >
                  {t === "limit" ? "限价挂单" : t === "market" ? "市价秒成交" : "触发条件单"}
                </Button>
              ))}
            </div>

            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <TermTooltip term="Maker/Taker">
                  <span className="text-[var(--lynx-text-muted)]">委托价 (USDT)</span>
                </TermTooltip>
                <input
                  inputMode="decimal"
                  value={orderType === "market" ? formatSmartPrice(refPrice) : priceInput}
                  disabled={orderType === "market"}
                  onChange={(e) => {
                    setPriceInput(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 py-1.5 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <TermTooltip term="逐仓/全仓">
                  <span className="text-[var(--lynx-text-muted)]">杠杆倍数 (x)</span>
                </TermTooltip>
                <input
                  inputMode="decimal"
                  value={leverage}
                  onChange={(e) => {
                    setLeverage(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 py-1.5 text-[var(--lynx-text)]"
                />
              </label>
            </div>

            <div className="grid grid-cols-2 gap-1 sm:grid-cols-4">
              {(["usdt", "risk_usdt", "qty", "pct"] as const).map((m) => (
                <Button
                  key={m}
                  size="sm"
                  className="min-h-[38px]"
                  variant={sizeMode === m ? "secondary" : "ghost"}
                  onClick={() => {
                    setSizeMode(m);
                  }}
                >
                  {m === "usdt" ? "按金额 U" : m === "risk_usdt" ? "按亏损 U" : m === "qty" ? "按币数" : "按比例 %"}
                </Button>
              ))}
            </div>

            {sizeMode === "usdt" ? (
              <AmountUnitInput
                label="下单价值（自动按最小步长换算）"
                symbol={selectedSymbol}
                price={refPrice > 0 ? refPrice : 100}
                availableUsdt={fundingDiag?.active_available_usdt ?? 10000}
                stepSize={selectedCatalogItem?.step_size ?? "0.0001"}
                contractSize={selectedCatalogItem?.contract_size ?? "1"}
                isPerp={selectedSymbol.includes(":")}
                usdtValue={usdtAmountInput}
                onUsdtChange={(val) => {
                  setUsdtAmountInput(val);
                  if (refPrice > 0) {
                    setQtyInput((Number(val || 0) / refPrice).toFixed(4));
                  }
                }}
              />
            ) : sizeMode === "risk_usdt" ? (
              <label className="block space-y-1">
                <span className="text-[var(--lynx-text-muted)]">这笔单最多允许亏多少 (USDT)</span>
                <input
                  inputMode="decimal"
                  value={riskUsdtInput}
                  onChange={(e) => {
                    setRiskUsdtInput(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 py-1.5 text-[var(--lynx-text)]"
                />
              </label>
            ) : (
              <label className="block space-y-1">
                <span className="text-[var(--lynx-text-muted)]">下单数量</span>
                <input
                  inputMode="decimal"
                  value={qtyInput}
                  onChange={(e) => {
                    setQtyInput(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 py-1.5 text-[var(--lynx-text)]"
                />
              </label>
            )}

            {fundingDiag && !fundingDiag.sufficient ? (
              <div className="space-y-1.5 rounded-xl border border-amber-500/45 bg-amber-500/10 p-2.5 text-[11px]">
                <div className="flex items-start gap-1.5 text-amber-500">
                  <Coins className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{fundingDiag.human_message}</span>
                </div>
                <div className="flex flex-wrap gap-1.5 pl-5">
                  {fundingDiag.suggested_max_usdt > 5 ? (
                    <button
                      type="button"
                      onClick={() => {
                        setSizeMode("usdt");
                        setUsdtAmountInput(String(Math.floor(fundingDiag.suggested_max_usdt)));
                      }}
                      className="rounded bg-amber-500 px-2 py-0.5 font-semibold text-black"
                    >
                      调整为 {Math.floor(fundingDiag.suggested_max_usdt)} U
                    </button>
                  ) : null}
                  <Link href="/accounts" className="underline text-[#00E5FF]">
                    去划转资金 →
                  </Link>
                </div>
              </div>
            ) : null}

            {/* 分批止盈与止损 / 移动止损 */}
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-[#EA3943]">止损保护价</span>
                <input
                  inputMode="decimal"
                  value={slInput}
                  onChange={(e) => {
                    setSlInput(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[40px] w-full rounded-lg border border-[#EA3943]/35 bg-[var(--lynx-surface)] px-2 py-1 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#16C784]">第一批止盈 (50%)</span>
                <input
                  inputMode="decimal"
                  value={tp1Input}
                  onChange={(e) => {
                    setTp1Input(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[40px] w-full rounded-lg border border-[#16C784]/35 bg-[var(--lynx-surface)] px-2 py-1 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#16C784]">第二批止盈 (30%)</span>
                <input
                  inputMode="decimal"
                  value={tp2Input}
                  onChange={(e) => {
                    setTp2Input(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[40px] w-full rounded-lg border border-[#16C784]/35 bg-[var(--lynx-surface)] px-2 py-1 text-[var(--lynx-text)]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#00E5FF]">尾仓追踪回撤%</span>
                <input
                  inputMode="decimal"
                  value={trailingStopPct}
                  onChange={(e) => {
                    setTrailingStopPct(e.target.value);
                  }}
                  className="lynx-mono-num min-h-[40px] w-full rounded-lg border border-[#00E5FF]/35 bg-[var(--lynx-surface)] px-2 py-1 text-[var(--lynx-text)]"
                />
              </label>
            </div>

            {/* 下单前风控与强平预估 */}
            <div className="space-y-1.5 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/70 p-2.5 font-mono text-[11px]">
              <div className="flex justify-between">
                <span className="text-[var(--lynx-text-muted)]">计算开仓量</span>
                <span className="text-[var(--lynx-text)]">{previewMetrics.qty}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-[var(--lynx-text-muted)]">需要保证金</span>
                <span className="text-[var(--lynx-text)]">{previewMetrics.margin} USDT</span>
              </div>
              <div className="flex justify-between">
                <TermTooltip term="强平价">
                  <span className="text-[var(--lynx-text-muted)]">预估爆仓价</span>
                </TermTooltip>
                <span className="text-amber-500">{previewMetrics.liqPx}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-[var(--lynx-text-muted)]">触发止损最多亏</span>
                <span className="text-[#EA3943]">-{previewMetrics.maxLoss} USDT</span>
              </div>
            </div>

            <Button
              variant={side === "buy" ? "profit" : "danger"}
              className="min-h-[44px] w-full"
              disabled={submitting}
              onClick={() => void handlePlaceOrder()}
            >
              <ShieldAlert className="mr-1.5 h-4 w-4" />
              {submitting ? "风控检测中..." : `风控核准并${side === "buy" ? "看涨做多" : "看跌做空"}`}
            </Button>
          </CardContent>
        </Card>
      </div>

      {/* 底部实时仓位/挂单/历史/成交 Tabs */}
      <Card>
        <CardContent className="pt-4">
          <Tabs defaultValue="open_orders">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <TabsList>
                <TabsTrigger value="positions">当前持仓 ({positions.length})</TabsTrigger>
                <TabsTrigger value="open_orders">
                  当前挂单 ({orders.filter((o) => o.status === "open").length})
                </TabsTrigger>
                <TabsTrigger value="history">历史订单 ({orders.length})</TabsTrigger>
                <TabsTrigger value="fills">成交记录</TabsTrigger>
              </TabsList>
              {accounts[0]?.id ? (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={syncingNow}
                  onClick={() => {
                    const firstAccountId = accounts[0]?.id;
                    if (!firstAccountId) return;
                    setSyncingNow(true);
                    void syncExchangeAccount(firstAccountId)
                      .then(() => apiClient.getTerminalWorkspace())
                      .then((ws) => {
                        applyWorkspaceSnapshot(ws.data);
                        toast({ title: "已从交易所同步最新持仓与挂单", variant: "success" });
                      })
                      .finally(() => {
                        setSyncingNow(false);
                      });
                  }}
                >
                  {syncingNow ? "同步中..." : "立即同步"}
                </Button>
              ) : null}
            </div>

            <TabsContent value="positions">
              {livePositions.length === 0 ? (
                <EmptyState
                  title="当前账户暂无交易所持仓"
                  description="机器人下单或您在交易所 App 手动开仓后，真实持仓与来源标记将秒级同步到这里。"
                />
              ) : (
                <div className="space-y-2 py-2 text-xs">
                  {livePositions.map((p) => (
                    <div
                      key={p.id}
                      className="flex flex-col justify-between gap-2 rounded-lg border border-[var(--lynx-glass-border)] px-3 py-2 font-mono sm:flex-row sm:items-center"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={p.side === "LONG" || p.side === "BUY" ? "profit" : "loss"}>
                          {p.side} · {p.leverage}x
                        </Badge>
                        <span>{p.symbol}</span>
                        <Badge variant="default">{p.exchange.toUpperCase()}</Badge>
                        <Badge variant={p.isManual ? "warning" : "purple"}>{p.source}</Badge>
                      </div>
                      <div className="flex flex-wrap items-center gap-3">
                        <span>数量 {p.size}</span>
                        <span>均价 {p.entryPrice}</span>
                        <span>标记 {p.markPrice}</span>
                        <span className={Number(p.unrealizedPnl) >= 0 ? "text-[#16C784]" : "text-[#EA3943]"}>
                          浮盈 {p.unrealizedPnl} U
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </TabsContent>

            <TabsContent value="open_orders">
              {orders.filter((o) => o.status === "open").length === 0 ? (
                <EmptyState
                  title="当前没有挂起的未成交委托"
                  description="使用右侧下单面板或在交易所 App 手动挂入限价/条件单，均会实时同步显示在此。"
                />
              ) : (
                <div className="space-y-2 py-2 text-xs">
                  {orders
                    .filter((o) => o.status === "open")
                    .map((o) => (
                      <div
                        key={o.id}
                        className="flex flex-col justify-between gap-2 rounded-lg border border-[var(--lynx-glass-border)] px-3 py-2 font-mono sm:flex-row sm:items-center"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant={o.side === "buy" ? "profit" : "loss"}>
                            {o.side === "buy" ? "买入 / 做多" : "卖出 / 做空"}
                          </Badge>
                          <span>{o.symbol}</span>
                          <Badge variant="default">{o.exchange.toUpperCase()}</Badge>
                          <Badge variant={o.isManual ? "warning" : "cyan"}>
                            {o.sourceLabel ?? (o.isManual ? "👤 外部手动" : "🤖 机器人")}
                          </Badge>
                        </div>
                        <div className="flex flex-wrap items-center gap-3 text-[var(--lynx-text)]">
                          <span>量 {o.quantity}</span>
                          <span>价 {o.price}</span>
                          <span className="text-[#16C784]">止盈 {o.tp1Price ?? "—"}</span>
                          <span className="text-[#EA3943]">止损 {o.slPrice ?? "—"}</span>
                        </div>
                      </div>
                    ))}
                </div>
              )}
            </TabsContent>

            <TabsContent value="history">
              {orders.length === 0 ? (
                <EmptyState title="暂无历史委托记录" description="下单或启动策略后的每笔委托记录都会永久保留方便复盘。" />
              ) : (
                <div className="space-y-1.5 py-2 text-xs font-mono text-[var(--lynx-text-muted)]">
                  {orders.map((o) => (
                    <div
                      key={o.id}
                      className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--lynx-glass-border)] py-2"
                    >
                      <span>
                        {o.symbol} · {o.side === "buy" ? "做多" : "做空"} · {o.quantity} @ {o.price}
                      </span>
                      <Badge variant={o.status === "open" ? "info" : "default"}>{o.status}</Badge>
                    </div>
                  ))}
                </div>
              )}
            </TabsContent>

            <TabsContent value="fills">
              <div className="flex items-center gap-2 py-4 text-xs text-[var(--lynx-text-muted)]">
                <Sparkles className="h-4 w-4 text-[#00E5FF]" />
                <span>私有数据流已就绪，每笔成交会自动记入“交易日记”方便复盘。</span>
              </div>
            </TabsContent>
          </Tabs>
        </CardContent>
      </Card>

      <ConfirmDangerDialog
        open={cancelAllOpen}
        onClose={() => {
          setCancelAllOpen(false);
        }}
        title="确认撤掉全部未成交挂单"
        description="点确认后将立即取消终端中所有还在排队的限价/条件委托。"
        consequences={[
          `当前预计取消 ${String(orders.filter((o) => o.status === "open").length)} 笔活跃挂单`,
          "已成交的持仓不受影响，仅清理排队中的未成交委托",
        ]}
        confirmPhrase="CANCEL ALL"
        onConfirm={() => {
          setCancelAllOpen(false);
          if (accessToken) {
            void apiClient
              .cancelAllTerminalOrders(true)
              .then(() => {
                setOrders((prev) =>
                  prev.map((o) => (o.status === "open" ? { ...o, status: "canceled" } : o))
                );
                toast({ title: "已撤销全部活跃挂单", variant: "warning" });
              })
              .catch((err: unknown) => {
                toast({
                  title: "全撤失败",
                  description: errMsg(err, "请重试"),
                  variant: "error",
                });
              });
          } else {
            setOrders((prev) => prev.map((o) => (o.status === "open" ? { ...o, status: "canceled" } : o)));
            toast({ title: "已撤销全部活跃挂单", variant: "warning" });
          }
        }}
      />
    </div>
  );
}
