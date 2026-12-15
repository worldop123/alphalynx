"use client";

import * as echarts from "echarts";
import { useEffect, useRef, type RefObject } from "react";

/**
 * 复用 ECharts 初始化、配置同步与 ResizeObserver 自适应销毁钩子：
 * 实例初始化与配置更新分离，并使用 requestAnimationFrame 合并高频渲染。
 */
export function useECharts(
  containerRef: RefObject<HTMLDivElement | null>,
  option: echarts.EChartsCoreOption
): void {
  const chartRef = useRef<echarts.ECharts | null>(null);
  const optionRef = useRef<echarts.EChartsCoreOption>(option);
  optionRef.current = option;
  const rafRef = useRef<number | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof window === "undefined") {
      return undefined;
    }

    let instance: echarts.ECharts | null = null;
    try {
      instance = echarts.init(el, undefined, { renderer: "canvas" });
      chartRef.current = instance;
      instance.setOption(optionRef.current, true);
    } catch {
      return undefined;
    }

    const created = instance;
    const onResize = (): void => {
      created.resize();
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
      chartRef.current = null;
      created.dispose();
    };
  }, [containerRef]);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance) {
      return undefined;
    }
    if (typeof requestAnimationFrame === "undefined") {
      instance.setOption(option, false);
      return undefined;
    }
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
    }
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null;
      chartRef.current?.setOption(option, false);
    });
    return () => {
      if (rafRef.current !== null && typeof cancelAnimationFrame !== "undefined") {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [option]);
}
