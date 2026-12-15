"use client";

import { useId, type ReactElement } from "react";
import { TickerNumber } from "./components/Realtime";
import { SimulationBadge } from "./SimulationBadge";
import { cn } from "./utils";

export interface StatCardProps {
  title: string;
  value: string;
  numericValue?: number;
  valuePrefix?: string;
  valueSuffix?: string;
  decimals?: number;
  subtitle?: string;
  tone?: "neutral" | "profit" | "loss";
  simulatedEnv?: "demo" | "testnet" | "shadow" | undefined;
  sparkline?: number[];
  className?: string;
}

/**
 * 统一指标卡片（玻璃拟态 + 数值滚动动画 + 迷你 SVG 走势图 + 模拟标识）。
 */
export function StatCard({
  title,
  value,
  numericValue,
  valuePrefix = "",
  valueSuffix = "",
  decimals = 2,
  subtitle,
  tone = "neutral",
  simulatedEnv,
  sparkline,
  className,
}: StatCardProps): ReactElement {
  const uid = useId().replace(/:/g, "");
  const gradId = `spark-${uid}`;
  const valueColor =
    tone === "profit" ? "#16C784" : tone === "loss" ? "#EA3943" : "var(--lynx-text)";
  const strokeColor = tone === "profit" ? "#16C784" : tone === "loss" ? "#EA3943" : "#00E5FF";

  let sparkPath = "";
  let areaPath = "";
  if (sparkline && sparkline.length >= 2) {
    const min = Math.min(...sparkline);
    const max = Math.max(...sparkline);
    const span = max - min || 1;
    const pts = sparkline.map((v, idx) => {
      const x = (idx / (sparkline.length - 1)) * 120;
      const y = 30 - ((v - min) / span) * 26;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    sparkPath = `M ${pts.join(" L ")}`;
    areaPath = `${sparkPath} L 120,32 L 0,32 Z`;
  }

  return (
    <div
      data-testid="lynx-stat-card"
      className={cn(
        "lynx-glass rounded-xl p-4 transition-colors hover:border-[#00E5FF]/35",
        className
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-[var(--lynx-text-muted)]">{title}</span>
        {simulatedEnv ? <SimulationBadge environment={simulatedEnv} /> : null}
      </div>

      <div className="mt-2 flex items-end justify-between gap-3">
        <div
          className="lynx-mono-num text-xl font-bold tracking-tight sm:text-2xl"
          style={{ color: valueColor }}
        >
          {numericValue !== undefined ? (
            <TickerNumber
              value={numericValue}
              prefix={valuePrefix}
              suffix={valueSuffix}
              decimals={decimals}
            />
          ) : (
            value
          )}
        </div>

        {sparkPath ? (
          <svg
            width="120"
            height="32"
            viewBox="0 0 120 32"
            className="shrink-0 overflow-visible"
            aria-hidden="true"
          >
            <defs>
              <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={strokeColor} stopOpacity="0.32" />
                <stop offset="100%" stopColor={strokeColor} stopOpacity="0" />
              </linearGradient>
            </defs>
            <path d={areaPath} fill={`url(#${gradId})`} />
            <path d={sparkPath} fill="none" stroke={strokeColor} strokeWidth="1.75" />
          </svg>
        ) : null}
      </div>

      {subtitle ? (
        <div className="mt-1.5 text-xs text-[var(--lynx-text-muted)]">{subtitle}</div>
      ) : null}
    </div>
  );
}
