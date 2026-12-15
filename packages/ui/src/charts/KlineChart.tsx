"use client";

import {
  ColorType,
  createChart,
  LineStyle,
  type CandlestickData,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type LineData,
  type SeriesMarker,
  type Time,
} from "lightweight-charts";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { useColorHabit, useLynxTheme } from "../theme";
import { cn, priceDecimalsFor } from "../utils";

export interface KlineBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface KlineTradeMarker {
  time: number;
  side: "buy" | "sell";
  text?: string;
}

export interface KlineIndicatorOverlay {
  id: string;
  name: string;
  color: string;
  points: Array<{ time: number; value: number }>;
}

export interface KlineChartProps {
  data: KlineBar[];
  latestBar?: KlineBar | null;
  markers?: KlineTradeMarker[];
  overlays?: KlineIndicatorOverlay[];
  gridLines?: number[];
  takeProfitPrice?: number | null;
  stopLossPrice?: number | null;
  liquidationPrice?: number | null;
  onTpSlDrag?: ((kind: "tp" | "sl", newPrice: number) => void) | undefined;
  height?: number;
  className?: string;
}

const EMPTY_MARKERS: KlineTradeMarker[] = [];
const EMPTY_OVERLAYS: KlineIndicatorOverlay[] = [];
const EMPTY_GRID_LINES: number[] = [];

/**
 * Lightweight Charts 专业交易 K 线组件：
 * - 支持最后一根 K 线实时 `update` 增量刷新（无整表重绘闪烁）
 * - 支持买卖点箭头标注
 * - 支持均线/布林等指标线叠加
 * - 支持网格线、止盈线（绿）、止损线（红）与强平预警线（琥珀）
 */
