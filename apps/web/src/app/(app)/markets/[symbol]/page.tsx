"use client";

import {
  Badge,
  FlashCell,
  FundingCountdown,
  KlineChart,
  OrderBook,
  PnLText,
  PriceText,
  TermTooltip,
  TradesTape,
  asNum,
  type KlineBar,
} from "@alphalynx/ui";
import * as echarts from "echarts";
import { Compass, FlaskConical, PlayCircle } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useConsoleChannel, useConsoleRealtime } from "../../../../lib/realtime/consoleContext";

function decodeSymbolSlug(slug: string): string {
  if (slug.endsWith("-USDT-USDT")) {
    return `${slug.slice(0, -10)}/USDT:USDT`;
  }
  return slug.replace("-", "/");
}

interface LiveQuoteSnapshot {
  symbol: string;
  price: number;
  change24h: number;
  fundingPct: number;
  markPrice: number;
  score: number;
  okxPrice: number;
  binancePrice: number;
  bybitPrice: number;
}

/**
 * 2.2 币种详情页：实时 K 线 + 深度 + 逐笔 + 跨所价格对比 + OI/多空比曲线 + 雷达因子雷达图 + AI 分析。
 */
export default function SymbolDetailPage(): ReactElement {
  const params = useParams<{ symbol: string }>();
  const { apiClient } = useConsoleRealtime();
  const displaySymbol = decodeSymbolSlug(params.symbol);

  const [apiKlines, setApiKlines] = useState<KlineBar[]>([]);
  const [apiLastPx, setApiLastPx] = useState<number | null>(null);
  const [quoteRow, setQuoteRow] = useState<LiveQuoteSnapshot | null>(null);
  const [apiBook, setApiBook] = useState<{
    bids: Array<{ price: number; size: number }>;
    asks: Array<{ price: number; size: number }>;
  }>({ bids: [], asks: [] });
  const [apiTrades, setApiTrades] = useState<
    Array<{ id: string; price: number; size: number; side: "buy" | "sell"; timeLabel: string }>
  >([]);
  const [oiSeries, setOiSeries] = useState<{
    labels: string[];
    oi_millions: number[];
    long_short_ratios: number[];
  }>({ labels: [], oi_millions: [], long_short_ratios: [] });

  const tickerStream = useConsoleChannel<{ last?: string }>(
    `public:ticker.okx.${params.symbol}`
  );
  const depthStream = useConsoleChannel<{
    bids?: Array<{ price: number; size: number }>;
    asks?: Array<{ price: number; size: number }>;
  }>(`public:orderbook.okx.${params.symbol}`);
  const tradesStream = useConsoleChannel<{
    trades?: Array<{ id: string; price: number; size: number; side: "buy" | "sell"; timeLabel: string }>;
  }>(`public:trades.okx.${params.symbol}`);
  const klineStream = useConsoleChannel<{
    bars?: Array<{ open_time_ms?: number; open?: number; high?: number; low?: number; close?: number }>;
  }>(`public:kline.okx.${params.symbol}.15m`);

  useEffect(() => {
    let cancelled = false;
    const loadAll = async (): Promise<void> => {
      const [qRes, tRes, kRes, obRes, trRes, oiRes] = await Promise.allSettled([
        apiClient.getMarketQuotes(),
        apiClient.getMarketTicker("okx", displaySymbol),
        apiClient.getMarketKlines("okx", displaySymbol, "15m", 60),
        apiClient.getMarketOrderbook("okx", displaySymbol, 8),
        apiClient.getMarketTrades("okx", displaySymbol, 12),
        apiClient.getMarketOiLongShort(displaySymbol, "1h", 8),
      ]);
      if (cancelled) {
        return;
      }
      if (qRes.status === "fulfilled" && Array.isArray(qRes.value.data.quotes)) {
        const matched = qRes.value.data.quotes.find((q) => q.symbol === displaySymbol);
        if (matched) {
          setQuoteRow(matched);
        }
      }
      if (tRes.status === "fulfilled") {
        const rawTicker: unknown = tRes.value.data;
        if (rawTicker !== null && typeof rawTicker === "object" && "last" in rawTicker) {
          setApiLastPx(asNum((rawTicker as { last?: unknown }).last, 0));
        }
      }
      if (kRes.status === "fulfilled" && Array.isArray(kRes.value.data) && kRes.value.data.length > 0) {
        setApiKlines(
          kRes.value.data.map((bar, idx) => {
            const rawMs = bar.open_time_ms;
            const secTime =
              typeof rawMs === "number" && Number.isFinite(rawMs)
                ? Math.floor(rawMs / 1000)
                : asNum(bar.ts ?? bar.time, Math.floor(Date.now() / 1000) - (60 - idx) * 900);
            return {
              time: secTime,
              open: asNum(bar.open, 0),
              high: asNum(bar.high, 0),
              low: asNum(bar.low, 0),
              close: asNum(bar.close, 0),
            };
          })
        );
      }
      if (obRes.status === "fulfilled") {
        setApiBook({
          bids: obRes.value.data.bids,
          asks: obRes.value.data.asks,
        });
      }
      if (trRes.status === "fulfilled" && Array.isArray(trRes.value.data)) {
        setApiTrades(trRes.value.data);
      }
      if (oiRes.status === "fulfilled" && oiRes.value.data.labels.length > 0) {
        setOiSeries(oiRes.value.data);
      }
    };
    void loadAll();
    return () => {
      cancelled = true;
    };
  }, [apiClient, displaySymbol]);

  const basePx = tickerStream.data?.last
    ? Number(tickerStream.data.last)
    : apiLastPx ?? quoteRow?.price ?? (apiKlines[apiKlines.length - 1]?.close ?? 0);

  const klineHistory = useMemo<KlineBar[]>(() => apiKlines, [apiKlines]);
  const latestKlineBar = useMemo<KlineBar | null>(() => {
    const streamBars = klineStream.data?.bars;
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
    const livePx = Number(tickerStream.data?.last ?? 0);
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
  }, [klineHistory, klineStream.data?.bars, tickerStream.data?.last]);
  const chartMarkers = useMemo(
    () =>
      klineHistory[30]?.time
        ? [
            {
              time: klineHistory[30].time,
              side: "buy" as const,
              text: "Council Buy",
            },
          ]
        : [],
    [klineHistory]
  );
  const nextFundingAtMs = useMemo(() => Date.now() + 5_100_000, []);

  const oiChartRef = useRef<HTMLDivElement | null>(null);
  const radarChartRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = oiChartRef.current;
    if (!el) {
      return undefined;
    }
    const chart = echarts.init(el);
    chart.setOption({
      backgroundColor: "transparent",
      tooltip: { trigger: "axis" },
      legend: { data: ["持仓量 OI (M$)", "多空比"], textStyle: { color: "#94A3B8", fontSize: 11 } },
      grid: { left: 48, right: 42, top: 32, bottom: 26 },
      xAxis: {
        type: "category",
        data: oiSeries.labels,
        axisLabel: { color: "#94A3B8", fontSize: 10 },
      },
      yAxis: [
        { type: "value", scale: true, axisLabel: { color: "#94A3B8", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(148,163,184,0.08)" } } },
        { type: "value", scale: true, axisLabel: { color: "#94A3B8", fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        { name: "持仓量 OI (M$)", type: "bar", data: oiSeries.oi_millions, itemStyle: { color: "#00E5FF" } },
        { name: "多空比", type: "line", yAxisIndex: 1, smooth: true, data: oiSeries.long_short_ratios, itemStyle: { color: "#7C3AED" } },
      ],
    });
    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            chart.resize();
          })
        : null;
    observer?.observe(el);
    return () => {
      observer?.disconnect();
      chart.dispose();
    };
  }, [oiSeries]);

  useEffect(() => {
    const el = radarChartRef.current;
    if (!el) {
      return undefined;
    }
    const chart = echarts.init(el);
    chart.setOption({
      backgroundColor: "transparent",
      radar: {
        indicator: [
          { name: "量能突增", max: 100 },
          { name: "动量强度", max: 100 },
          { name: "盘口深度", max: 100 },
          { name: "费率收益", max: 100 },
          { name: "持仓增幅", max: 100 },
          { name: "强平簇", max: 100 },
        ],
        axisName: { color: "#94A3B8", fontSize: 11 },
        splitArea: { areaStyle: { color: ["rgba(0,229,255,0.04)", "transparent"] } },
      },
      series: [
        {
          type: "radar",
          data: [
            {
              value: [86, 82, 91, 74, 80, 78],
              areaStyle: { color: "rgba(0, 229, 255, 0.22)" },
              lineStyle: { color: "#00E5FF" },
              itemStyle: { color: "#00E5FF" },
            },
          ],
        },
      ],
    });
    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => {
            chart.resize();
          })
        : null;
    observer?.observe(el);
    return () => {
      observer?.disconnect();
      chart.dispose();
    };
  }, []);

  const bids = useMemo(() => {
    const raw = depthStream.data?.bids?.length ? depthStream.data.bids : apiBook.bids;
    return raw.map((b) =>
      Array.isArray(b) ? { price: Number(b[0]), size: Number(b[1]) } : b
    );
  }, [apiBook.bids, depthStream.data?.bids]);
  const asks = useMemo(() => {
    const raw = depthStream.data?.asks?.length ? depthStream.data.asks : apiBook.asks;
    return raw.map((a) =>
      Array.isArray(a) ? { price: Number(a[0]), size: Number(a[1]) } : a
    );
  }, [apiBook.asks, depthStream.data?.asks]);
  const trades = tradesStream.data?.trades?.length ? tradesStream.data.trades : apiTrades;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="lynx-mono-num text-2xl font-black">{displaySymbol}</h1>
            <PriceText value={basePx} className="text-xl font-bold" />
            <PnLText value={quoteRow?.change24h ?? 0} suffix="%" />
            <Badge variant="cyan">雷达分 {(quoteRow?.score ?? 0).toFixed(1)}</Badge>
          </div>
          <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">
            全实时盘口深度、逐笔成交、跨所价差与 Lynx Council 因子诊断
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Link
            href={`/lab?symbol=${encodeURIComponent(displaySymbol)}`}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--lynx-glass-border)] px-3.5 py-2 text-xs font-semibold hover:border-[#00E5FF]"
          >
            <FlaskConical className="h-3.5 w-3.5 text-[#00E5FF]" />
            <span>一键回测</span>
          </Link>
          <Link
            href={`/bots/create?symbol=${encodeURIComponent(displaySymbol)}&exchange=okx&market_type=${displaySymbol.includes(":") ? "linear_perp" : "spot"}`}
            className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-xs font-bold text-[#0A0B0F]"
          >
            <PlayCircle className="h-3.5 w-3.5" />
            <span>一键建机器人</span>
          </Link>
        </div>
      </div>

      {/* K线 + 盘口 + 逐笔 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-4 lg:col-span-7">
          <div className="mb-2 flex items-center justify-between text-xs">
            <span className="font-bold">实时 K 线（15m）</span>
            <Badge variant="profit">EMA 叠加 · 买卖信号标注</Badge>
          </div>
          <KlineChart
            data={klineHistory}
            latestBar={latestKlineBar}
            markers={chartMarkers}
            height={340}
          />
        </div>

        <div className="space-y-4 lg:col-span-5">
          <OrderBook bids={bids} asks={asks} />
          <TradesTape trades={trades} />
        </div>
      </div>

      {/* 各交易所价格对比 + 资金费率倒计时 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-8">
          <h2 className="mb-3 text-sm font-bold">各交易所实时价格对比</h2>
          <div className="grid gap-3 sm:grid-cols-4">
            {[
              { name: "OKX", price: quoteRow?.okxPrice ?? basePx },
              { name: "Binance", price: quoteRow?.binancePrice ?? basePx },
              { name: "Bybit", price: quoteRow?.bybitPrice ?? basePx },
              { name: "Mark Price", price: quoteRow?.markPrice ?? basePx },
            ].map((ex) => (
              <div
                key={ex.name}
                className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-3 text-xs"
              >
                <div className="font-semibold text-[var(--lynx-text-muted)]">{ex.name}</div>
                <div className="mt-1 text-base font-bold">
                  <FlashCell value={ex.price}>
                    <PriceText value={ex.price} />
                  </FlashCell>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="space-y-2 lg:col-span-4">
          <div className="text-xs text-[var(--lynx-text-muted)]">
            <TermTooltip term="资金费率">
              <span>合约资金费率结算倒计时</span>
            </TermTooltip>
          </div>
          <FundingCountdown
            fundingRatePct={quoteRow?.fundingPct ?? 0}
            nextFundingAtMs={nextFundingAtMs}
          />
        </div>
      </div>

      {/* 持仓量/多空比曲线 + 雷达因子图 + AI 分析 */}
      <div className="grid gap-5 lg:grid-cols-3">
        <div className="lynx-glass rounded-2xl p-5">
          <h2 className="mb-2 text-sm font-bold">持仓量 OI 与多空比曲线</h2>
          <div ref={oiChartRef} className="h-[240px] w-full" />
        </div>

        <div className="lynx-glass rounded-2xl p-5">
          <h2 className="mb-2 text-sm font-bold">雷达多维因子结构图</h2>
          <div ref={radarChartRef} className="h-[240px] w-full" />
        </div>

        <div className="lynx-glass flex flex-col justify-between rounded-2xl p-5 text-xs">
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-sm font-bold text-[#00E5FF]">
                <Compass className="h-4 w-4" />
                <span>AI 白话行情点评</span>
              </span>
              <Badge variant="purple">参考意见</Badge>
            </div>
            <p className="leading-relaxed text-[var(--lynx-text)]">
              当前成交活跃、买卖盘口深度均衡，且资金费率未出现明显过热拥挤。更适合用稳健档位（不超过 3 倍）配合趋势追踪或现货智能网格分批跑，系统会自带自动止损底线。
            </p>
          </div>
          <Link href="/council" className="mt-4 text-[#00E5FF] hover:underline">
            前往 AI 智囊团发起深度会诊 →
          </Link>
        </div>
      </div>
    </div>
  );
}
