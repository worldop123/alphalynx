"use client";

import { Badge, formatSmartPrice } from "@alphalynx/ui";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../lib/realtime/consoleContext";

interface OptionContractItem {
  symbol: string;
  strike: number;
  option_type: "call" | "put";
  moneyness: string;
  est_delta: number;
  implied_win_prob_pct: number;
  premium_usdt: number;
  breakeven_price: number;
  expiry_label: string;
}

const EXPIRY_BUCKETS = [
  { id: "this_week", label: "本周" },
  { id: "next_week", label: "下周" },
  { id: "this_month", label: "本月" },
  { id: "next_quarter", label: "下季" },
] as const;

export interface OptionsLadderPickerProps {
  value: string;
  defaultOptionType?: "call" | "put";
  onChange: (contractSymbol: string) => void;
}

/**
 * 新手直观期权行权价阶梯选择器（告别晦涩合约代码，直接看懂价内/平值/虚值、估算胜率与盈亏平衡点）。
 */
export function OptionsLadderPicker({
  value,
  defaultOptionType = "call",
  onChange,
}: OptionsLadderPickerProps): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const [underlying, setUnderlying] = useState<"BTC" | "ETH" | "SOL">("BTC");
  const [expiryBucket, setExpiryBucket] = useState<string>("this_week");
  const [optionType, setOptionType] = useState<"call" | "put">(defaultOptionType);
  const [spotPrice, setSpotPrice] = useState<number>(0);
  const [contracts, setContracts] = useState<OptionContractItem[]>([]);

  useEffect(() => {
    setOptionType(defaultOptionType);
  }, [defaultOptionType]);

  useEffect(() => {
    let cancelled = false;
    void apiClient
      .getOptionsChain({ underlying, expiry_bucket: expiryBucket, option_type: optionType })
      .then((res) => {
        if (cancelled) return;
        setSpotPrice(res.data.spot_price);
        setContracts(res.data.contracts);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [apiClient, expiryBucket, optionType, underlying]);

  return (
    <div className="space-y-3 rounded-xl border border-[#7C3AED]/35 bg-[#7C3AED]/5 p-3.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="font-bold text-[var(--lynx-text)]">期权直观阶梯选单（无需记合约代码）</div>
          <div className="text-[11px] text-[var(--lynx-text-muted)]">
            {underlying} 现货参考价：{formatSmartPrice(spotPrice)}
          </div>
        </div>
        <div className="flex gap-1.5">
          {(["BTC", "ETH", "SOL"] as const).map((u) => (
            <button
              key={u}
              type="button"
              onClick={() => {
                setUnderlying(u);
              }}
              className={`min-h-[34px] rounded-lg px-2.5 py-1 font-bold ${
                underlying === u
                  ? "bg-[#00E5FF] text-[#0A0B0F]"
                  : "border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              }`}
            >
              {u}
            </button>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1">
          {EXPIRY_BUCKETS.map((b) => (
            <button
              key={b.id}
              type="button"
              onClick={() => {
                setExpiryBucket(b.id);
              }}
              className={`min-h-[36px] rounded-lg px-3 py-1 font-medium ${
                expiryBucket === b.id
                  ? "bg-[#7C3AED] text-white"
                  : "border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              }`}
            >
              {b.label}
            </button>
          ))}
        </div>
        <div className="flex gap-1">
          <button
            type="button"
            onClick={() => {
              setOptionType("call");
            }}
            className={`min-h-[36px] rounded-lg px-3 py-1 font-medium ${
              optionType === "call"
                ? "bg-[#16C784]/20 text-[#16C784] ring-1 ring-[#16C784]/50"
                : "border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
            }`}
          >
            看涨 Call（备兑增收）
          </button>
          <button
            type="button"
            onClick={() => {
              setOptionType("put");
            }}
            className={`min-h-[36px] rounded-lg px-3 py-1 font-medium ${
              optionType === "put"
                ? "bg-[#EA3943]/20 text-[#EA3943] ring-1 ring-[#EA3943]/50"
                : "border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
            }`}
          >
            看跌 Put（折价抄底）
          </button>
        </div>
      </div>

      <div className="grid gap-2 sm:grid-cols-2">
        {contracts.map((c) => {
          const active = value === c.symbol;
          return (
            <button
              key={c.symbol}
              type="button"
              onClick={() => {
                onChange(c.symbol);
              }}
              className={`flex flex-col rounded-xl border p-2.5 text-left transition ${
                active
                  ? "border-[#00E5FF] bg-[#00E5FF]/15"
                  : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 hover:border-[#00E5FF]/50"
              }`}
            >
              <div className="flex w-full items-center justify-between gap-2">
                <span className="lynx-mono-num font-bold text-[var(--lynx-text)]">
                  行权价 ${c.strike.toLocaleString()}
                </span>
                <Badge
                  variant={
                    c.moneyness.includes("平值")
                      ? "cyan"
                      : c.moneyness.includes("虚值")
                        ? "profit"
                        : "warning"
                  }
                >
                  {c.moneyness}
                </Badge>
              </div>
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-[var(--lynx-text-muted)]">
                <span>权利金 {c.premium_usdt} U</span>
                <span>胜率参考 {c.implied_win_prob_pct}%</span>
                <span>平衡点 ${c.breakeven_price.toLocaleString()}</span>
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}
