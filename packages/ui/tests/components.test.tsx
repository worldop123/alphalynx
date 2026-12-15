// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ConfirmDangerDialog,
  DataTable,
  DemoRibbon,
  EmptyState,
  FlashCell,
  FundingCountdown,
  LiveBadge,
  LynxLocaleFallbackProvider,
  LynxLogo,
  LynxThemeProvider,
  OrderBook,
  PnLText,
  PriceText,
  Skeleton,
  StaleGuard,
  StatCard,
  Stepper,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  ThemeToggle,
  TickerNumber,
  TradesTape,
  UI_MESSAGES,
  type DataTableColumn,
} from "../src/index";

afterEach(() => {
  cleanup();
  document.documentElement.classList.remove("dark", "light");
});

describe("@alphalynx/ui components", () => {
  it("switches dark and light themes via LynxThemeProvider and ThemeToggle", () => {
    render(
      <LynxThemeProvider defaultTheme="dark">
        <ThemeToggle />
      </LynxThemeProvider>
    );

    expect(document.documentElement.classList.contains("dark")).toBe(true);
    const btn = screen.getByRole("button", { name: "Toggle theme" });
    fireEvent.click(btn);
    expect(document.documentElement.classList.contains("light")).toBe(true);
    fireEvent.click(btn);
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("renders LynxLogo in color, mono, and icon variants", () => {
    const { container, rerender } = render(<LynxLogo variant="color" showSlogan />);
    expect(screen.getByRole("img", { name: "AlphaLynx Logo" })).toBeTruthy();
    expect(screen.getByText("AlphaLynx")).toBeTruthy();
    expect(container.querySelectorAll("rect").length).toBeGreaterThanOrEqual(2);
    expect(container.querySelectorAll("circle").length).toBeGreaterThanOrEqual(2);

    rerender(<LynxLogo variant="mono" />);
    expect(screen.getByText("AlphaLynx")).toBeTruthy();

    rerender(<LynxLogo variant="icon" />);
    expect(screen.queryByText("AlphaLynx")).toBeNull();
  });

  it("formats PnLText, PriceText, FlashCell, TickerNumber, and StatCard accurately", () => {
    const { rerender } = render(
      <div>
        <PnLText value={125.4} suffix="USDT" />
        <PnLText value={-42.1} suffix="USDT" />
        <PriceText value={95000} />
        <FlashCell value={100}>100</FlashCell>
        <TickerNumber value={1234.56} decimals={2} prefix="$" />
        <StatCard
          title="Equity"
          value="$10,000.00"
          numericValue={10000}
          valuePrefix="$"
          subtitle="+4.5%"
          sparkline={[1, 2, 3, 4]}
        />
      </div>
    );

    expect(screen.getByText("+125.40 USDT").className).toContain("#16C784");
    expect(screen.getByText("-42.10 USDT").className).toContain("#EA3943");
    expect(screen.getByTestId("lynx-stat-card")).toBeTruthy();

    rerender(
      <div>
        <PnLText value={125.4} suffix="USDT" />
        <PnLText value={-42.1} suffix="USDT" />
        <PriceText value={95500} />
        <FlashCell value={98}>98</FlashCell>
        <TickerNumber value={1234.56} decimals={2} prefix="$" />
        <StatCard
          title="Equity"
          value="$10,000.00"
          numericValue={10000}
          valuePrefix="$"
          subtitle="+4.5%"
          sparkline={[1, 2, 3, 4]}
        />
      </div>
    );

    expect(screen.getByTestId("lynx-price-text").className).toContain("lynx-flash-up");
    expect(screen.getByTestId("lynx-flash-cell").className).toContain("lynx-flash-down");
  });

  it("renders LiveBadge, DemoRibbon, and StaleGuard stale detection", () => {
    const { rerender } = render(
      <LynxLocaleFallbackProvider locale="zh-CN">
        <LiveBadge state="connected" latencyMs={85} />
        <DemoRibbon environment="demo" />
        <StaleGuard lastUpdatedAtMs={100_000} nowMs={104_000} staleAfterSeconds={10}>
          <span>Stream Active</span>
        </StaleGuard>
      </LynxLocaleFallbackProvider>
    );

    expect(screen.getByTestId("lynx-live-badge").textContent).toContain("实时");
    expect(screen.getByTestId("lynx-live-badge").textContent).toContain("85ms");
    expect(screen.getByTestId("lynx-demo-ribbon").textContent).toContain("模拟盘");
    expect(screen.queryByTestId("lynx-stale-banner")).toBeNull();

    rerender(
      <LynxLocaleFallbackProvider locale="zh-CN">
        <LiveBadge state="reconnecting" latencyMs={null} />
        <DemoRibbon environment="shadow" />
        <StaleGuard lastUpdatedAtMs={100_000} nowMs={120_000} staleAfterSeconds={10}>
          <span>Stream Stale</span>
        </StaleGuard>
      </LynxLocaleFallbackProvider>
    );

    expect(screen.getByTestId("lynx-live-badge").textContent).toContain("重连中");
    expect(screen.getByTestId("lynx-demo-ribbon").textContent).toContain("本地影子盘");
    expect(screen.getByTestId("lynx-stale-banner").textContent).toContain("10");
  });

  it("gates ConfirmDangerDialog until exact phrase is typed", () => {
    const onConfirm = vi.fn();
    const onClose = vi.fn();
    render(
      <LynxLocaleFallbackProvider locale="en">
        <ConfirmDangerDialog
          open
          onClose={onClose}
          onConfirm={onConfirm}
          title="Close All Positions"
          description="Irreversible action"
          confirmPhrase="CLOSE ALL"
        />
      </LynxLocaleFallbackProvider>
    );

    const submit = screen.getByTestId<HTMLButtonElement>("confirm-danger-submit");
    const input = screen.getByTestId("confirm-danger-input");
    expect(submit.disabled).toBe(true);

    fireEvent.change(input, { target: { value: "CLOSE" } });
    expect(submit.disabled).toBe(true);

    fireEvent.change(input, { target: { value: "CLOSE ALL" } });
    expect(submit.disabled).toBe(false);

    fireEvent.click(submit);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("supports filtering, sorting, pagination, and column toggling in DataTable", () => {
    interface Row {
      symbol: string;
      score: number;
    }
    const rows: Row[] = [
      { symbol: "BTC/USDT", score: 82 },
      { symbol: "ETH/USDT", score: 91 },
      { symbol: "SOL/USDT", score: 65 },
    ];
    const cols: DataTableColumn<Row>[] = [
      { id: "symbol", header: "Symbol", accessor: (r) => r.symbol, sortValue: (r) => r.symbol },
      { id: "score", header: "Score", accessor: (r) => r.score, sortValue: (r) => r.score },
    ];

    render(
      <LynxLocaleFallbackProvider locale="en">
        <DataTable data={rows} columns={cols} rowKey={(r) => r.symbol} pageSize={2} />
      </LynxLocaleFallbackProvider>
    );

    expect(screen.getByText("BTC/USDT")).toBeTruthy();
    expect(screen.queryByText("SOL/USDT")).toBeNull();

    fireEvent.click(screen.getByText("Next"));
    expect(screen.getByText("SOL/USDT")).toBeTruthy();

    fireEvent.click(screen.getByText("Score"));
    fireEvent.click(screen.getByText("Score"));
    expect(screen.getByText("ETH/USDT")).toBeTruthy();

    const search = screen.getByPlaceholderText("Filter...");
    fireEvent.change(search, { target: { value: "SOL" } });
    expect(screen.getByText("SOL/USDT")).toBeTruthy();
    expect(screen.queryByText("BTC/USDT")).toBeNull();

    fireEvent.click(screen.getByText("Columns"));
    const checkboxes = screen.getAllByRole("checkbox");
    expect(checkboxes.length).toBe(2);
    if (checkboxes[1]) {
      fireEvent.click(checkboxes[1]);
    }
    expect(screen.queryByRole("columnheader", { name: "Score" })).toBeNull();
  });

  it("renders Tabs, Stepper, EmptyState, Skeleton, FundingCountdown, OrderBook, and TradesTape across locales", () => {
    render(
      <NextIntlClientProvider locale="en" messages={UI_MESSAGES.en}>
        <Tabs defaultValue="a">
          <TabsList>
            <TabsTrigger value="a">Tab A</TabsTrigger>
            <TabsTrigger value="b">Tab B</TabsTrigger>
          </TabsList>
          <TabsContent value="a">Content A</TabsContent>
          <TabsContent value="b">Content B</TabsContent>
        </Tabs>
        <Stepper
          steps={[
            { id: "1", label: "Backtest", status: "done" },
            { id: "2", label: "Paper", status: "active" },
            { id: "3", label: "Live", status: "pending" },
          ]}
        />
        <EmptyState />
        <Skeleton className="h-4 w-20" />
        <FundingCountdown
          fundingRatePct={0.0125}
          nextFundingAtMs={1_000_000 + 3661_000}
          nowMs={1_000_000}
        />
        <OrderBook
          bids={[{ price: 95000, size: 1.2 }]}
          asks={[{ price: 95005, size: 0.8 }]}
        />
        <TradesTape
          trades={[{ id: "1", price: 95002, size: 0.25, side: "buy", timeLabel: "01:02:03" }]}
        />
      </NextIntlClientProvider>
    );

    expect(screen.getByText("Content A")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Tab B" }));
    expect(screen.getByText("Content B")).toBeTruthy();

    expect(screen.getByText("No Data Available")).toBeTruthy();
    expect(screen.getByText("01:01:01")).toBeTruthy();
    expect(screen.getByText("+0.0125%")).toBeTruthy();
    expect(screen.getByTestId("lynx-orderbook").textContent).toContain("Order Book");
    expect(screen.getByTestId("lynx-trades-tape").textContent).toContain("Trades Tape");
  });

  it("renders zh-TW messages via NextIntlClientProvider", () => {
    render(
      <NextIntlClientProvider locale="zh-TW" messages={UI_MESSAGES["zh-TW"]}>
        <LiveBadge state="connected" latencyMs={40} />
        <EmptyState />
      </NextIntlClientProvider>
    );
    expect(screen.getByTestId("lynx-live-badge").textContent).toContain("即時");
    expect(screen.getByText("暫無資料")).toBeTruthy();
  });
});
