"use client";

import { useMemo, useState, type ReactElement } from "react";
import { Badge } from "./components/Badge";
import { Button } from "./components/Button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./components/Card";
import { DataTable, type DataTableColumn } from "./components/DataTable";
import { EmptyState, Skeleton, Stepper } from "./components/Feedback";
import { PnLText, PriceText } from "./components/FinanceText";
import { LynxLogo } from "./components/LynxLogo";
import { PageTransition } from "./components/Motion";
import { ConfirmDangerDialog, Dialog, Drawer } from "./components/Overlays";
import { DemoRibbon, FlashCell, LiveBadge, StaleGuard, TickerNumber } from "./components/Realtime";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./components/Tabs";
import { useLynxToast } from "./components/Toast";
import {
  DrawdownChart,
  MarketTreemap,
  MonthlyHeatmap,
  PieAllocation,
} from "./charts/EChartsSuite";
import { EquityCurve, type EquityCurvePoint } from "./charts/EquityCurve";
import { FundingCountdown } from "./charts/FundingCountdown";
import { KlineChart, type KlineBar } from "./charts/KlineChart";
import { OrderBook, TradesTape, type TapeTrade } from "./charts/OrderBookAndTrades";
import type { WsConnectionState } from "./ConnectionStatusPill";
import { LynxLocaleFallbackProvider, type UiLocale } from "./i18n";
import { StatCard } from "./StatCard";
import { ThemeToggle } from "./theme";
import { BRAND_TOKENS } from "./tokens";

interface DemoMarketRow {
  symbol: string;
  exchange: string;
  price: number;
  change24h: number;
  score: number;
}

const INITIAL_BARS: KlineBar[] = Array.from({ length: 42 }, (_, idx) => {
  const base = 93200 + idx * 55 + Math.sin(idx / 3) * 320;
  return {
    time: 1734134400 + idx * 3600,
    open: Number((base - 80).toFixed(2)),
    high: Number((base + 210).toFixed(2)),
    low: Number((base - 190).toFixed(2)),
    close: Number((base + (idx % 2 === 0 ? 110 : -45)).toFixed(2)),
  };
});

const INITIAL_EQUITY: EquityCurvePoint[] = Array.from({ length: 30 }, (_, i) => ({
  time: 1734134400 + i * 3600,
  value: Number((10000 + i * 78 + Math.cos(i / 2) * 140).toFixed(2)),
}));

const TABLE_ROWS: DemoMarketRow[] = [
  { symbol: "BTC/USDT:USDT", exchange: "OKX", price: 95420.5, change24h: 4.82, score: 89.4 },
  { symbol: "ETH/USDT:USDT", exchange: "Binance", price: 3425.1, change24h: 6.15, score: 84.1 },
  { symbol: "SOL/USDT:USDT", exchange: "OKX", price: 218.4, change24h: -2.35, score: 71.2 },
  { symbol: "ARB/USDT:USDT", exchange: "Bybit", price: 1.18, change24h: 9.4, score: 77.9 },
  { symbol: "DOGE/USDT:USDT", exchange: "Binance", price: 0.412, change24h: -1.12, score: 63.0 },
];

/**
 * AlphaLynx · 灵犀 /design 全组件交互式视觉规范预览页面（供 web 与 admin 共用）。
 */