export function KlineChart({
  data,
  latestBar,
  markers = EMPTY_MARKERS,
  overlays = EMPTY_OVERLAYS,
  gridLines = EMPTY_GRID_LINES,
  takeProfitPrice = null,
  stopLossPrice = null,
  liquidationPrice = null,
  onTpSlDrag,
  height = 380,
  className,
}: KlineChartProps): ReactElement {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const overlayRefs = useRef<Map<string, ISeriesApi<"Line">>>(new Map());
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const [draggingKind, setDraggingKind] = useState<"tp" | "sl" | null>(null);
  const [lineY, setLineY] = useState<{ tp: number | null; sl: number | null }>({ tp: null, sl: null });
  const { theme } = useLynxTheme();
  const { upColor, downColor } = useColorHabit();

  // 初始化图表实例（仅随主题/高度重建）
  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof window === "undefined") {
      return undefined;
    }

    const isDark = theme === "dark";
    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: isDark ? "#0A0B0F" : "#FFFFFF" },
        textColor: isDark ? "#94A3B8" : "#475569",
      },
      grid: {
        vertLines: { color: isDark ? "rgba(148,163,184,0.07)" : "rgba(15,23,42,0.05)" },
        horzLines: { color: isDark ? "rgba(148,163,184,0.07)" : "rgba(15,23,42,0.05)" },
      },
      rightPriceScale: {
        borderColor: isDark ? "rgba(148,163,184,0.16)" : "rgba(15,23,42,0.12)",
      },
      timeScale: {
        borderColor: isDark ? "rgba(148,163,184,0.16)" : "rgba(15,23,42,0.12)",
        timeVisible: true,
        secondsVisible: false,
      },
      width: Math.max(240, el.clientWidth || 600),
      height,
    });

    const series = chart.addCandlestickSeries({
      upColor,
      downColor,
      borderVisible: false,
      wickUpColor: upColor,
      wickDownColor: downColor,
    });

    chartRef.current = chart;
    candleRef.current = series;
    const activeOverlays = overlayRefs.current;

    const onResize = (): void => {
      chart.applyOptions({ width: Math.max(240, el.clientWidth || 600) });
    };
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(onResize);
      ro.observe(el);
    }
    window.addEventListener("resize", onResize);

    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
      activeOverlays.clear();
      priceLinesRef.current = [];
      candleRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
  }, [downColor, height, theme, upColor]);

  // 初始全量数据 & 买卖点标注
  useEffect(() => {
    const series = candleRef.current;
    const chart = chartRef.current;
    if (!series || !chart) {
      return;
    }
    const refClose = data[data.length - 1]?.close ?? data[0]?.close ?? 100;
    const dec = priceDecimalsFor(refClose);
    series.applyOptions({
      priceFormat: {
        type: "price",
        precision: dec,
        minMove: Number((10 ** -dec).toFixed(dec)),
      },
    });
    const byTime = new Map<number, CandlestickData>();
    for (const d of data) {
      if (Number.isFinite(d.time) && Number.isFinite(d.open) && Number.isFinite(d.close)) {
        byTime.set(d.time, {
          time: d.time as Time,
          open: d.open,
          high: d.high,
          low: d.low,
          close: d.close,
        });
      }
    }
    const formatted = Array.from(byTime.entries())
      .sort((a, b) => a[0] - b[0])
      .map((entry) => entry[1]);
    series.setData(formatted);

    const markerByTime = new Map<number, SeriesMarker<Time>>();
    for (const m of markers) {
      if (Number.isFinite(m.time)) {
        markerByTime.set(m.time, {
          time: m.time as Time,
          position: m.side === "buy" ? "belowBar" : "aboveBar",
          color: m.side === "buy" ? upColor : downColor,
          shape: m.side === "buy" ? "arrowUp" : "arrowDown",
          text: m.text ?? (m.side === "buy" ? "BUY" : "SELL"),
        });
      }
    }
    const lwMarkers = Array.from(markerByTime.entries())
      .sort((a, b) => a[0] - b[0])
      .map((entry) => entry[1]);
    series.setMarkers(formatted.length > 0 ? lwMarkers : []);
    chart.timeScale().fitContent();
  }, [data, downColor, markers, theme, upColor]);

  // 实时增量更新最后一根 K 线（rAF 合帧节流）
  useEffect(() => {
    const series = candleRef.current;
    if (!series || !latestBar) {
      return undefined;
    }
    const bar = {
      time: latestBar.time as Time,
      open: latestBar.open,
      high: latestBar.high,
      low: latestBar.low,
      close: latestBar.close,
    };
    if (typeof requestAnimationFrame === "undefined") {
      series.update(bar);
      return undefined;
    }
    const rafId = requestAnimationFrame(() => {
      candleRef.current?.update(bar);
    });
    return () => {
      cancelAnimationFrame(rafId);
    };
  }, [latestBar]);

  // 指标线叠加同步
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) {
      return;
    }
    const nextIds = new Set(overlays.map((o) => o.id));
    for (const [id, line] of overlayRefs.current.entries()) {
      if (!nextIds.has(id)) {
        chart.removeSeries(line);
        overlayRefs.current.delete(id);
      }
    }
    for (const ov of overlays) {
      let line = overlayRefs.current.get(ov.id);
      if (!line) {
        line = chart.addLineSeries({
          color: ov.color,
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: false,
          title: ov.name,
        });
        overlayRefs.current.set(ov.id, line);
      }
      const lineData: LineData[] = ov.points.map((p) => ({
        time: p.time as Time,
        value: p.value,
      }));
      line.setData(lineData);
    }
  }, [overlays, theme]);

  // 网格线 / 止盈 / 止损 / 强平价格线同步
  useEffect(() => {
    const series = candleRef.current;
    if (!series) {
      return;
    }
    for (const pl of priceLinesRef.current) {
      series.removePriceLine(pl);
    }
    priceLinesRef.current = [];

    for (const lvl of gridLines) {
      priceLinesRef.current.push(
        series.createPriceLine({
          price: lvl,
          color: "rgba(0, 229, 255, 0.45)",
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: false,
          title: "Grid",
        })
      );
    }
    if (takeProfitPrice !== null && takeProfitPrice > 0) {
      priceLinesRef.current.push(
        series.createPriceLine({
          price: takeProfitPrice,
          color: "#16C784",
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: "TP",
        })
      );
    }
    if (stopLossPrice !== null && stopLossPrice > 0) {
      priceLinesRef.current.push(
        series.createPriceLine({
          price: stopLossPrice,
          color: "#EA3943",
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: "SL",
        })
      );
    }
    if (liquidationPrice !== null && liquidationPrice > 0) {
      priceLinesRef.current.push(
        series.createPriceLine({
          price: liquidationPrice,
          color: "#F59E0B",
          lineWidth: 2,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: "LIQ",
        })
      );
    }

    const tpCoord = takeProfitPrice !== null && takeProfitPrice > 0 ? series.priceToCoordinate(takeProfitPrice) : null;
    const slCoord = stopLossPrice !== null && stopLossPrice > 0 ? series.priceToCoordinate(stopLossPrice) : null;
    const nextTp = tpCoord !== null && Number.isFinite(Number(tpCoord)) ? Number(tpCoord) : null;
    const nextSl = slCoord !== null && Number.isFinite(Number(slCoord)) ? Number(slCoord) : null;
    setLineY((prev) => (prev.tp === nextTp && prev.sl === nextSl ? prev : { tp: nextTp, sl: nextSl }));
  }, [gridLines, liquidationPrice, stopLossPrice, takeProfitPrice, theme, data]);

  useEffect(() => {
    if (!draggingKind || !onTpSlDrag) {
      return undefined;
    }
    const onMove = (ev: PointerEvent) => {
      const el = containerRef.current;
      const series = candleRef.current;
      if (!el || !series) return;
      const rect = el.getBoundingClientRect();
      const relY = Math.max(8, Math.min(rect.height - 8, ev.clientY - rect.top));
      const px = series.coordinateToPrice(relY);
      if (px !== null && Number.isFinite(Number(px)) && Number(px) > 0) {
        onTpSlDrag(draggingKind, Number(Number(px).toFixed(2)));
      }
    };
    const onUp = (): void => {
      setDraggingKind(null);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, [draggingKind, onTpSlDrag]);

  return (
    <div className={cn("relative w-full overflow-hidden rounded-xl border border-[var(--lynx-glass-border)]", className)}>
      <div ref={containerRef} data-testid="lynx-kline-chart" className="w-full" />
      {onTpSlDrag && lineY.tp !== null && takeProfitPrice !== null && (
        <button
          type="button"
          onPointerDown={() => {
            setDraggingKind("tp");
          }}
          style={{ top: `${String(Math.max(4, lineY.tp - 11))}px` }}
          className="absolute left-2 z-10 cursor-ns-resize rounded bg-[#16C784]/90 px-2 py-0.5 font-mono text-[10px] font-semibold text-black shadow"
          title="上下拖动调整止盈价"
        >
          ⇅ TP {takeProfitPrice.toFixed(2)}
        </button>
      )}
      {onTpSlDrag && lineY.sl !== null && stopLossPrice !== null && (
        <button
          type="button"
          onPointerDown={() => {
            setDraggingKind("sl");
          }}
          style={{ top: `${String(Math.max(4, lineY.sl - 11))}px` }}
          className="absolute left-2 z-10 cursor-ns-resize rounded bg-[#EA3943]/90 px-2 py-0.5 font-mono text-[10px] font-semibold text-white shadow"
          title="上下拖动调整止损价"
        >
          ⇅ SL {stopLossPrice.toFixed(2)}
        </button>
      )}
    </div>
  );
}
