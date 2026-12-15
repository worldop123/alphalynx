"use client";

import { useEffect, useRef, useState, type ReactElement } from "react";
import { useColorHabit } from "../theme";
import { cn, priceDecimalsFor, toDisplayNumber } from "../utils";

export interface PnLTextProps {
  value: number | string;
  suffix?: string;
  decimals?: number;
  showSign?: boolean;
  className?: string;
}

/**
 * 盈亏文本组件：自动随“绿涨红跌 / 红涨绿跌”偏好着色，补齐正负号与等宽对齐。
 */
export function PnLText({
  value,
  suffix = "",
  decimals = 2,
  showSign = true,
  className,
}: PnLTextProps): ReactElement {
  const { colorHabit } = useColorHabit();
  const num = toDisplayNumber(value);
  const isPositive = num > 0;
  const isNegative = num < 0;

  const formatted =
    typeof value === "string" && !Number.isNaN(Number(value))
      ? Math.abs(Number(value)).toFixed(decimals)
      : Math.abs(num).toFixed(decimals);
  const prefix = showSign ? (isPositive ? "+" : isNegative ? "-" : "") : isNegative ? "-" : "";

  const posClass = colorHabit === "red-up" ? "text-[#EA3943]" : "text-[#16C784]";
  const negClass = colorHabit === "red-up" ? "text-[#16C784]" : "text-[#EA3943]";

  return (
    <span
      data-testid="lynx-pnl-text"
      className={cn(
        "lynx-mono-num font-semibold",
        isPositive ? posClass : isNegative ? negClass : "text-[var(--lynx-text-muted)]",
        className
      )}
    >
      {prefix}
      {formatted}
      {suffix ? ` ${suffix}` : ""}
    </span>
  );
}

export interface PriceTextProps {
  value: number | string;
  prefix?: string;
  decimals?: number;
  className?: string;
}

/**
 * 实时价格文本组件：支持小币种智能小数位、涨跌颜色偏好闪烁与 tabular-nums 等宽防抖动。
 */
export function PriceText({
  value,
  prefix = "$",
  decimals,
  className,
}: PriceTextProps): ReactElement {
  const num = toDisplayNumber(value);
  const resolvedDecimals = decimals ?? priceDecimalsFor(num);
  const prevRef = useRef<number | null>(null);
  const [flashDir, setFlashDir] = useState<"up" | "down" | null>(null);

  useEffect(() => {
    if (prevRef.current !== null && prevRef.current !== num) {
      setFlashDir(num > prevRef.current ? "up" : "down");
      const timer = window.setTimeout(() => {
        setFlashDir(null);
      }, 300);
      prevRef.current = num;
      return () => {
        window.clearTimeout(timer);
      };
    }
    prevRef.current = num;
    return undefined;
  }, [num]);

  return (
    <span
      data-testid="lynx-price-text"
      className={cn(
        "lynx-mono-num inline-block rounded px-1 transition-colors",
        flashDir === "up" && "lynx-flash-up",
        flashDir === "down" && "lynx-flash-down",
        className
      )}
    >
      {prefix}
      {num.toLocaleString("en-US", {
        minimumFractionDigits: resolvedDecimals,
        maximumFractionDigits: resolvedDecimals,
      })}
    </span>
  );
}
