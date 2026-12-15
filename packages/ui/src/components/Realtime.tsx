"use client";

import { useReducedMotion } from "framer-motion";
import { AlertTriangle } from "lucide-react";
import { useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import type { WsConnectionState } from "../ConnectionStatusPill";
import { useLynxUiTranslation } from "../i18n";
import { cn, toDisplayNumber } from "../utils";

export interface LiveBadgeProps {
  state: WsConnectionState;
  latencyMs: number | null;
  labelOverride?: string | undefined;
  title?: string | undefined;
  className?: string | undefined;
}

/**
 * LiveBadge 实时连接指示灯（🟢 实时 · 120ms；断线自动变红并展示重连状态）。
 */
export function LiveBadge({
  state,
  latencyMs,
  labelOverride,
  title,
  className,
}: LiveBadgeProps): ReactElement {
  const { t } = useLynxUiTranslation();
  const isOnline = state === "connected";
  const isWarn = state === "connecting" || state === "reconnecting";

  const label =
    labelOverride ||
    (isOnline
      ? t("live")
      : state === "connecting"
        ? t("connecting")
        : state === "reconnecting"
          ? t("reconnecting")
          : t("disconnected"));

  return (
    <span
      data-testid="lynx-live-badge"
      title={title ?? label}
      className={cn(
        "lynx-glass inline-flex min-w-0 max-w-[175px] shrink items-center gap-2 whitespace-nowrap rounded-full px-3 py-1 text-xs font-medium sm:max-w-[260px]",
        isOnline && "border-[#16C784]/40 text-[#16C784]",
        isWarn && "border-amber-500/40 text-amber-400",
        !isOnline && !isWarn && "border-[#EA3943]/50 bg-[#EA3943]/10 text-[#EA3943]",
        className
      )}
    >
      <span className="relative flex h-2 w-2 shrink-0">
        {isOnline || isWarn ? (
          <span
            className={cn(
              "absolute inline-flex h-full w-full animate-ping rounded-full opacity-75 motion-reduce:animate-none",
              isOnline ? "bg-[#16C784]" : "bg-amber-400"
            )}
          />
        ) : null}
        <span
          className={cn(
            "relative inline-flex h-2 w-2 rounded-full",
            isOnline ? "bg-[#16C784]" : isWarn ? "bg-amber-400" : "bg-[#EA3943]"
          )}
        />
      </span>
      <span className="truncate">{label}</span>
      {isOnline && latencyMs !== null ? (
        <span className="lynx-mono-num text-[11px] opacity-90">· {latencyMs}ms</span>
      ) : null}
    </span>
  );
}

export interface FlashCellProps {
  value: number | string;
  children?: ReactNode;
  className?: string;
}

/**
 * FlashCell 表格/看板闪烁单元格：数值变化时自动触发 300ms 盈利绿或亏损红闪烁。
 */
export function FlashCell({ value, children, className }: FlashCellProps): ReactElement {
  const num = toDisplayNumber(value);
  const prev = useRef<number | null>(null);
  const [dir, setDir] = useState<"up" | "down" | null>(null);

  useEffect(() => {
    if (prev.current !== null && prev.current !== num) {
      setDir(num > prev.current ? "up" : "down");
      const id = window.setTimeout(() => {
        setDir(null);
      }, 300);
      prev.current = num;
      return () => {
        window.clearTimeout(id);
      };
    }
    prev.current = num;
    return undefined;
  }, [num]);

  return (
    <span
      data-testid="lynx-flash-cell"
      className={cn(
        "lynx-mono-num inline-flex items-center rounded px-1.5 py-0.5 transition-colors",
        dir === "up" && "lynx-flash-up",
        dir === "down" && "lynx-flash-down",
        className
      )}
    >
      {children ?? value}
    </span>
  );
}

export interface TickerNumberProps {
  value: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  durationMs?: number;
  className?: string;
}

/**
 * TickerNumber 数值平滑滚动数字（遵守 prefers-reduced-motion）。
 */
export function TickerNumber({
  value,
  decimals = 2,
  prefix = "",
  suffix = "",
  durationMs = 360,
  className,
}: TickerNumberProps): ReactElement {
  const reduced = useReducedMotion();
  const [display, setDisplay] = useState<number>(value);
  const fromRef = useRef<number>(value);

  useEffect(() => {
    if (reduced || durationMs <= 0) {
      fromRef.current = value;
      setDisplay(value);
      return undefined;
    }
    const startVal = fromRef.current;
    const delta = value - startVal;
    if (Math.abs(delta) < 1e-12) {
      return undefined;
    }
    let rafId = 0;
    const startTs = performance.now();

    const tick = (now: number): void => {
      const progress = Math.min(1, (now - startTs) / durationMs);
      const eased = 1 - Math.pow(1 - progress, 3);
      setDisplay(startVal + delta * eased);
      if (progress < 1) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        fromRef.current = value;
      }
    };
    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
      fromRef.current = value;
    };
  }, [value, durationMs, reduced]);

  return (
    <span data-testid="lynx-ticker-number" className={cn("lynx-mono-num", className)}>
      {prefix}
      {display.toLocaleString("en-US", {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
      })}
      {suffix}
    </span>
  );
}

