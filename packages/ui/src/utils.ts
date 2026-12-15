import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/**
 * 合并 Tailwind CSS 类名并自动消解样式冲突。
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/**
 * 安全解析字符串/数值为有限数字，供动画与图表渲染使用（不参与金融账本精度计算）。
 */
export function toDisplayNumber(value: number | string): number {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : 0;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

/**
 * 安全提取 unknown 字段为字符串，避免 `[object Object]` 默认序列化。
 */
export function asStr(value: unknown, fallback = ""): string {
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return fallback;
}

/**
 * 安全提取 unknown 字段为有限数字。
 */
export function asNum(value: unknown, fallback = 0): number {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : fallback;
  }
  if (typeof value === "string") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }
  return fallback;
}

/**
 * 安全从 catch (err: unknown) 提取错误描述。
 */
export function errMsg(err: unknown, fallback = "操作未完成，请稍后重试"): string {
  return err instanceof Error ? err.message : fallback;
}

/**
 * 根据价格量级自动推算合适小数位（小币种多保留有效位，BTC/ETH 等保留 2 位）。
 */
export function priceDecimalsFor(value: number | string): number {
  const num = Math.abs(toDisplayNumber(value));
  if (num === 0) return 2;
  if (num >= 1000) return 2;
  if (num >= 10) return 2;
  if (num >= 1) return 3;
  if (num >= 0.05) return 4;
  if (num >= 0.001) return 5;
  return 6;
}

/**
 * 智能价格格式化（大数字千分位，小币种自动保留有效位）。
 */
export function formatSmartPrice(value: number | string, prefix = "$"): string {
  const num = toDisplayNumber(value);
  const dec = priceDecimalsFor(num);
  return `${prefix}${num.toLocaleString("en-US", {
    minimumFractionDigits: dec,
    maximumFractionDigits: dec,
  })}`;
}

/**
 * 紧凑资金规模格式化（如 $7.80B / $320.5M / $12.4K）。
 */
export function formatCompactUsdt(value: number | string): string {
  const num = toDisplayNumber(value);
  const abs = Math.abs(num);
  const sign = num < 0 ? "-" : "";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`;
  if (abs >= 10_000) return `${sign}$${(abs / 1_000).toFixed(1)}K`;
  return `${sign}$${abs.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/**
 * 友好相对时间 + 本地时区精确时间。
 */
export function formatFriendlyTime(
  ts: string | number | Date,
  locale = "zh-CN",
  timeZone?: string
): { relative: string; exact: string } {
  const dt = ts instanceof Date ? ts : new Date(ts);
  if (Number.isNaN(dt.getTime())) {
    return { relative: String(ts), exact: String(ts) };
  }
  const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
  let relative = "";
  if (diffSec < 30) relative = locale === "en" ? "just now" : "刚刚";
  else if (diffSec < 3600) relative = locale === "en" ? `${Math.floor(diffSec / 60)}m ago` : `${Math.floor(diffSec / 60)} 分钟前`;
  else if (diffSec < 86400) relative = locale === "en" ? `${Math.floor(diffSec / 3600)}h ago` : `${Math.floor(diffSec / 3600)} 小时前`;
  else relative = locale === "en" ? `${Math.floor(diffSec / 86400)}d ago` : `${Math.floor(diffSec / 86400)} 天前`;

  let exact: string;
  try {
    exact = dt.toLocaleString(locale === "en" ? "en-US" : locale, {
      timeZone: timeZone || undefined,
      hour12: false,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    exact = dt.toISOString();
  }
  return { relative, exact };
}
