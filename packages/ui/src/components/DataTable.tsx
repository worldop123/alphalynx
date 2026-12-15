"use client";

import { ArrowDown, ArrowUp, ArrowUpDown, Columns3, Search } from "lucide-react";
import { useEffect, useMemo, useState, type ReactElement, type ReactNode } from "react";
import { useLynxUiTranslation } from "../i18n";
import { cn } from "../utils";
import { EmptyState } from "./Feedback";

export interface DataTableColumn<T> {
  id: string;
  header: string;
  accessor: (row: T) => ReactNode;
  sortValue?: (row: T) => string | number;
  filterValue?: (row: T) => string;
  align?: "left" | "center" | "right";
  defaultVisible?: boolean;
}

export interface DataTableProps<T> {
  data: T[];
  columns: DataTableColumn<T>[];
  rowKey: (row: T, index: number) => string;
  pageSize?: number;
  searchable?: boolean;
  className?: string;
}

/**
 * 响应式金融数据表（支持多列排序、关键词过滤、分页与列显隐配置）。
 */
export function DataTable<T>({
  data,
  columns,
  rowKey,
  pageSize = 8,
  searchable = true,
  className,
}: DataTableProps<T>): ReactElement {
  const { t } = useLynxUiTranslation();
  const [isMobile, setIsMobile] = useState(false);
  const [query, setQuery] = useState("");
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [page, setPage] = useState(1);
  const [colMenuOpen, setColMenuOpen] = useState(false);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return undefined;
    }
    const mq = window.matchMedia("(max-width: 767px)");
    const update = (): void => {
      setIsMobile(mq.matches);
    };
    update();
    mq.addEventListener("change", update);
    return () => {
      mq.removeEventListener("change", update);
    };
  }, []);
  const [visibleMap, setVisibleMap] = useState<Record<string, boolean>>(() => {
    const init: Record<string, boolean> = {};
    for (const col of columns) {
      init[col.id] = col.defaultVisible ?? true;
    }
    return init;
  });

  const visibleCols = useMemo(
    () => columns.filter((c) => visibleMap[c.id] !== false),
    [columns, visibleMap]
  );

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) {
      return data;
    }
    return data.filter((row) =>
      columns.some((col) => {
        if (col.filterValue) {
          return col.filterValue(row).toLowerCase().includes(q);
        }
        if (col.sortValue) {
          return String(col.sortValue(row)).toLowerCase().includes(q);
        }
        return false;
      })
    );
  }, [columns, data, query]);

  const sorted = useMemo(() => {
    if (!sortCol) {
      return filtered;
    }
    const target = columns.find((c) => c.id === sortCol);
    if (!target?.sortValue) {
      return filtered;
    }
    const getter = target.sortValue;
    return [...filtered].sort((a, b) => {
      const av = getter(a);
      const bv = getter(b);
      if (typeof av === "number" && typeof bv === "number") {
        return sortDir === "asc" ? av - bv : bv - av;
      }
      return sortDir === "asc"
        ? String(av).localeCompare(String(bv))
        : String(bv).localeCompare(String(av));
    });
  }, [columns, filtered, sortCol, sortDir]);

  const totalPages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const safePage = Math.min(page, totalPages);
  const paged = useMemo(
    () => sorted.slice((safePage - 1) * pageSize, safePage * pageSize),
    [pageSize, safePage, sorted]
  );

  const toggleSort = (col: DataTableColumn<T>): void => {
    if (!col.sortValue) {
      return;
    }
    if (sortCol !== col.id) {
      setSortCol(col.id);
      setSortDir("asc");
    } else if (sortDir === "asc") {
      setSortDir("desc");
    } else {
      setSortCol(null);
    }
    setPage(1);
  };

  return (
    <div data-testid="lynx-data-table" className={cn("lynx-glass rounded-xl p-3 sm:p-4", className)}>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        {searchable ? (
          <div className="relative w-full sm:w-64">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[var(--lynx-text-muted)]" />
            <input
              type="text"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setPage(1);
              }}
              placeholder={t("searchPlaceholder")}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/20 py-1.5 pl-8 pr-3 text-xs text-[var(--lynx-text)] placeholder:text-[var(--lynx-text-muted)] focus:border-[#00E5FF] focus:outline-none"
            />
          </div>
        ) : (
          <div />
        )}

        <div className="relative">
          <button
            type="button"
            onClick={() => {
              setColMenuOpen((prev) => !prev);
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--lynx-glass-border)] px-2.5 py-1.5 text-xs text-[var(--lynx-text-muted)] hover:border-[#00E5FF]/50 hover:text-[var(--lynx-text)]"
          >
            <Columns3 className="h-3.5 w-3.5" />
            <span>{t("columns")}</span>
          </button>
          {colMenuOpen ? (
            <div className="lynx-glass absolute right-0 z-20 mt-1.5 min-w-[150px] rounded-lg p-2 shadow-xl">
              {columns.map((col) => (
                <label
                  key={col.id}
                  className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-xs hover:bg-white/5"
                >
                  <input
                    type="checkbox"
                    checked={visibleMap[col.id] !== false}
                    onChange={(e) => {
                      setVisibleMap((prev) => ({ ...prev, [col.id]: e.target.checked }));
                    }}
                    className="accent-[#00E5FF]"
                  />
                  <span>{col.header}</span>
                </label>
              ))}
            </div>
          ) : null}
        </div>
      </div>

      {paged.length === 0 ? (
        <EmptyState />
      ) : isMobile ? (
        <div className="space-y-2.5">
          {paged.map((row, idx) => (
            <div
              key={`card-${rowKey(row, idx)}`}
              className="space-y-1.5 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3 text-xs"
            >
              {visibleCols.map((col) => (
                <div key={col.id} className="flex items-center justify-between gap-3">
                  <span className="shrink-0 text-[11px] text-[var(--lynx-text-muted)]">
                    {col.header}
                  </span>
                  <div className="min-w-0 truncate text-right font-medium">
                    {col.accessor(row)}
                  </div>
                </div>
              ))}
            </div>
          ))}
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-xs sm:text-sm">
            <thead>
              <tr className="border-b border-[var(--lynx-glass-border)] text-[11px] uppercase tracking-wider text-[var(--lynx-text-muted)]">
                {visibleCols.map((col) => {
                  const isSorted = sortCol === col.id;
                  return (
                    <th
                      key={col.id}
                      onClick={() => {
                        toggleSort(col);
                      }}
                      className={cn(
                        "whitespace-nowrap px-3 py-2.5 font-medium",
                        col.sortValue && "cursor-pointer select-none hover:text-[var(--lynx-text)]",
                        col.align === "right" && "text-right",
                        col.align === "center" && "text-center"
                      )}
                    >
                      <span className="inline-flex items-center gap-1">
                        {col.header}
                        {col.sortValue ? (
                          isSorted ? (
                            sortDir === "asc" ? (
                              <ArrowUp className="h-3 w-3 text-[#00E5FF]" />
                            ) : (
                              <ArrowDown className="h-3 w-3 text-[#00E5FF]" />
                            )
                          ) : (
                            <ArrowUpDown className="h-3 w-3 opacity-45" />
                          )
                        ) : null}
                      </span>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--lynx-glass-border)]">
              {paged.map((row, idx) => (
                <tr key={rowKey(row, idx)} className="transition-colors hover:bg-white/[0.03]">
                  {visibleCols.map((col) => (
                    <td
                      key={col.id}
                      className={cn(
                        "whitespace-nowrap px-3 py-2.5",
                        col.align === "right" && "text-right",
                        col.align === "center" && "text-center"
                      )}
                    >
                      {col.accessor(row)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="mt-3 flex items-center justify-between text-xs text-[var(--lynx-text-muted)]">
        <span className="lynx-mono-num">
          {t("pageInfo", { page: safePage, total: totalPages })}
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={safePage <= 1}
            onClick={() => {
              setPage((p) => Math.max(1, p - 1));
            }}
            className="rounded border border-[var(--lynx-glass-border)] px-2.5 py-1 disabled:opacity-40 hover:border-[#00E5FF]/40"
          >
            {t("prevPage")}
          </button>
          <button
            type="button"
            disabled={safePage >= totalPages}
            onClick={() => {
              setPage((p) => Math.min(totalPages, p + 1));
            }}
            className="rounded border border-[var(--lynx-glass-border)] px-2.5 py-1 disabled:opacity-40 hover:border-[#00E5FF]/40"
          >
            {t("nextPage")}
          </button>
        </div>
      </div>
    </div>
  );
}
