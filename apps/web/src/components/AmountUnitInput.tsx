"use client";

import { formatSmartPrice } from "@alphalynx/ui";
import { useState, type ReactElement } from "react";

export type QuantityInputUnit = "usdt" | "base" | "pct";

export interface AmountUnitInputProps {
  label?: string;
  symbol: string;
  price: number;
  availableUsdt?: number;
  stepSize?: string | number;
  contractSize?: string | number;
  isPerp?: boolean;
  usdtValue: string;
  onUsdtChange: (nextUsdt: string) => void;
}

/**
 * 告别币数量心算：支持按 USDT / 按币数量 / 按可用余额百分比一键切换，底部实时按最小步长取整换算人话明细。
 */
export function AmountUnitInput({
  label = "投入 / 下单金额",
  symbol,
  price,
  availableUsdt = 10000,
  stepSize = "0.0001",
  contractSize = "1",
  isPerp = false,
  usdtValue,
  onUsdtChange,
}: AmountUnitInputProps): ReactElement {
  const [unitMode, setUnitMode] = useState<QuantityInputUnit>("usdt");
  const baseTicker = symbol.split("/")[0]?.split("-")[0] ?? "BTC";
  const safePrice = price > 0 ? price : 1;
  const numericUsdt = Math.max(0, Number(usdtValue) || 0);
  const stepNum = Math.max(1e-8, Number(stepSize) || 0.0001);
  const cSize = Math.max(1e-8, Number(contractSize) || 1);

  // 按交易所步长向下取整估算实际下单币数量与名义价值
  const rawBaseQty = numericUsdt / safePrice;
  const roundedBaseQty = Math.floor(rawBaseQty / stepNum) * stepNum;
  const effectiveQty = roundedBaseQty > 0 ? roundedBaseQty : rawBaseQty;
  const actualNotional = effectiveQty * safePrice;
  const contractsCount = isPerp ? Math.max(1, Math.floor(effectiveQty / cSize)) : 0;
  const pctNow = availableUsdt > 0 ? Math.min(100, Math.round((numericUsdt / availableUsdt) * 100)) : 0;

  const displayValue =
    unitMode === "usdt"
      ? usdtValue
      : unitMode === "base"
        ? (rawBaseQty > 0 ? rawBaseQty.toFixed(stepNum >= 1 ? 0 : stepNum >= 0.01 ? 3 : 5) : "0")
        : String(pctNow);

  const handleInputChange = (val: string): void => {
    const n = Number(val);
    if (!Number.isFinite(n) || n < 0) {
      onUsdtChange("0");
      return;
    }
    if (unitMode === "usdt") {
      onUsdtChange(val);
    } else if (unitMode === "base") {
      onUsdtChange((n * safePrice).toFixed(2));
    } else {
      const cappedPct = Math.min(100, Math.max(0, n));
      onUsdtChange(((availableUsdt * cappedPct) / 100).toFixed(2));
    }
  };

  return (
    <div className="space-y-2 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[var(--lynx-text-muted)]">{label}</span>
        <div className="inline-flex rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] p-0.5">
          {[
            { id: "usdt" as const, label: "按 U 金额" },
            { id: "base" as const, label: `按 ${baseTicker} 数量` },
            { id: "pct" as const, label: "按可用%" },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => {
                setUnitMode(tab.id);
              }}
              className={`rounded-md px-2 py-1 text-[11px] font-medium transition ${
                unitMode === tab.id
                  ? "bg-[#00E5FF] font-bold text-[#0A0B0F]"
                  : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative flex-1 min-w-[160px]">
          <input
            type="number"
            inputMode="decimal"
            min="0"
            value={displayValue}
            onChange={(e) => {
              handleInputChange(e.target.value);
            }}
            className="lynx-mono-num min-h-[44px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 pr-14 text-sm font-bold text-[var(--lynx-text)]"
          />
          <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-[11px] font-bold text-[#00E5FF]">
            {unitMode === "usdt" ? "USDT" : unitMode === "base" ? baseTicker : "%"}
          </span>
        </div>

        {(["25", "50", "75", "100"] as const).map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => {
              const targetUsdt = ((availableUsdt * Number(p)) / 100).toFixed(2);
              onUsdtChange(targetUsdt);
            }}
            className="min-h-[44px] rounded-xl border border-[var(--lynx-glass-border)] px-2.5 py-1.5 text-[11px] font-semibold text-[var(--lynx-text-muted)] hover:border-[#00E5FF] hover:text-[#00E5FF]"
          >
            {p}%
          </button>
        ))}
      </div>

      <div className="rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 px-3 py-2 text-[11px] text-[var(--lynx-text-muted)]">
        约等于{" "}
        <strong className="lynx-mono-num text-[var(--lynx-text)]">
          {effectiveQty.toFixed(stepNum >= 1 ? 0 : stepNum >= 0.01 ? 3 : 5)} {baseTicker}
        </strong>
        {isPerp ? `（约合合约 ${String(contractsCount)} 张）` : ""}
        ，已按交易所最小步长 {String(stepSize).replace(/\.?0+$/, "") || "0.0001"} 取整，实际下单名义价值{" "}
        <strong className="lynx-mono-num text-[#00E5FF]">
          {formatSmartPrice(actualNotional).replace(/^\$/, "")} U
        </strong>
      </div>
    </div>
  );
}