export function DesignShowcase({
  locale,
  onLocaleChange,
}: {
  locale?: UiLocale;
  onLocaleChange?: (next: UiLocale) => void;
}): ReactElement {
  const { toast } = useLynxToast();
  const [localLocale, setLocalLocale] = useState<UiLocale>("zh-CN");
  const activeLocale = locale ?? localLocale;

  const [wsState, setWsState] = useState<WsConnectionState>("connected");
  const [livePrice, setLivePrice] = useState<number>(95420.5);
  const [liveEquity, setLiveEquity] = useState<number>(12480.35);
  const [latestBar, setLatestBar] = useState<KlineBar | null>(null);
  const [latestEq, setLatestEq] = useState<EquityCurvePoint | null>(null);
  const [staleForced, setStaleForced] = useState<boolean>(false);
  const [lastTickMs, setLastTickMs] = useState<number>(() => Date.now());
  const [trades, setTrades] = useState<TapeTrade[]>([
    { id: "t-1", price: 95420.5, size: 0.425, side: "buy", timeLabel: "02:18:04" },
    { id: "t-2", price: 95418.0, size: 0.12, side: "sell", timeLabel: "02:18:01" },
    { id: "t-3", price: 95419.5, size: 1.05, side: "buy", timeLabel: "02:17:58" },
  ]);

  const [dialogOpen, setDialogOpen] = useState(false);
  const [dangerOpen, setDangerOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);

  const emaOverlay = useMemo(
    () => [
      {
        id: "ema-9",
        name: "EMA 9",
        color: "#00E5FF",
        points: INITIAL_BARS.map((b) => ({ time: b.time, value: Number((b.close - 90).toFixed(2)) })),
      },
    ],
    []
  );

  const triggerRealtimeTick = (): void => {
    const delta = (Math.random() - 0.42) * 180;
    const nextPx = Number((livePrice + delta).toFixed(2));
    const nextEq = Number((liveEquity + delta * 0.4).toFixed(2));
    const last = INITIAL_BARS[INITIAL_BARS.length - 1];
    const nowSec = last ? last.time : Math.floor(Date.now() / 1000);
    setLivePrice(nextPx);
    setLiveEquity(nextEq);
    setLastTickMs(Date.now());
    setStaleForced(false);
    setLatestBar({
      time: nowSec,
      open: last?.open ?? nextPx - 50,
      high: Math.max(last?.high ?? nextPx, nextPx + 30),
      low: Math.min(last?.low ?? nextPx, nextPx - 30),
      close: nextPx,
    });
    setLatestEq({
      time: (INITIAL_EQUITY[INITIAL_EQUITY.length - 1]?.time ?? nowSec) + 3600,
      value: nextEq,
    });
    setTrades((prev) => [
      {
        id: `t-${String(Date.now())}`,
        price: nextPx,
        size: Number((0.05 + Math.random() * 0.9).toFixed(4)),
        side: delta >= 0 ? "buy" : "sell",
        timeLabel: new Date().toTimeString().slice(0, 8),
      },
      ...prev.slice(0, 15),
    ]);
  };

  const columns: DataTableColumn<DemoMarketRow>[] = [
    {
      id: "symbol",
      header: "交易对",
      accessor: (r) => <span className="font-semibold">{r.symbol}</span>,
      sortValue: (r) => r.symbol,
      filterValue: (r) => r.symbol,
    },
    {
      id: "exchange",
      header: "交易所",
      accessor: (r) => <Badge variant="cyan">{r.exchange}</Badge>,
      sortValue: (r) => r.exchange,
      filterValue: (r) => r.exchange,
    },
    {
      id: "price",
      header: "最新价",
      align: "right",
      accessor: (r) => <PriceText value={r.price} />,
      sortValue: (r) => r.price,
    },
    {
      id: "change24h",
      header: "24h 涨跌",
      align: "right",
      accessor: (r) => <PnLText value={r.change24h} suffix="%" />,
      sortValue: (r) => r.change24h,
    },
    {
      id: "score",
      header: "雷达评分",
      align: "right",
      accessor: (r) => <FlashCell value={r.score}>{r.score.toFixed(1)}</FlashCell>,
      sortValue: (r) => r.score,
    },
  ];

  const handleLocale = (next: UiLocale): void => {
    setLocalLocale(next);
    onLocaleChange?.(next);
  };

  return (
    <LynxLocaleFallbackProvider locale={activeLocale}>
      <PageTransition className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
        {/* 顶部预览控制栏 */}
        <header className="lynx-glass flex flex-col gap-4 rounded-2xl p-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-wrap items-center gap-4">
            <LynxLogo variant="color" size={44} showSlogan />
            <Badge variant="cyan">Design System v1.0</Badge>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <LiveBadge state={wsState} latencyMs={wsState === "connected" ? 96 : null} />
            <ThemeToggle />
            <select
              aria-label="Language"
              value={activeLocale}
              onChange={(e) => {
                handleLocale(e.target.value as UiLocale);
              }}
              className="lynx-glass rounded-lg px-2.5 py-1.5 text-xs focus:outline-none"
            >
              <option value="zh-CN">简体中文</option>
              <option value="en">English</option>
              <option value="zh-TW">繁體中文</option>
            </select>
          </div>
        </header>

        <DemoRibbon environment="demo" />

        {/* 1. 品牌 Logo 三版本 + 色彩与排版令牌 */}
        <section className="grid gap-4 lg:grid-cols-2">
          <Card glow="cyan">
            <CardHeader>
              <div>
                <CardTitle>品牌标识系统（SVG 猞猁头部侧影 · K线耳尖 · 雷达光圈眼）</CardTitle>
                <CardDescription>提供 彩色渐变 / 单色 / 纯图标 三种官方版本</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-3">
              <div className="rounded-xl border border-[var(--lynx-glass-border)] p-3">
                <div className="mb-2 text-[11px] text-[var(--lynx-text-muted)]">Color 彩色渐变</div>
                <LynxLogo variant="color" size={40} />
              </div>
              <div className="rounded-xl border border-[var(--lynx-glass-border)] p-3">
                <div className="mb-2 text-[11px] text-[var(--lynx-text-muted)]">Mono 单色</div>
                <LynxLogo variant="mono" size={40} />
              </div>
              <div className="rounded-xl border border-[var(--lynx-glass-border)] p-3">
                <div className="mb-2 text-[11px] text-[var(--lynx-text-muted)]">Icon 图标</div>
                <LynxLogo variant="icon" size={42} />
              </div>
            </CardContent>
          </Card>

          <Card glow="purple">
            <CardHeader>
              <div>
                <CardTitle>设计令牌（Color Tokens & JetBrains Mono 等宽数字）</CardTitle>
                <CardDescription>{BRAND_TOKENS.sloganZh} / {BRAND_TOKENS.sloganEn}</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid grid-cols-5 gap-2 text-center text-[11px]">
                <div className="rounded-lg p-2 text-slate-950 font-semibold" style={{ background: BRAND_TOKENS.gradient }}>
                  渐变主色
                </div>
                <div className="rounded-lg bg-[#00E5FF] p-2 text-slate-950 font-semibold">#00E5FF</div>
                <div className="rounded-lg bg-[#7C3AED] p-2 text-white font-semibold">#7C3AED</div>
                <div className="rounded-lg bg-[#16C784] p-2 text-slate-950 font-semibold">#16C784</div>
                <div className="rounded-lg bg-[#EA3943] p-2 text-white font-semibold">#EA3943</div>
              </div>
              <div className="flex flex-wrap items-center gap-4 text-xs">
                <span>实时价格 <PriceText value={livePrice} /></span>
                <span>账户盈亏 <PnLText value={2480.35} suffix="USDT" /></span>
                <span>最大回撤 <PnLText value={-3.42} suffix="%" /></span>
                <span>滚动数字 <TickerNumber value={liveEquity} prefix="$" /></span>
              </div>
            </CardContent>
          </Card>
        </section>

        {/* 2. 实时 KPI StatCard（含滚动数字 + 迷你走势图） */}
        <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard
            title="策略总权益 (模拟盘)"
            value={`$${liveEquity.toFixed(2)}`}
            numericValue={liveEquity}
            valuePrefix="$"
            tone="profit"
            simulatedEnv="demo"
            sparkline={[10000, 10240, 10180, 10950, 11420, 11890, liveEquity]}
            subtitle="近 30 日 +24.80% · P95 推送 96ms"
          />
          <StatCard
            title="BTC/USDT 实时标记价"
            value={`$${livePrice.toFixed(2)}`}
            numericValue={livePrice}
            valuePrefix="$"
            sparkline={[93100, 93800, 93400, 94500, 95100, livePrice]}
            subtitle="WS 全市场聚合流推送"
          />
          <StatCard
            title="今日风控净敞口"
            value="+$1,420.50"
            tone="profit"
            sparkline={[200, 480, 390, 820, 1180, 1420.5]}
            subtitle="日亏损熔断阈值 -3.00% 正常"
          />
          <StatCard
            title="当前最大回撤"
            value="-2.84%"
            tone="loss"
            sparkline={[-0.8, -1.5, -3.2, -2.1, -2.84]}
            subtitle="距总回撤熔断 (-12%) 安全"
          />
        </section>

        {/* 3. 交互控制、弹窗、抽屉、Toast 与 StaleGuard */}
        <Card>
          <CardHeader>
            <div>
              <CardTitle>交互控件与实时守卫演示（Button · Dialog · Drawer · Toast · StaleGuard）</CardTitle>
              <CardDescription>点击触发实时行情推送、切换 WS 断线或触发危险操作输入确认框</CardDescription>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex flex-wrap gap-2">
              <Button variant="primary" onClick={triggerRealtimeTick}>
                推送实时 Tick 闪烁
              </Button>
              <Button
                variant="secondary"
                onClick={() => {
                  setWsState((prev) =>
                    prev === "connected"
                      ? "reconnecting"
                      : prev === "reconnecting"
                        ? "disconnected"
                        : "connected"
                  );
                }}
              >
                切换连接状态 ({wsState})
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setStaleForced((s) => !s);
                }}
              >
                {staleForced ? "恢复数据新鲜态" : "模拟数据陈旧(>10s)"}
              </Button>
              <Button
                variant="profit"
                onClick={() => {
                  toast({
                    title: "Lynx Shield 审核通过",
                    description: "BTC/USDT 限价单已附带风控令牌提交执行",
                    variant: "success",
                  });
                }}
              >
                触发成功 Toast
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setDialogOpen(true);
                }}
              >
                打开 Dialog
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setDrawerOpen(true);
                }}
              >
                打开 Drawer
              </Button>
              <Button
                variant="danger"
                onClick={() => {
                  setDangerOpen(true);
                }}
              >
                紧急全平 (ConfirmDangerDialog)
              </Button>
            </div>

            <StaleGuard
              lastUpdatedAtMs={staleForced ? Date.now() - 25_000 : lastTickMs}
              staleAfterSeconds={10}
            >
              <div className="grid gap-3 rounded-xl border border-[var(--lynx-glass-border)] p-3 sm:grid-cols-3">
                <div>
                  <span className="text-xs text-[var(--lynx-text-muted)]">最新成交价：</span>
                  <PriceText value={livePrice} />
                </div>
                <div>
                  <span className="text-xs text-[var(--lynx-text-muted)]">闪烁单元：</span>
                  <FlashCell value={livePrice}>${livePrice.toFixed(2)}</FlashCell>
                </div>
                <div>
                  <span className="text-xs text-[var(--lynx-text-muted)]">未实现盈亏：</span>
                  <PnLText value={liveEquity - 10000} suffix="USDT" />
                </div>
              </div>
            </StaleGuard>

            <Stepper
              steps={[
                { id: "1", label: "选择策略与风控模式", status: "done" },
                { id: "2", label: "Lynx Lab 历史回测", status: "done" },
                { id: "3", label: "模拟盘运行校验", status: "active" },
                { id: "4", label: "实盘 7x24 自动执行", status: "pending" },
              ]}
            />
          </CardContent>
        </Card>

        {/* 4. 专业金融图表全套（KlineChart + OrderBook + TradesTape + FundingCountdown + ECharts） */}
        <Tabs defaultValue="terminal">
          <TabsList>
            <TabsTrigger value="terminal">交易终端图表 (K线/盘口/逐笔)</TabsTrigger>
            <TabsTrigger value="analytics">绩效与市场图谱 (权益/回撤/热力图/分布)</TabsTrigger>
            <TabsTrigger value="states">DataTable · EmptyState · Skeleton</TabsTrigger>
          </TabsList>

          <TabsContent value="terminal">
            <div className="grid gap-4 lg:grid-cols-12">
              <div className="lg:col-span-8">
                <KlineChart
                  data={INITIAL_BARS}
                  latestBar={latestBar}
                  overlays={emaOverlay}
                  markers={[
                    { time: INITIAL_BARS[10]?.time ?? 0, side: "buy", text: "开多" },
                    { time: INITIAL_BARS[28]?.time ?? 0, side: "sell", text: "止盈" },
                  ]}
                  gridLines={[93500, 94500, 95500]}
                  takeProfitPrice={96800}
                  stopLossPrice={92800}
                  liquidationPrice={88500}
                />
              </div>
              <div className="space-y-4 lg:col-span-4">
                <FundingCountdown
                  fundingRatePct={0.0125}
                  nextFundingAtMs={Date.now() + 4 * 3600 * 1000 + 185_000}
                />
                <OrderBook
                  asks={[
                    { price: 95425.0, size: 0.85 },
                    { price: 95428.5, size: 1.4 },
                    { price: 95432.0, size: 2.15 },
                    { price: 95438.0, size: 3.1 },
                  ]}
                  bids={[
                    { price: 95420.0, size: 1.25 },
                    { price: 95417.0, size: 2.1 },
                    { price: 95412.5, size: 2.85 },
                    { price: 95408.0, size: 4.2 },
                  ]}
                />
                <TradesTape trades={trades} />
              </div>
            </div>
          </TabsContent>

          <TabsContent value="analytics">
            <div className="grid gap-4 md:grid-cols-2">
              <Card>
                <CardHeader>
                  <CardTitle>实时账户权益曲线 (EquityCurve)</CardTitle>
                </CardHeader>
                <CardContent>
                  <EquityCurve data={INITIAL_EQUITY} latestPoint={latestEq} />
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle>水下回撤曲线 (DrawdownChart)</CardTitle>
                </CardHeader>
                <CardContent>
                  <DrawdownChart
                    data={[
                      { label: "W1", drawdownPct: -1.2 },
                      { label: "W2", drawdownPct: -4.8 },
                      { label: "W3", drawdownPct: -2.1 },
                      { label: "W4", drawdownPct: -3.4 },
                      { label: "W5", drawdownPct: -0.9 },
                    ]}
                  />
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle>月度收益率热力图 (MonthlyHeatmap)</CardTitle>
                </CardHeader>
                <CardContent>
                  <MonthlyHeatmap
                    cells={[
                      { year: "2025", monthIndex: 0, returnPct: 6.4 },
                      { year: "2025", monthIndex: 1, returnPct: -2.8 },
                      { year: "2025", monthIndex: 2, returnPct: 9.2 },
                      { year: "2026", monthIndex: 0, returnPct: 11.5 },
                      { year: "2026", monthIndex: 1, returnPct: 4.1 },
                    ]}
                  />
                </CardContent>
              </Card>
              <Card>
                <CardHeader>
                  <CardTitle>资金分配环形图 (PieAllocation)</CardTitle>
                </CardHeader>
                <CardContent>
                  <PieAllocation
                    slices={[
                      { name: "BTC 趋势跟踪", value: 42 },
                      { name: "ETH 现货网格", value: 28 },
                      { name: "期现套利", value: 18 },
                      { name: "USDT 备用保证金", value: 12 },
                    ]}
                  />
                </CardContent>
              </Card>
              <Card className="md:col-span-2">
                <CardHeader>
                  <CardTitle>全市场涨跌热力图 (MarketTreemap)</CardTitle>
                </CardHeader>
                <CardContent>
                  <MarketTreemap
                    items={[
                      { symbol: "BTC", volumeUsdt: 1800, changePct: 4.82 },
                      { symbol: "ETH", volumeUsdt: 1100, changePct: 6.15 },
                      { symbol: "SOL", volumeUsdt: 760, changePct: -2.35 },
                      { symbol: "BNB", volumeUsdt: 520, changePct: 1.9 },
                      { symbol: "ARB", volumeUsdt: 340, changePct: 9.4 },
                      { symbol: "DOGE", volumeUsdt: 410, changePct: -5.1 },
                    ]}
                  />
                </CardContent>
              </Card>
            </div>
          </TabsContent>

          <TabsContent value="states">
            <div className="space-y-4">
              <DataTable
                data={TABLE_ROWS}
                columns={columns}
                rowKey={(row) => row.symbol}
                pageSize={4}
              />
              <div className="grid gap-4 md:grid-cols-2">
                <EmptyState action={<Button size="sm">重置筛选条件</Button>} />
                <Card>
                  <CardHeader>
                    <CardTitle>Skeleton 加载骨架屏</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-2.5">
                    <Skeleton className="h-5 w-1/2" />
                    <Skeleton className="h-12 w-full" />
                    <Skeleton className="h-8 w-3/4" />
                  </CardContent>
                </Card>
              </div>
            </div>
          </TabsContent>
        </Tabs>

        <Dialog
          open={dialogOpen}
          onClose={() => {
            setDialogOpen(false);
          }}
          title="策略参数预览"
          description="全部策略参数经 Pydantic Schema 校验并与 Lynx Shield 联动"
        >
          <p className="text-xs text-[var(--lynx-text-muted)]">
            当前账户已启用日亏损熔断与总回撤熔断（任何交易模式下均不可关闭）。
          </p>
        </Dialog>

        <Drawer
          open={drawerOpen}
          onClose={() => {
            setDrawerOpen(false);
          }}
          title="AI 助手 · 小灵（只读模式）"
        >
          <p className="text-xs leading-relaxed text-[var(--lynx-text-muted)]">
            小灵仅具备只读数据查询与量化分析建议能力，所有下单委托均需由机器人策略生成并经 Lynx Shield 审核放行。
          </p>
        </Drawer>

        <ConfirmDangerDialog
          open={dangerOpen}
          onClose={() => {
            setDangerOpen(false);
          }}
          onConfirm={() => {
            setDangerOpen(false);
            toast({
              title: "已执行模拟盘紧急全平演练",
              variant: "warning",
            });
          }}
          title="确认触发紧急全平"
          description="此操作将立即撤销所有挂单并以市价平掉当前模拟盘全部持仓。"
          confirmPhrase="CLOSE ALL"
        />
      </PageTransition>
    </LynxLocaleFallbackProvider>
  );
}
