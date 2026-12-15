"use client";

import type { EChartsCoreOption } from "echarts";
import { useMemo, useRef, type ReactElement } from "react";
import { useColorHabit, useLynxTheme } from "../theme";
import { cn } from "../utils";
import { useECharts } from "./useECharts";

export interface DrawdownPoint {
  label: string;
  drawdownPct: number;
}

/**
 * 水下回撤曲线图 DrawdownChart。
 */
export function DrawdownChart({
  data,
  height = 220,
  className,
}: {
  data: DrawdownPoint[];
  height?: number;
  className?: string;
}): ReactElement {
  const ref = useRef<HTMLDivElement | null>(null);
  const { theme } = useLynxTheme();

  const option = useMemo<EChartsCoreOption>(
    () => ({
      backgroundColor: "transparent",
      tooltip: { trigger: "axis" },
      grid: { left: 46, right: 16, top: 18, bottom: 26 },
      xAxis: {
        type: "category",
        data: data.map((d) => d.label),
        axisLabel: { color: theme === "dark" ? "#94A3B8" : "#475569", fontSize: 10 },
      },
      yAxis: {
        type: "value",
        max: 0,
        axisLabel: {
          color: theme === "dark" ? "#94A3B8" : "#475569",
          formatter: "{value}%",
          fontSize: 10,
        },
        splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
      },
      series: [
        {
          type: "line",
          smooth: true,
          symbol: "none",
          data: data.map((d) => (d.drawdownPct > 0 ? -d.drawdownPct : d.drawdownPct)),
          lineStyle: { color: "#EA3943", width: 2 },
          areaStyle: { color: "rgba(234, 57, 67, 0.24)" },
        },
      ],
    }),
    [data, theme]
  );

  useECharts(ref, option);
  return (
    <div
      ref={ref}
      data-testid="lynx-drawdown-chart"
      style={{ height }}
      className={cn("w-full", className)}
    />
  );
}

export interface MonthlyReturnCell {
  year: string;
  monthIndex: number; // 0..11
  returnPct: number;
}

const MONTHS = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"];

/**
 * 月度收益率热力图 MonthlyHeatmap。
 */
export function MonthlyHeatmap({
  cells,
  height = 220,
  className,
}: {
  cells: MonthlyReturnCell[];
  height?: number;
  className?: string;
}): ReactElement {
  const ref = useRef<HTMLDivElement | null>(null);
  const { theme } = useLynxTheme();
  const years = useMemo(() => Array.from(new Set(cells.map((c) => c.year))).sort(), [cells]);

  const option = useMemo<EChartsCoreOption>(
    () => ({
      backgroundColor: "transparent",
      tooltip: { position: "top" },
      grid: { left: 48, right: 16, top: 14, bottom: 26 },
      xAxis: {
        type: "category",
        data: MONTHS,
        axisLabel: { color: theme === "dark" ? "#94A3B8" : "#475569", fontSize: 10 },
      },
      yAxis: {
        type: "category",
        data: years,
        axisLabel: { color: theme === "dark" ? "#94A3B8" : "#475569", fontSize: 10 },
      },
      visualMap: {
        show: false,
        min: -15,
        max: 15,
        inRange: { color: ["#EA3943", "#1E293B", "#16C784"] },
      },
      series: [
        {
          type: "heatmap",
          data: cells.map((c) => [c.monthIndex, Math.max(0, years.indexOf(c.year)), c.returnPct]),
          label: { show: true, fontSize: 10, color: "#F8FAFC" },
        },
      ],
    }),
    [cells, theme, years]
  );

  useECharts(ref, option);
  return (
    <div
      ref={ref}
      data-testid="lynx-monthly-heatmap"
      style={{ height }}
      className={cn("w-full", className)}
    />
  );
}

export interface AllocationSlice {
  name: string;
  value: number;
}

/**
 * 资产/策略占比环形饼图 PieAllocation。
 */
export function PieAllocation({
  slices,
  height = 240,
  className,
}: {
  slices: AllocationSlice[];
  height?: number;
  className?: string;
}): ReactElement {
  const ref = useRef<HTMLDivElement | null>(null);
  const { theme } = useLynxTheme();

  const option = useMemo<EChartsCoreOption>(
    () => ({
      backgroundColor: "transparent",
      tooltip: { trigger: "item" },
      color: ["#00E5FF", "#7C3AED", "#16C784", "#F59E0B", "#38BDF8"],
      legend: {
        bottom: 0,
        textStyle: { color: theme === "dark" ? "#94A3B8" : "#475569", fontSize: 11 },
      },
      series: [
        {
          type: "pie",
          radius: ["48%", "72%"],
          center: ["50%", "44%"],
          itemStyle: { borderRadius: 6, borderColor: "#0A0B0F", borderWidth: 2 },
          label: { show: false },
          data: slices,
        },
      ],
    }),
    [slices, theme]
  );

  useECharts(ref, option);
  return (
    <div
      ref={ref}
      data-testid="lynx-pie-allocation"
      style={{ height }}
      className={cn("w-full", className)}
    />
  );
}

export interface MarketTreemapNode {
  symbol: string;
  volumeUsdt: number;
  changePct: number;
}

/**
 * 全市场涨跌矩形树图 MarketTreemap（面积按成交额、颜色按涨跌幅绿红映射）。
 */
export function MarketTreemap({
  items,
  height = 280,
  className,
}: {
  items: MarketTreemapNode[];
  height?: number;
  className?: string;
}): ReactElement {
  const ref = useRef<HTMLDivElement | null>(null);
  const { theme } = useLynxTheme();
  const { colorHabit, upColor, downColor } = useColorHabit();
  const softUp = colorHabit === "red-up" ? "rgba(234, 57, 67, 0.62)" : "rgba(22, 199, 132, 0.58)";
  const softDown = colorHabit === "red-up" ? "rgba(22, 199, 132, 0.58)" : "rgba(234, 57, 67, 0.58)";

  const option = useMemo<EChartsCoreOption>(
    () => ({
      backgroundColor: "transparent",
      tooltip: { trigger: "item" },
      series: [
        {
          type: "treemap",
          roam: false,
          nodeClick: false,
          breadcrumb: { show: false },
          itemStyle: {
            borderColor: theme === "dark" ? "#0A0B0F" : "#FFFFFF",
            borderWidth: 2,
            gapWidth: 2,
          },
          label: {
            show: true,
            formatter: "{b}",
            color: "#F8FAFC",
            fontWeight: 600,
          },
          data: items.map((it) => ({
            name: `${it.symbol}\n${it.changePct >= 0 ? "+" : ""}${it.changePct.toFixed(2)}%`,
            value: Math.max(1, it.volumeUsdt),
            itemStyle: {
              color:
                it.changePct >= 3
                  ? upColor
                  : it.changePct >= 0
                    ? softUp
                    : it.changePct <= -3
                      ? downColor
                      : softDown,
            },
          })),
        },
      ],
    }),
    [downColor, items, softDown, softUp, theme, upColor]
  );

  useECharts(ref, option);
  return (
    <div
      ref={ref}
      data-testid="lynx-market-treemap"
      style={{ height }}
      className={cn("w-full", className)}
    />
  );
}
