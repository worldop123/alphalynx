"use client";

import { Badge, PnLText, formatCompactUsdt, formatSmartPrice } from "@alphalynx/ui";
import { Check, ChevronDown, Search, Sparkles, Star, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../lib/realtime/consoleContext";
import { useAppStore } from "../store/useAppStore";

export interface MarketCatalogItem {
  exchange: string;
  market_type: string;
  symbol: string;
  exchange_symbol: string;
  base: string;
  quote: string;
  name: string;
  sectors: string[];
  aliases: string[];
  is_new: boolean;
  price: number;
  change24h_pct: number;
  volume_24h_usdt: number;
  funding_pct: number;
  radar_score: number;
  step_size: string;
  tick_size: string;
  min_amount: string;
  contract_size: string;
  max_leverage: string;
  min_required_usdt: number;
  is_capital_compatible: boolean;
  capital_hint: string;
}

const CATEGORIES = [
  { id: "all", label: "全部" },
  { id: "watchlist", label: "自选⭐" },
  { id: "hot", label: "热门成交" },
  { id: "radar", label: "雷达高分🔥" },
  { id: "new", label: "新币🆕" },
  { id: "mainstream", label: "主流" },
  { id: "ai", label: "AI" },
  { id: "layer2", label: "Layer2" },
  { id: "meme", label: "Meme" },
] as const;

const ROW_HEIGHT = 64;
const VIEWPORT_HEIGHT = 320;

export interface SymbolSelectorProps {
  exchange: string;
  marketType: string;
  capitalUsdt?: number;
  multi?: boolean;
  value: string;
  values?: string[];
  onChange: (symbol: string, item?: MarketCatalogItem) => void;
  onMultiChange?: (symbols: string[]) => void;
  onItemResolved?: (item: MarketCatalogItem) => void;
}

const EMPTY_VALUES: string[] = [];

/**
 * 全交易所交易对高性能搜索下拉选择器（支持单/多选、虚拟滚动、中文别名搜索、分类 Tab 与小资金兼容标记）。
 */
export function SymbolSelector({
  exchange,
  marketType,
  capitalUsdt,
  multi = false,
  value,
  values = EMPTY_VALUES,
  onChange,
  onMultiChange,
  onItemResolved,
}: SymbolSelectorProps): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const watchlist = useAppStore((s) => s.watchlist);
  const toggleWatchlist = useAppStore((s) => s.toggleWatchlist);

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<string>("all");
  const [items, setItems] = useState<MarketCatalogItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [scrollTop, setScrollTop] = useState(0);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const onItemResolvedRef = useRef(onItemResolved);
  onItemResolvedRef.current = onItemResolved;
  const lastResolvedKeyRef = useRef<string>("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      void apiClient
        .searchExchangeMarkets({
          exchange,
          market_type: marketType,
          ...(capitalUsdt !== undefined && capitalUsdt > 0 ? { capital_usdt: capitalUsdt } : {}),
          limit: 200,
        })
        .then((res) => {
          if (cancelled) return;
          setItems(res.data.items);
        })
        .catch(() => {
          if (!cancelled) setItems([]);
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [apiClient, capitalUsdt, exchange, marketType]);

  useEffect(() => {
    if (items.length === 0) return;
    const match = items.find((i) => i.symbol === value || i.base === value.split("/")[0]);
    if (!match) return;
    const key = `${match.exchange}:${match.market_type}:${match.symbol}:${String(match.min_required_usdt)}:${String(match.is_capital_compatible)}`;
    if (lastResolvedKeyRef.current !== key) {
      lastResolvedKeyRef.current = key;
      onItemResolvedRef.current?.(match);
    }
  }, [items, value]);

  useEffect(() => {
    if (!open) return undefined;
    const onDocDown = (e: MouseEvent): void => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocDown);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
    };
  }, [open]);

  const filtered = useMemo(() => {
    const qNorm = query.trim().toLowerCase();
    return items.filter((item) => {
      if (qNorm) {
        const hay = `${item.symbol} ${item.base} ${item.name} ${item.sectors.join(" ")} ${item.aliases.join(" ")}`.toLowerCase();
        if (!hay.includes(qNorm)) return false;
      }
      const secLower = new Set(item.sectors.map((s) => s.toLowerCase()));
      if (category === "watchlist") {
        return watchlist.some((w) => w.startsWith(`${item.base}/`));
      }
      if (category === "hot") return item.volume_24h_usdt >= 80_000_000;
      if (category === "radar") return item.radar_score >= 72;
      if (category === "new") return item.is_new;
      if (category === "mainstream") return item.sectors.includes("主流");
      if (category === "ai") return secLower.has("ai");
      if (category === "layer2") return secLower.has("layer2");
      if (category === "meme") return secLower.has("meme");
      return true;
    });
  }, [category, items, query, watchlist]);

  const totalHeight = filtered.length * ROW_HEIGHT;
  const startIndex = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - 2);
  const visibleCount = Math.ceil(VIEWPORT_HEIGHT / ROW_HEIGHT) + 5;
  const visibleRows = filtered.slice(startIndex, startIndex + visibleCount);

  const selectedItem = items.find((i) => i.symbol === value);

  const toggleMultiSymbol = (item: MarketCatalogItem): void => {
    if (!onMultiChange) return;
    const next = values.includes(item.symbol)
      ? values.filter((s) => s !== item.symbol)
      : [...values, item.symbol];
    onMultiChange(next);
    if (next[0]) onChange(next[0], item);
  };

  const selectAllFiltered = (): void => {
    if (!onMultiChange) return;
    const eligible = filtered.filter((i) => i.is_capital_compatible).map((i) => i.symbol);
    onMultiChange(Array.from(new Set([...values, ...eligible])).slice(0, 10));
  };

  return (
    <div ref={wrapRef} className="relative space-y-2">
      <button
        type="button"
        data-testid="symbol-selector-trigger"
        onClick={() => {
          setOpen((v) => !v);
        }}
        className="flex min-h-[48px] w-full items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/80 px-3.5 py-2 text-left transition hover:border-[#00E5FF]"
      >
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-[#00E5FF]/25 to-[#7C3AED]/25 text-xs font-black text-[#00E5FF]">
            {(selectedItem?.base ?? value.split("/")[0] ?? "?").slice(0, 3)}
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="lynx-mono-num truncate text-sm font-bold text-[var(--lynx-text)]">
                {multi && values.length > 0 ? `已选 ${String(values.length)} 个交易对` : value}
              </span>
              <Badge variant="cyan">{exchange.toUpperCase()}</Badge>
              {selectedItem ? (
                <Badge variant={selectedItem.is_capital_compatible ? "profit" : "warning"}>
                  {selectedItem.capital_hint}
                </Badge>
              ) : null}
            </div>
            <div className="truncate text-[11px] text-[var(--lynx-text-muted)]">
              {selectedItem
                ? `${selectedItem.name} · 现价 ${formatSmartPrice(selectedItem.price)} · 雷达 ${String(selectedItem.radar_score)}分`
                : `正在同步 ${exchange.toUpperCase()} 可交易列表...`}
            </div>
          </div>
        </div>
        <ChevronDown className={`h-4 w-4 shrink-0 text-[var(--lynx-text-muted)] transition-transform ${open ? "rotate-180" : ""}`} />
      </button>

      {multi && values.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1.5">
          {values.map((sym) => (
            <span
              key={sym}
              className="inline-flex items-center gap-1 rounded-lg border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-2 py-1 text-[11px] font-medium text-[#00E5FF]"
            >
              <span className="lynx-mono-num">{sym}</span>
              <button
                type="button"
                aria-label={`移除 ${sym}`}
                onClick={() => {
                  onMultiChange?.(values.filter((v) => v !== sym));
                }}
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          ))}
          <button
            type="button"
            onClick={() => onMultiChange?.([])}
            className="text-[11px] text-[var(--lynx-text-muted)] hover:text-[#EA3943]"
          >
            一键清空
          </button>
        </div>
      ) : null}

      {open ? (
        <>
          <div
            className="fixed inset-0 z-40 bg-black/50 md:hidden"
            onClick={() => {
              setOpen(false);
            }}
          />
          <div
            data-testid="symbol-selector-panel"
            className="lynx-glass fixed inset-x-0 bottom-0 z-50 flex max-h-[82dvh] flex-col rounded-t-3xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-bg)] p-4 pb-[max(1rem,env(safe-area-inset-bottom))] shadow-2xl md:absolute md:inset-x-auto md:bottom-auto md:left-0 md:top-full md:mt-2 md:max-h-[460px] md:w-full md:min-w-[500px] md:rounded-2xl"
          >
            <div className="mx-auto mb-2 h-1 w-10 rounded-full bg-white/20 md:hidden" />

            <div className="mb-2.5 flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--lynx-text-muted)]" />
                <input
                  type="text"
                  data-testid="symbol-search-input"
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setScrollTop(0);
                  }}
                  placeholder="搜大饼、btc、AI、meme、SOL..."
                  className="min-h-[44px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] pl-9 pr-3 text-xs text-[var(--lynx-text)] focus:border-[#00E5FF] focus:outline-none"
                />
              </div>
              <button
                type="button"
                aria-label="关闭选币面板"
                onClick={() => {
                  setOpen(false);
                }}
                className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-xl border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="mb-2 flex min-h-[42px] shrink-0 items-center gap-1.5 overflow-x-auto pb-1.5">
              {CATEGORIES.map((cat) => (
                <button
                  key={cat.id}
                  type="button"
                  onClick={() => {
                    setCategory(cat.id);
                    setScrollTop(0);
                  }}
                  className={`min-h-[34px] shrink-0 rounded-lg px-2.5 py-1 text-[11px] font-semibold transition ${
                    category === cat.id
                      ? "bg-[#00E5FF] text-[#0A0B0F]"
                      : "border border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                  }`}
                >
                  {cat.label}
                </button>
              ))}
              {multi ? (
                <button
                  type="button"
                  onClick={selectAllFiltered}
                  className="min-h-[34px] shrink-0 rounded-lg border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-2.5 py-1 text-[11px] font-semibold text-[#00E5FF]"
                >
                  全选本板块兼容币
                </button>
              ) : null}
            </div>

            <div
              onScroll={(e) => {
                setScrollTop(e.currentTarget.scrollTop);
              }}
              style={{ height: VIEWPORT_HEIGHT }}
              className="flex-1 overflow-y-auto pr-1"
            >
              {loading && items.length === 0 ? (
                <div className="py-12 text-center text-xs text-[var(--lynx-text-muted)]">
                  正在从交易所市场列表实时同步可交易对...
                </div>
              ) : filtered.length === 0 ? (
                <div className="py-12 text-center text-xs text-[var(--lynx-text-muted)]">
                  没有找到符合条件的可交易对，试试清空搜索词或换个板块
                </div>
              ) : (
                <div style={{ height: totalHeight, position: "relative" }}>
                  <div style={{ transform: `translateY(${String(startIndex * ROW_HEIGHT)}px)` }}>
                    {visibleRows.map((item) => {
                      const isSelected = multi ? values.includes(item.symbol) : value === item.symbol;
                      const starred = watchlist.some((w) => w.startsWith(`${item.base}/`));
                      return (
                        <div
                          key={`${item.exchange}-${item.market_type}-${item.symbol}`}
                          data-testid={`symbol-row-${item.base}`}
                          style={{ height: ROW_HEIGHT }}
                          onClick={() => {
                            if (!item.is_capital_compatible) return;
                            if (multi) {
                              toggleMultiSymbol(item);
                            } else {
                              onChange(item.symbol, item);
                              setOpen(false);
                            }
                          }}
                          title={
                            item.is_capital_compatible
                              ? item.symbol
                              : `当前投入 ${String(capitalUsdt ?? 0)} U 低于该品种最低下单门槛（${item.capital_hint}），建议改选现货或其它低门槛币种`
                          }
                          className={`flex items-center justify-between gap-2 rounded-xl px-2.5 py-1.5 text-xs transition ${
                            !item.is_capital_compatible
                              ? "cursor-not-allowed opacity-45"
                              : isSelected
                                ? "cursor-pointer bg-[#00E5FF]/15 ring-1 ring-[#00E5FF]/50"
                                : "cursor-pointer hover:bg-white/[0.04]"
                          }`}
                        >
                          <div className="flex min-w-0 items-center gap-2">
                            <button
                              type="button"
                              aria-label={`收藏 ${item.base}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleWatchlist(item.symbol);
                              }}
                              className={`shrink-0 ${starred ? "text-amber-400" : "text-[var(--lynx-text-muted)]"}`}
                            >
                              <Star className="h-3.5 w-3.5" />
                            </button>
                            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white/10 text-[10px] font-bold text-[#00E5FF]">
                              {item.base.slice(0, 3)}
                            </div>
                            <div className="min-w-0">
                              <div className="flex items-center gap-1.5">
                                <span className="lynx-mono-num truncate font-bold text-[var(--lynx-text)]">
                                  {item.symbol}
                                </span>
                                {item.radar_score >= 78 ? (
                                  <span className="inline-flex items-center gap-0.5 rounded bg-[#7C3AED]/20 px-1 py-0.5 text-[10px] text-purple-300">
                                    <Sparkles className="h-2.5 w-2.5" />
                                    {item.radar_score}
                                  </span>
                                ) : null}
                              </div>
                              <div className="flex items-center gap-1.5 truncate text-[10px] text-[var(--lynx-text-muted)]">
                                <span>{item.name}</span>
                                <span>· 额 {formatCompactUsdt(item.volume_24h_usdt)}</span>
                                {item.market_type !== "spot" ? (
                                  <span>· 费率 {(item.funding_pct >= 0 ? "+" : "") + item.funding_pct.toFixed(3)}%</span>
                                ) : null}
                              </div>
                            </div>
                          </div>

                          <div className="flex shrink-0 items-center gap-2 text-right">
                            <div>
                              <div className="lynx-mono-num font-bold text-[var(--lynx-text)]">
                                {formatSmartPrice(item.price)}
                              </div>
                              <div className="flex items-center justify-end gap-1.5 text-[10px]">
                                <PnLText value={item.change24h_pct} suffix="%" />
                                <span
                                  className={
                                    item.is_capital_compatible
                                      ? "rounded bg-[#16C784]/15 px-1 text-[#16C784]"
                                      : "rounded bg-[#EA3943]/15 px-1 text-[#EA3943]"
                                  }
                                >
                                  {item.capital_hint}
                                </span>
                              </div>
                            </div>
                            {isSelected ? <Check className="h-4 w-4 text-[#00E5FF]" /> : null}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}
