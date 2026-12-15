"use client";

import * as echarts from "echarts";
import { useEffect, useRef, type ReactElement } from "react";

export interface EquityPointItem {
  label: string;
  equity: number;
  drawdown: number;
}

/**
 * ECharts 收益与回撤曲线组件（Lynx Lab 回测可视化）。
 */
export function EquityCurveChart({ points }: { points: EquityPointItem[] }): ReactElement {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) {
      return;
    }
    const instance = echarts.init(el);
    instance.setOption({
      backgroundColor: "#0A0B0F",
      tooltip: { trigger: "axis" },
      legend: { data: ["净值 (USDT)", "回撤 (%)"], textStyle: { color: "#94A3B8" } },
      xAxis: {
        type: "category",
        data: points.map((p) => p.label),
        axisLabel: { color: "#64748B" },
      },
      yAxis: [
        { type: "value", name: "USDT", axisLabel: { color: "#94A3B8" } },
        { type: "value", name: "回撤%", inverse: true, axisLabel: { color: "#EA3943" } },
      ],
      series: [
        {
          name: "净值 (USDT)",
          type: "line",
          smooth: true,
          data: points.map((p) => p.equity),
          lineStyle: { color: "#00E5FF", width: 2 },
          itemStyle: { color: "#00E5FF" },
        },
        {
          name: "回撤 (%)",
          type: "line",
          yAxisIndex: 1,
          data: points.map((p) => p.drawdown),
          lineStyle: { color: "#EA3943", width: 1.5 },
          areaStyle: { color: "rgba(234, 57, 67, 0.16)" },
        },
      ],
    });

    const onResize = (): void => {
      instance.resize();
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      instance.dispose();
    };
  }, [points]);

  return <div ref={ref} className="h-[320px] w-full rounded-lg" />;
}
