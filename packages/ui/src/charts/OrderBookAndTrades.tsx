"use client";

import { memo, type ReactElement } from "react";
import { useLynxUiTranslation } from "../i18n";
import { useColorHabit } from "../theme";
import { cn, priceDecimalsFor } from "../utils";

export interface DepthLevel {
  price: number;
  size: number;
  total?: number;
}

export interface OrderBookProps {
  bids: DepthLevel[];
  asks: DepthLevel[];
  priceDecimals?: number;
  sizeDecimals?: number;
  className?: string;
}

function formatQtyCompact(val: number, decimals: number): string {
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1_000) return `${(val / 1_000).toFixed(2)}K`;
  return val.toFixed(decimals);
}

/**
 * 实时订单簿组件（盘口卖盘倒序 + 买盘正序 + 累计深度比例背景条）。
 */
export const OrderBook = memo(function OrderBook({
  bids,
  asks,
  priceDecimals,
  sizeDecimals = 4,
  className,
}: OrderBookProps): ReactElement {
  const { t } = useLynxUiTranslation();
  const { upColor, downColor } = useColorHabit();
  const topAsks = [...asks].slice(0, 8).reverse();
  const topBids = bids.slice(0, 8);
  const resolvedPriceDec = priceDecimals ?? priceDecimalsFor(topBids[0]?.price ?? asks[0]?.price ?? 0);

  const computeTotals = (rows: DepthLevel[]): number[] => {
    let acc = 0;
    return rows.map((r) => {
      acc = r.total ?? acc + r.size;
      return acc;
    });
  };

  const bidTotals = computeTotals(topBids);
  const askTotals = computeTotals([...asks].slice(0, 8)).reverse();
  const maxDepth = Math.max(1e-9, ...bidTotals, ...askTotals);

  const bestBid = topBids[0]?.price ?? 0;
  const bestAsk = asks[0]?.price ?? 0;
  const spread = bestBid > 0 && bestAsk > 0 ? bestAsk - bestBid : 0;
  const spreadPct = bestBid > 0 ? (spread / bestBid) * 100 : 0;

  return (
    <div
      data-testid="lynx-orderbook"
      className={cn("lynx-glass rounded-xl p-3 sm:p-4 text-xs", className)}
    >
      <div className="mb-2 flex items-center justify-between">
        <span className="font-semibold text-[var(--lynx-text)]">{t("orderbook")}</span>
        <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
          Spread {spread.toFixed(resolvedPriceDec)} ({spreadPct.toFixed(3)}%)
        </span>
      </div>

      <div className="mb-1 grid grid-cols-3 gap-2 text-[11px] text-[var(--lynx-text-muted)]">
        <span>{t("price")}</span>
        <span className="text-right">{t("amount")}</span>
        <span className="text-right">{t("total")}</span>
      </div>

      <div className="space-y-0.5">
        {topAsks.map((row, idx) => {
          const tot = askTotals[idx] ?? row.size;
          const pct = Math.min(100, (tot / maxDepth) * 100);
          return (
            <div
              key={`ask-${String(row.price)}-${String(idx)}`}
              className="relative grid grid-cols-3 items-center gap-2 overflow-hidden rounded px-1.5 py-0.5"
            >
              <div
                className="pointer-events-none absolute inset-y-0 right-0 transition-all"
                style={{ width: `${pct.toFixed(1)}%`, backgroundColor: `${downColor}26` }}
              />
              <span className="lynx-mono-num relative z-10 truncate" style={{ color: downColor }}>
                {row.price.toFixed(resolvedPriceDec)}
              </span>
              <span className="lynx-mono-num relative z-10 truncate text-right">
                {formatQtyCompact(row.size, sizeDecimals)}
              </span>
              <span className="lynx-mono-num relative z-10 truncate text-right text-[var(--lynx-text-muted)]">
                {formatQtyCompact(tot, sizeDecimals)}
              </span>
            </div>
          );
        })}
      </div>

      <div className="my-2 flex items-center justify-between border-y border-[var(--lynx-glass-border)] py-1.5">
        <span className="lynx-mono-num text-sm font-bold text-[#00E5FF]">
          {bestBid > 0 ? bestBid.toFixed(resolvedPriceDec) : "—"}
        </span>
        <span className="text-[11px] text-[var(--lynx-text-muted)]">中间价 / 买卖价差</span>
      </div>

      <div className="space-y-0.5">
        {topBids.map((row, idx) => {
          const tot = bidTotals[idx] ?? row.size;
          const pct = Math.min(100, (tot / maxDepth) * 100);
          return (
            <div
              key={`bid-${String(row.price)}-${String(idx)}`}
              className="relative grid grid-cols-3 items-center gap-2 overflow-hidden rounded px-1.5 py-0.5"
            >
              <div
                className="pointer-events-none absolute inset-y-0 right-0 transition-all"
                style={{ width: `${pct.toFixed(1)}%`, backgroundColor: `${upColor}26` }}
              />
              <span className="lynx-mono-num relative z-10 truncate" style={{ color: upColor }}>
                {row.price.toFixed(resolvedPriceDec)}
              </span>
              <span className="lynx-mono-num relative z-10 truncate text-right">
                {formatQtyCompact(row.size, sizeDecimals)}
              </span>
              <span className="lynx-mono-num relative z-10 truncate text-right text-[var(--lynx-text-muted)]">
                {formatQtyCompact(tot, sizeDecimals)}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
});

export interface TapeTrade {
  id: string;
  price: number;
  size: number;
  side: "buy" | "sell";
  timeLabel: string;
}

/**
 * 实时逐笔成交明细流 TradesTape。
 */
export const TradesTape = memo(function TradesTape({
  trades,
  priceDecimals,
  sizeDecimals = 4,
  className,
}: {
  trades: TapeTrade[];
  priceDecimals?: number;
  sizeDecimals?: number;
  className?: string;
}): ReactElement {
  const { t } = useLynxUiTranslation();
  const { upColor, downColor } = useColorHabit();
  const resolvedPriceDec = priceDecimals ?? priceDecimalsFor(trades[0]?.price ?? 0);

  return (
    <div
      data-testid="lynx-trades-tape"
      className={cn("lynx-glass rounded-xl p-3 sm:p-4 text-xs", className)}
    >
      <div className="mb-2 font-semibold text-[var(--lynx-text)]">{t("tradesTape")}</div>
      <div className="mb-1 grid grid-cols-3 gap-2 text-[11px] text-[var(--lynx-text-muted)]">
        <span>{t("price")}</span>
        <span className="text-right">{t("amount")}</span>
        <span className="text-right">{t("time")}</span>
      </div>
      <div className="max-h-64 space-y-0.5 overflow-y-auto">
        {trades.slice(0, 24).map((tr, i) => (
          <div
            key={tr.id}
            className={cn(
              "grid grid-cols-3 items-center gap-2 rounded px-1.5 py-0.5",
              i === 0 && (tr.side === "buy" ? "lynx-flash-up" : "lynx-flash-down")
            )}
          >
            <span
              className="lynx-mono-num truncate font-medium"
              style={{ color: tr.side === "buy" ? upColor : downColor }}
            >
              {tr.price.toFixed(resolvedPriceDec)}
            </span>
            <span className="lynx-mono-num truncate text-right">
              {formatQtyCompact(tr.size, sizeDecimals)}
            </span>
            <span className="lynx-mono-num truncate text-right text-[var(--lynx-text-muted)]">
              {tr.timeLabel}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
});