export interface DemoRibbonProps {
  environment?: "demo" | "testnet" | "shadow";
  className?: string;
}

/**
 * DemoRibbon 模拟盘高辨识度醒目横幅标识。
 */
export function DemoRibbon({ environment = "demo", className }: DemoRibbonProps): ReactElement {
  const { t } = useLynxUiTranslation();
  const label =
    environment === "demo"
      ? t("simulatedDemo")
      : environment === "testnet"
        ? t("simulatedTestnet")
        : t("simulatedShadow");

  return (
    <div
      data-testid="lynx-demo-ribbon"
      className={cn(
        "flex items-center justify-center gap-2 rounded-lg border border-amber-500/50 bg-amber-500/15 px-3 py-1.5 text-xs font-bold tracking-wide text-amber-300",
        className
      )}
    >
      <AlertTriangle className="h-3.5 w-3.5 text-amber-400" />
      <span>{t("simulatedRibbon")}</span>
      <span className="rounded bg-amber-400 px-1.5 py-0.5 text-[10px] font-bold text-slate-950">
        {label}
      </span>
    </div>
  );
}

export interface StaleGuardProps {
  lastUpdatedAtMs: number;
  staleAfterSeconds?: number;
  nowMs?: number;
  children: ReactNode;
  className?: string;
}

/**
 * StaleGuard 数据陈旧守卫：当数据超过 N 秒未更新时自动变灰并弹出醒目提示。
 */
export function StaleGuard({
  lastUpdatedAtMs,
  staleAfterSeconds = 10,
  nowMs,
  children,
  className,
}: StaleGuardProps): ReactElement {
  const { t } = useLynxUiTranslation();
  const [tickNow, setTickNow] = useState<number>(() => nowMs ?? Date.now());

  useEffect(() => {
    if (nowMs !== undefined) {
      setTickNow(nowMs);
      return undefined;
    }
    const id = window.setInterval(() => {
      setTickNow(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(id);
    };
  }, [nowMs]);

  const elapsedSec = Math.max(0, Math.floor((tickNow - lastUpdatedAtMs) / 1000));
  const isStale = elapsedSec > staleAfterSeconds;

  return (
    <div data-testid="lynx-stale-guard" className={cn("relative", className)}>
      {isStale ? (
        <div
          data-testid="lynx-stale-banner"
          className="mb-2 flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-300"
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
          <span>{t("staleWarning", { seconds: staleAfterSeconds })}</span>
        </div>
      ) : null}
      <div className={cn("transition-all duration-300", isStale && "opacity-45 grayscale")}>
        {children}
      </div>
    </div>
  );
}
