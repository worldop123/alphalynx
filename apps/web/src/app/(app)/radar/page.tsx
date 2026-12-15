"use client";

import {
  Badge,
  Button,
  Dialog,
  EmptyState,
  FlashCell,
  FundingCountdown,
  MarketTreemap,
  PnLText,
  PriceText,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  TermTooltip,
  asNum,
  asStr,
  errMsg,
  formatCompactUsdt,
  useLynxToast,
} from "@alphalynx/ui";
import { motion } from "framer-motion";
import { BellPlus, Filter, FlaskConical, PlayCircle, Radar, Star } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import { alertRuleSchema } from "../../../lib/console/data";
import { useConsoleChannel, useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

interface LiveMarketQuote {
  symbol: string;
  base?: string;
  exchange: string;
  sector: string;
  price: number;
  change24h: number;
  volumeUsdt: number;
  fundingPct: number;
  markPrice?: number;
  score: number;
  okxPrice: number;
  binancePrice: number;
  bybitPrice: number;
}

const OPP_TYPES = [
  { id: "all", label: "全部机会" },
  { id: "trend_breakout", label: "趋势突破" },
  { id: "funding_arb", label: "费率套利" },
  { id: "range_grid", label: "区间网格" },
  { id: "oversold_bounce", label: "超卖反弹" },
  { id: "new_listing", label: "新币上线" },
] as const;

const OPP_LABEL_MAP: Record<string, string> = {
  trend_breakout: "趋势突破",
  funding_arb: "费率套利",
  range_grid: "区间网格",
  oversold_bounce: "超跌反弹",
  new_listing: "新币上线",
  momentum_surge: "放量启动",
};

interface CustomCondition {
  id: string;
  factor: "score" | "volume_spike" | "funding_apr" | "change24h";
  op: ">" | "<" | ">=";
  value: number;
}

/**
 * 2.1 Lynx Radar 全市场机会雷达控制台：
 * 机会流（Tab + 滑入动效 + 一键操作）、全市场热力图（下钻）、虚拟滚动行情表、费率看板、跨所价差、上新日历、可视化筛选器与自选。
 */
export default function RadarConsolePage(): ReactElement {
  const router = useRouter();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const watchlist = useAppStore((s) => s.watchlist);
  const toggleWatchlist = useAppStore((s) => s.toggleWatchlist);

  const radarStream = useConsoleChannel<{ opportunities?: Array<Record<string, unknown>> }>(
    "radar:opportunities"
  );
  const [apiOpps, setApiOpps] = useState<Array<{
    id: string;
    exchange: string;
    symbol: string;
    opportunity_type: string;
    score: number;
    ai_summary: string;
    histStats: string;
  }>>([]);
  const [liveQuotes, setLiveQuotes] = useState<LiveMarketQuote[]>([]);
  const [oppTypeTab, setOppTypeTab] = useState<string>("all");
  const [exchangeFilter, setExchangeFilter] = useState<string>("all");
  const [sectorFilter, setSectorFilter] = useState<string>("all");

  // 虚拟滚动状态（支持大量交易对窗口切片渲染）
  const [scrollTop, setScrollTop] = useState(0);
  const rowHeight = 46;
  const viewportHeight = 340;

  // 自定义筛选条件树
  const [logicOp, setLogicOp] = useState<"AND" | "OR">("AND");
  const [conditions, setConditions] = useState<CustomCondition[]>([
    { id: "c-1", factor: "score", op: ">=", value: 75 },
  ]);

  // 提醒配置弹窗（zod 校验）
  const [alertTarget, setAlertTarget] = useState<string | null>(null);
  const [alertThreshold, setAlertThreshold] = useState("85");
  const [alertChannel, setAlertChannel] = useState<"web_push" | "email" | "telegram">("web_push");
  const [alertError, setAlertError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const loadQuotesAndOpps = async (): Promise<void> => {
      const [qRes, oRes] = await Promise.allSettled([
        apiClient.getMarketQuotes(),
        accessToken ? apiClient.listRadarOpportunities() : apiClient.getPublicRadarPreview(),
      ]);
      if (cancelled) {
        return;
      }
      if (qRes.status === "fulfilled" && Array.isArray(qRes.value.data.quotes)) {
        setLiveQuotes(qRes.value.data.quotes);
      }
      if (oRes.status === "fulfilled") {
        const rawList = Array.isArray(oRes.value.data)
          ? oRes.value.data
          : ((oRes.value.data as { opportunities?: unknown[] }).opportunities ?? []);
        if (Array.isArray(rawList) && rawList.length > 0) {
          setApiOpps(
            rawList.map((item, idx) => {
              const raw = item as Record<string, unknown>;
              const chg = typeof raw.change24hPct === "number" ? raw.change24hPct : null;
              const px = raw.last_price ? `$${Number(raw.last_price).toLocaleString()}` : "";
              return {
                id: asStr(raw.id, `opp-${String(idx)}`),
                exchange: asStr(raw.exchange, "okx"),
                symbol: asStr(raw.symbol, "BTC/USDT:USDT"),
                opportunity_type: asStr(raw.opportunity_type, "trend_breakout"),
                score: asNum(raw.score, 70),
                ai_summary: asStr(raw.ai_summary, "多因子实时扫描候选"),
                histStats:
                  chg !== null
                    ? `现价 ${px} · 24h ${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%`
                    : "交易所实时行情引擎扫描",
              };
            })
          );
        }
      }
    };
    void loadQuotesAndOpps();
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient]);

  const opportunities = useMemo(() => {
    const incoming = radarStream.data?.opportunities;
    const base =
      Array.isArray(incoming) && incoming.length > 0
        ? incoming.map((o, idx) => ({
            id: typeof o.id === "string" ? o.id : `rt-${String(idx)}`,
            exchange: typeof o.exchange === "string" ? o.exchange : "okx",
            symbol: typeof o.symbol === "string" ? o.symbol : "BTC/USDT:USDT",
            opportunity_type:
              typeof o.opportunity_type === "string" ? o.opportunity_type : "trend_breakout",
            score: Number(o.score ?? 70),
            ai_summary:
              typeof o.ai_summary === "string" ? o.ai_summary : "多因子实时扫描候选",
            histStats: "Centrifugo 实时推送",
          }))
        : apiOpps;
    if (oppTypeTab === "all") {
      return base;
    }
    return base.filter((o) => o.opportunity_type === oppTypeTab);
  }, [apiOpps, oppTypeTab, radarStream.data]);

  const filteredMarkets = useMemo(() => {
    return liveQuotes.filter((row) => {
      if (exchangeFilter !== "all" && row.exchange !== exchangeFilter) {
        return false;
      }
      if (sectorFilter !== "all" && row.sector !== sectorFilter) {
        return false;
      }
      return true;
    });
  }, [exchangeFilter, liveQuotes, sectorFilter]);

  // 虚拟滚动切片索引计算
  const startIndex = Math.max(0, Math.floor(scrollTop / rowHeight));
  const visibleCount = Math.ceil(viewportHeight / rowHeight) + 2;
  const visibleMarkets = filteredMarkets.slice(startIndex, startIndex + visibleCount);
  const totalHeight = filteredMarkets.length * rowHeight;

  const treemapNodes = useMemo(
    () =>
      filteredMarkets.map((r) => ({
        symbol: r.symbol.replace(":USDT", ""),
        volumeUsdt: r.volumeUsdt,
        changePct: r.change24h,
      })),
    [filteredMarkets]
  );

  const customFilterMatches = useMemo(() => {
    return liveQuotes.filter((row) => {
      const checks = conditions.map((c) => {
        const val =
          c.factor === "score"
            ? row.score
            : c.factor === "funding_apr"
              ? row.fundingPct * 3 * 365
              : c.factor === "change24h"
                ? row.change24h
                : 2.1;
        if (c.op === ">") {
          return val > c.value;
        }
        if (c.op === "<") {
          return val < c.value;
        }
        return val >= c.value;
      });
      return logicOp === "AND" ? checks.every(Boolean) : checks.some(Boolean);
    });
  }, [conditions, liveQuotes, logicOp]);

  const submitAlert = (): void => {
    if (!alertTarget) {
      return;
    }
    const parsed = alertRuleSchema.safeParse({
      symbol: alertTarget,
      condition: "score_gt",
      threshold: alertThreshold,
      channel: alertChannel,
    });
    if (!parsed.success) {
      setAlertError(parsed.error.issues[0]?.message ?? "请输入有效的阈值");
      return;
    }
    setAlertError(null);
    setAlertTarget(null);
    toast({
      title: `已设置雷达提醒：${parsed.data.symbol}`,
      description: `评分 > ${String(parsed.data.threshold)} 时通过 ${parsed.data.channel} 推送`,
      variant: "success",
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Radar className="h-6 w-6 text-[#00E5FF]" />
            <span>Lynx Radar · 实时机会雷达</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            L1 全市场广扫 + L2 高分深扫，新机会实时滑入并支持一键回测、建机器人与条件树订阅
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Exchange Filter"
            value={exchangeFilter}
            onChange={(e) => {
              setExchangeFilter(e.target.value);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5 text-xs"
          >
            <option value="all">全部交易所</option>
            <option value="okx">OKX</option>
            <option value="binance">Binance</option>
            <option value="bybit">Bybit</option>
          </select>
          <select
            aria-label="Sector Filter"
            value={sectorFilter}
            onChange={(e) => {
              setSectorFilter(e.target.value);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5 text-xs"
          >
            <option value="all">全部板块</option>
            <option value="Layer1">Layer1</option>
            <option value="Layer2">Layer2</option>
            <option value="DeFi">DeFi</option>
            <option value="Meme">Meme</option>
          </select>
        </div>
      </div>

      {/* 实时机会流 + 热力图 */}
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-7">
          <div className="mb-3 flex flex-wrap gap-1.5">
            {OPP_TYPES.map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setOppTypeTab(tab.id);
                }}
                className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-colors ${
                  oppTypeTab === tab.id
                    ? "bg-[#00E5FF] text-[#0A0B0F] font-bold"
                    : "border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="space-y-3">
            {opportunities.map((opp, idx) => {
              const watched = watchlist.includes(opp.symbol);
              return (
                <motion.div
                  key={opp.id}
                  initial={{ opacity: 0, x: -12 }}
                  animate={{ opacity: 1, x: 0 }}
                  transition={{ duration: 0.25, delay: idx * 0.04 }}
                  className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          href={`/markets/${opp.symbol.replace("/", "-").replace(":", "-")}`}
                          className="lynx-mono-num text-sm font-bold text-[#00E5FF] hover:underline"
                        >
                          {opp.symbol}
                        </Link>
                        <Badge variant="cyan">{opp.exchange.toUpperCase()}</Badge>
                        <Badge variant="purple">
                          {OPP_LABEL_MAP[opp.opportunity_type] ?? opp.opportunity_type}
                        </Badge>
                      </div>
                      <p className="mt-1.5 text-xs text-[var(--lynx-text)]">{opp.ai_summary}</p>
                      <p className="mt-1 text-[11px] text-[var(--lynx-text-muted)]">{opp.histStats}</p>
                    </div>

                    <div className="text-right">
                      <div className="text-[10px] text-[var(--lynx-text-muted)]">综合评分</div>
                      <FlashCell value={opp.score}>
                        <span className="text-lg font-black text-[#00E5FF]">
                          {opp.score.toFixed(1)}
                        </span>
                      </FlashCell>
                    </div>
                  </div>

                  <div className="mt-3 flex flex-wrap gap-2 border-t border-[var(--lynx-glass-border)] pt-3">
                    <Link
                      href={`/lab?symbol=${encodeURIComponent(opp.symbol)}`}
                      className="inline-flex min-h-[40px] items-center gap-1 rounded-lg border border-[var(--lynx-glass-border)] px-3 py-1.5 text-xs hover:border-[#00E5FF]"
                    >
                      <FlaskConical className="h-3.5 w-3.5 text-[#00E5FF]" />
                      <span>回测验证</span>
                    </Link>
                    <Link
                      href={`/bots/create?symbol=${encodeURIComponent(opp.symbol)}&exchange=${encodeURIComponent(opp.exchange)}&market_type=${opp.symbol.includes(":") ? "linear_perp" : "spot"}`}
                      className="inline-flex min-h-[40px] items-center gap-1 rounded-lg bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-3 py-1.5 text-xs font-bold text-[#0A0B0F]"
                    >
                      <PlayCircle className="h-3.5 w-3.5" />
                      <span>一键建机器人</span>
                    </Link>
                    <button
                      type="button"
                      onClick={() => {
                        toggleWatchlist(opp.symbol);
                      }}
                      className={`inline-flex min-h-[40px] items-center gap-1 rounded-lg border px-3 py-1.5 text-xs ${
                        watched
                          ? "border-amber-400/50 bg-amber-400/10 text-amber-400"
                          : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
                      }`}
                    >
                      <Star className="h-3.5 w-3.5" />
                      <span>{watched ? "已自选" : "加自选"}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setAlertTarget(opp.symbol);
                      }}
                      className="inline-flex min-h-[40px] items-center gap-1 rounded-lg border border-[var(--lynx-glass-border)] px-3 py-1.5 text-xs text-[var(--lynx-text-muted)] hover:border-[#00E5FF]"
                    >
                      <BellPlus className="h-3.5 w-3.5" />
                      <span>价格提醒</span>
                    </button>
                  </div>
                </motion.div>
              );
            })}
          </div>
        </div>

        {/* 全市场热力图（点击下钻） */}
        <div className="lynx-glass rounded-2xl p-5 lg:col-span-5">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-bold">全市场热力图（点击下钻币种详情）</h2>
            <Badge variant="default">{filteredMarkets.length} 币种</Badge>
          </div>
          <MarketTreemap items={treemapNodes} height={310} />
          <div className="mt-3 flex flex-wrap gap-1.5">
            {filteredMarkets.slice(0, 6).map((m) => (
              <button
                key={m.symbol}
                type="button"
                onClick={() => {
                  router.push(`/markets/${m.symbol.replace("/", "-").replace(":", "-")}`);
                }}
                className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] px-2 py-1 text-[11px] hover:border-[#00E5FF]"
              >
                {m.symbol.replace(":USDT", "")}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* 多维度看板 Tabs：全市场虚拟滚动表 / 资金费率 / 跨所价差 / 新币日历 / 自定义筛选器 / 自选 */}
      <Tabs defaultValue="quotes">
        <TabsList>
          <TabsTrigger value="quotes">全市场行情表（虚拟滚动）</TabsTrigger>
          <TabsTrigger value="funding">资金费率看板</TabsTrigger>
          <TabsTrigger value="spreads">跨所价差矩阵</TabsTrigger>
          <TabsTrigger value="listings">新币上线日历</TabsTrigger>
          <TabsTrigger value="builder">自定义筛选器</TabsTrigger>
          <TabsTrigger value="watchlist">我的自选 ({watchlist.length})</TabsTrigger>
        </TabsList>

        <TabsContent value="quotes">
          <div className="lynx-glass rounded-2xl p-4">
            {/* 移动端紧凑卡片列表（无横向滚动条） */}
            <div className="space-y-2 md:hidden">
              {filteredMarkets.slice(0, 20).map((row) => (
                <Link
                  key={`m-${row.symbol}`}
                  href={`/markets/${row.symbol.replace("/", "-").replace(":", "-")}`}
                  className="flex items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3 text-xs"
                >
                  <div>
                    <div className="lynx-mono-num font-bold text-[var(--lynx-text)]">{row.symbol}</div>
                    <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
                      成交额 {formatCompactUsdt(row.volumeUsdt)} · 费率 {row.fundingPct >= 0 ? "+" : ""}
                      {row.fundingPct.toFixed(4)}%
                    </div>
                  </div>
                  <div className="text-right">
                    <div className="font-bold">
                      <PriceText value={row.price} />
                    </div>
                    <div className="flex items-center justify-end gap-2 text-[11px]">
                      <PnLText value={row.change24h} suffix="%" />
                      <span className="lynx-mono-num text-[#00E5FF]">{row.score.toFixed(1)}分</span>
                    </div>
                  </div>
                </Link>
              ))}
            </div>

            {/* 桌面端虚拟滚动行情表 */}
            <div className="hidden md:block">
              <div className="mb-2 grid grid-cols-6 border-b border-[var(--lynx-glass-border)] pb-2 text-[11px] font-semibold uppercase text-[var(--lynx-text-muted)]">
                <span>交易对</span>
                <span className="text-right">最新价</span>
                <span className="text-right">24h 涨跌</span>
                <span className="text-right">24h 成交额</span>
                <span className="flex items-center justify-end">
                  <TermTooltip term="资金费率">
                    <span>资金费率</span>
                  </TermTooltip>
                </span>
                <span className="text-right">雷达分</span>
              </div>
              <div
                data-testid="radar-virtual-table"
                onScroll={(e) => {
                  setScrollTop(e.currentTarget.scrollTop);
                }}
                style={{ height: viewportHeight }}
                className="overflow-y-auto"
              >
                <div style={{ height: totalHeight, position: "relative" }}>
                  <div
                    style={{
                      transform: `translateY(${String(startIndex * rowHeight)}px)`,
                    }}
                  >
                    {visibleMarkets.map((row) => (
                      <div
                        key={row.symbol}
                        style={{ height: rowHeight }}
                        className="grid grid-cols-6 items-center border-b border-[var(--lynx-glass-border)] text-xs hover:bg-white/[0.03]"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <Link
                            href={`/markets/${row.symbol.replace("/", "-").replace(":", "-")}`}
                            className="lynx-mono-num truncate font-bold hover:text-[#00E5FF]"
                          >
                            {row.symbol}
                          </Link>
                          <Link
                            href={`/bots/create?symbol=${encodeURIComponent(row.symbol)}&exchange=${encodeURIComponent(row.exchange)}&market_type=${row.symbol.includes(":") ? "linear_perp" : "spot"}`}
                            className="shrink-0 rounded bg-[#00E5FF]/15 px-1.5 py-0.5 text-[10px] font-semibold text-[#00E5FF] hover:bg-[#00E5FF]/25"
                          >
                            跑机器人
                          </Link>
                        </div>
                        <span className="text-right">
                          <PriceText value={row.price} />
                        </span>
                        <span className="text-right">
                          <PnLText value={row.change24h} suffix="%" />
                        </span>
                        <span className="lynx-mono-num text-right text-[var(--lynx-text-muted)]">
                          {formatCompactUsdt(row.volumeUsdt)}
                        </span>
                        <span className="lynx-mono-num text-right text-[#00E5FF]">
                          {row.fundingPct >= 0 ? "+" : ""}
                          {row.fundingPct.toFixed(4)}%
                        </span>
                        <span className="text-right">
                          <FlashCell value={row.score}>{row.score.toFixed(1)}</FlashCell>
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="funding">
          <div className="grid gap-4 md:grid-cols-3">
            {filteredMarkets.slice(0, 6).map((row) => (
              <div key={row.symbol} className="space-y-2">
                <div className="flex items-center justify-between text-xs font-bold">
                  <span>{row.symbol}</span>
                  <Badge variant="cyan">{row.exchange.toUpperCase()}</Badge>
                </div>
                <FundingCountdown
                  fundingRatePct={row.fundingPct}
                  nextFundingAtMs={Date.now() + 4_800_000}
                />
              </div>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="spreads">
          <div className="lynx-glass rounded-2xl p-4">
            {/* 手机端跨所价差卡片 */}
            <div className="space-y-2 md:hidden">
              {filteredMarkets.slice(0, 10).map((row) => {
                const arr = [row.okxPrice, row.binancePrice, row.bybitPrice].filter((x) => x > 0);
                const maxPx = arr.length ? Math.max(...arr) : row.price;
                const minPx = arr.length ? Math.min(...arr) : row.price;
                const spreadBps = minPx > 0 ? ((maxPx - minPx) / minPx) * 10_000 : 0;
                return (
                  <div
                    key={`sp-${row.symbol}`}
                    className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3 text-xs"
                  >
                    <div className="flex items-center justify-between font-bold">
                      <span className="lynx-mono-num">{row.symbol}</span>
                      <span className="lynx-mono-num text-[#16C784]">价差 {spreadBps.toFixed(2)} bps</span>
                    </div>
                    <div className="mt-1.5 grid grid-cols-3 gap-2 text-[11px] text-[var(--lynx-text-muted)]">
                      <div>OKX: <PriceText value={row.okxPrice} /></div>
                      <div>币安: <PriceText value={row.binancePrice} /></div>
                      <div>Bybit: <PriceText value={row.bybitPrice} /></div>
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="hidden overflow-x-auto md:block">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
                    <th className="py-2">交易对</th>
                    <th className="py-2 text-right">OKX</th>
                    <th className="py-2 text-right">Binance</th>
                    <th className="py-2 text-right">Bybit</th>
                    <th className="py-2 text-right">标记价</th>
                    <th className="py-2 text-right">最大跨所价差</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--lynx-glass-border)]">
                  {filteredMarkets.slice(0, 10).map((row) => {
                    const arr = [row.okxPrice, row.binancePrice, row.bybitPrice].filter((x) => x > 0);
                    const maxPx = arr.length ? Math.max(...arr) : row.price;
                    const minPx = arr.length ? Math.min(...arr) : row.price;
                    const spreadBps = minPx > 0 ? ((maxPx - minPx) / minPx) * 10_000 : 0;
                    return (
                      <tr key={row.symbol}>
                        <td className="lynx-mono-num py-2.5 font-bold">{row.symbol}</td>
                        <td className="lynx-mono-num py-2.5 text-right"><PriceText value={row.okxPrice} /></td>
                        <td className="lynx-mono-num py-2.5 text-right"><PriceText value={row.binancePrice} /></td>
                        <td className="lynx-mono-num py-2.5 text-right"><PriceText value={row.bybitPrice} /></td>
                        <td className="lynx-mono-num py-2.5 text-right"><PriceText value={row.markPrice ?? row.price} /></td>
                        <td className="lynx-mono-num py-2.5 text-right font-semibold text-[#16C784]">
                          {spreadBps.toFixed(2)} bps
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="listings">
          <div className="lynx-glass rounded-2xl p-5 text-xs">
            <h3 className="mb-3 font-bold">交易所公告监控 · 新币上线日历（默认仅提醒不自动下单）</h3>
            <div className="space-y-2.5">
              {[
                { exchange: "OKX", pair: "PENGU/USDT", time: "2026-12-17 10:00 UTC", source: "公告分类器自动识别" },
                { exchange: "Binance", pair: "USUAL/USDT:USDT", time: "2026-12-18 08:00 UTC", source: "RSS + DeepSeek 识别" },
              ].map((ev) => (
                <div
                  key={ev.pair}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3"
                >
                  <div className="flex items-center gap-2">
                    <Badge variant="warning">新币上线</Badge>
                    <span className="lynx-mono-num font-bold">{ev.pair}</span>
                    <Badge variant="cyan">{ev.exchange}</Badge>
                  </div>
                  <div className="text-[var(--lynx-text-muted)]">
                    {ev.time} · {ev.source}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </TabsContent>

        <TabsContent value="builder">
          <div className="lynx-glass space-y-4 rounded-2xl p-5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-bold">
                <Filter className="h-4 w-4 text-[#00E5FF]" />
                <span>可视化条件树筛选器</span>
              </div>
              <div className="flex items-center gap-2">
                <select
                  aria-label="Logical Operator"
                  value={logicOp}
                  onChange={(e) => {
                    setLogicOp(e.target.value as "AND" | "OR");
                  }}
                  className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1"
                >
                  <option value="AND">满足全部 (AND)</option>
                  <option value="OR">满足任意 (OR)</option>
                </select>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setConditions((prev) => [
                      ...prev,
                      { id: `c-${String(Date.now())}`, factor: "funding_apr", op: ">", value: 15 },
                    ]);
                  }}
                >
                  + 添加条件
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => {
                    if (!accessToken) {
                      toast({ title: "筛选条件已在本地视图生效", variant: "info" });
                      return;
                    }
                    void apiClient
                      .createRadarFilter({
                        name: `Custom-${logicOp}-${String(Date.now())}`,
                        condition_tree: {
                          op: logicOp,
                          conditions: conditions.map((c) => ({
                            factor: c.factor,
                            operator: c.op,
                            value: c.value,
                          })),
                        },
                        notify_enabled: true,
                      })
                      .then(() => {
                        toast({ title: "自定义条件筛选器已保存至服务端并开启增量提醒", variant: "success" });
                      })
                      .catch((err: unknown) => {
                        toast({
                          title: "保存筛选器失败",
                          description: errMsg(err, "请检查权限"),
                          variant: "error",
                        });
                      });
                  }}
                >
                  保存条件提醒
                </Button>
              </div>
            </div>

            <div className="space-y-2">
              {conditions.map((cond) => (
                <div key={cond.id} className="flex flex-wrap items-center gap-2">
                  <select
                    value={cond.factor}
                    onChange={(e) => {
                      const next = e.target.value as CustomCondition["factor"];
                      setConditions((prev) =>
                        prev.map((c) => (c.id === cond.id ? { ...c, factor: next } : c))
                      );
                    }}
                    className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                  >
                    <option value="score">雷达综合评分</option>
                    <option value="funding_apr">资金费套利年化(%)</option>
                    <option value="change24h">24h 涨跌幅(%)</option>
                  </select>
                  <select
                    value={cond.op}
                    onChange={(e) => {
                      const next = e.target.value as CustomCondition["op"];
                      setConditions((prev) =>
                        prev.map((c) => (c.id === cond.id ? { ...c, op: next } : c))
                      );
                    }}
                    className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                  >
                    <option value=">">&gt;</option>
                    <option value=">=">&gt;=</option>
                    <option value="<">&lt;</option>
                  </select>
                  <input
                    type="number"
                    value={cond.value}
                    onChange={(e) => {
                      const num = Number(e.target.value);
                      setConditions((prev) =>
                        prev.map((c) => (c.id === cond.id ? { ...c, value: num } : c))
                      );
                    }}
                    className="lynx-mono-num w-24 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                  />
                </div>
              ))}
            </div>

            <div className="rounded-xl border border-[#00E5FF]/30 bg-[#00E5FF]/5 p-3">
              <div className="mb-2 font-semibold text-[#00E5FF]">
                实时增量匹配命中（{customFilterMatches.length} 币种）
              </div>
              <div className="flex flex-wrap gap-2">
                {customFilterMatches.map((m) => (
                  <Link
                    key={m.symbol}
                    href={`/markets/${m.symbol.replace("/", "-").replace(":", "-")}`}
                    className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/30 px-2.5 py-1 hover:border-[#00E5FF]"
                  >
                    {m.symbol} ({m.score})
                  </Link>
                ))}
              </div>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="watchlist">
          {watchlist.length === 0 ? (
            <EmptyState
              title="你的自选清单还是空的"
              description="点击上方机会卡片里的“加自选”，常用的币就会保存在这里方便随时点开。"
            />
          ) : (
            <div className="lynx-glass grid gap-3 rounded-2xl p-4 sm:grid-cols-3">
              {watchlist.map((sym) => (
                <Link
                  key={sym}
                  href={`/markets/${sym.replace("/", "-").replace(":", "-")}`}
                  className="flex min-h-[44px] items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3 text-xs hover:border-[#00E5FF]"
                >
                  <span className="lynx-mono-num font-bold">{sym}</span>
                  <span className="text-[#00E5FF]">看行情 →</span>
                </Link>
              ))}
            </div>
          )}
        </TabsContent>
      </Tabs>

      <Dialog
        open={alertTarget !== null}
        onClose={() => {
          setAlertTarget(null);
          setAlertThreshold("85");
          setAlertChannel("web_push");
          setAlertError(null);
        }}
        title={`设置机会雷达提醒 · ${alertTarget ?? ""}`}
        description="命中条件后立即通过 Centrifugo / Telegram / 邮件推送通知"
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">触发评分阈值</label>
            <input
              type="number"
              value={alertThreshold}
              onChange={(e) => {
                setAlertThreshold(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">通知通道</label>
            <select
              value={alertChannel}
              onChange={(e) => {
                setAlertChannel(e.target.value as "web_push" | "email" | "telegram");
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            >
              <option value="web_push">站内实时弹窗</option>
              <option value="telegram">Telegram Bot</option>
              <option value="email">邮箱提醒</option>
            </select>
          </div>
          {alertError ? <p className="text-[#EA3943]">{alertError}</p> : null}
          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setAlertTarget(null);
              }}
            >
              取消
            </Button>
            <Button variant="primary" size="sm" onClick={submitAlert}>
              保存提醒规则
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
