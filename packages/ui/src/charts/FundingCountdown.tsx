"use client";

import { Clock } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useLynxUiTranslation } from "../i18n";
import { cn } from "../utils";

export interface FundingCountdownProps {
  fundingRatePct: number;
  nextFundingAtMs: number;
  intervalHours?: number;
  nowMs?: number;
  className?: string;
}

function _formatHms(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  return [h, m, s].map((v) => String(v).padStart(2, "0")).join(":");
}

/**
 * 资金费率实时倒计时与年化费率展示组件 FundingCountdown。
 */
export function FundingCountdown({
  fundingRatePct,
  nextFundingAtMs,
  intervalHours = 8,
  nowMs,
  className,
}: FundingCountdownProps): ReactElement {
  const { t } = useLynxUiTranslation();
  const [now, setNow] = useState<number>(() => nowMs ?? Date.now());

  useEffect(() => {
    if (nowMs !== undefined) {
      setNow(nowMs);
      return undefined;
    }
    const id = window.setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(id);
    };
  }, [nowMs]);

  const remainingMs = Math.max(0, nextFundingAtMs - now);
  const totalWindowMs = intervalHours * 3600 * 1000;
  const elapsedPct = Math.min(100, Math.max(0, ((totalWindowMs - remainingMs) / totalWindowMs) * 100));
  const annualized = fundingRatePct * (24 / intervalHours) * 365;

  return (
    <div
      data-testid="lynx-funding-countdown"
      className={cn("lynx-glass rounded-xl p-3.5 text-xs", className)}
    >
      <div className="flex items-center justify-between gap-2 text-[var(--lynx-text-muted)]">
        <span className="inline-flex items-center gap-1.5">
          <Clock className="h-3.5 w-3.5 text-[#00E5FF]" />
          <span>{t("fundingCountdown")}</span>
        </span>
        <span className="lynx-mono-num font-semibold text-[var(--lynx-text)]">
          {_formatHms(remainingMs)}
        </span>
      </div>

      <div className="mt-2 flex items-baseline justify-between">
        <span
          className={cn(
            "lynx-mono-num text-base font-bold",
            fundingRatePct >= 0 ? "text-[#16C784]" : "text-[#EA3943]"
          )}
        >
          {fundingRatePct >= 0 ? "+" : ""}
          {fundingRatePct.toFixed(4)}%
        </span>
        <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
          APR {annualized >= 0 ? "+" : ""}
          {annualized.toFixed(2)}%
        </span>
      </div>

      <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-white/10">
        <div
          className="h-full rounded-full bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] transition-all"
          style={{ width: `${elapsedPct.toFixed(1)}%` }}
        />
      </div>
    </div>
  );
}
