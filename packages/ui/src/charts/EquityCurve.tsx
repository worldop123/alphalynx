"use client";

import {
  ColorType,
  createChart,
  type AreaData,
  type IChartApi,
  type ISeriesApi,
  type Time,
} from "lightweight-charts";
import { useEffect, useRef, type ReactElement } from "react";
import { useLynxTheme } from "../theme";
import { cn } from "../utils";

export interface EquityCurvePoint {
  time: number;
  value: number;
}

/**
 * 实时权益曲线组件（图表初始化与数据增量更新分离，并使用 rAF 节流）。
 */
export function EquityCurve({
  data,
  latestPoint,
  height = 260,
  className,
}: {
  data: EquityCurvePoint[];
  latestPoint?: EquityCurvePoint | null;
  height?: number;
  className?: string;
}): ReactElement {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const rafRef = useRef<number | null>(null);
  const { theme } = useLynxTheme();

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
        vertLines: { color: isDark ? "rgba(148,163,184,0.06)" : "rgba(15,23,42,0.05)" },
        horzLines: { color: isDark ? "rgba(148,163,184,0.06)" : "rgba(15,23,42,0.05)" },
      },
      width: Math.max(240, el.clientWidth || 500),
      height,
      timeScale: { timeVisible: true },
    });

    const area = chart.addAreaSeries({
      lineColor: "#00E5FF",
      topColor: "rgba(0, 229, 255, 0.30)",
      bottomColor: "rgba(124, 58, 237, 0.02)",
      lineWidth: 2,
    });

    chartRef.current = chart;
    seriesRef.current = area;

    const onResize = (): void => {
      chart.applyOptions({ width: Math.max(240, el.clientWidth || 500) });
    };
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(onResize);
      ro.observe(el);
    }
    window.addEventListener("resize", onResize);

    return () => {
      if (rafRef.current !== null && typeof cancelAnimationFrame !== "undefined") {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
      seriesRef.current = null;
      chartRef.current = null;
      chart.remove();
    };
  }, [height, theme]);

  useEffect(() => {
    if (!seriesRef.current || !chartRef.current) {
      return;
    }
    const byTime = new Map<number, AreaData>();
    for (const p of data) {
      if (Number.isFinite(p.time) && Number.isFinite(p.value)) {
        byTime.set(p.time, {
          time: p.time as Time,
          value: p.value,
        });
      }
    }
    const formatted = Array.from(byTime.entries())
      .sort((a, b) => a[0] - b[0])
      .map((entry) => entry[1]);
    seriesRef.current.setData(formatted);
    chartRef.current.timeScale().fitContent();
  }, [data, height, theme]);

  useEffect(() => {
    if (!seriesRef.current || !latestPoint) {
      return undefined;
    }
    const point = {
      time: latestPoint.time as Time,
      value: latestPoint.value,
    };
    if (typeof requestAnimationFrame === "undefined") {
      seriesRef.current.update(point);
      return undefined;
    }
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
    }
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null;
      seriesRef.current?.update(point);
    });
    return () => {
      if (rafRef.current !== null && typeof cancelAnimationFrame !== "undefined") {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [latestPoint]);

  return (
    <div
      ref={containerRef}
      data-testid="lynx-equity-curve"
      className={cn("w-full overflow-hidden rounded-xl border border-[var(--lynx-glass-border)]", className)}
    />
  );
}
