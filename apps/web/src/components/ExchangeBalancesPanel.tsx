"use client";

import { Badge, Button, FlashCell, PnLText, asNum, asStr, formatFriendlyTime } from "@alphalynx/ui";
import {
  AlertTriangle,
  ArrowUpRight,
  Coins,
  RefreshCw,
  ShieldCheck,
  Wallet,
  Wifi,
  WifiOff,
} from "lucide-react";
import Link from "next/link";
import { useMemo, useState, type ReactElement } from "react";
import type { UserStreamSnapshot } from "../lib/realtime/userStreamMerge";

export interface BalanceAssetChip {
  currency: string;
  free: string;
  used: string;
  total: string;
}

export interface ExchangeBalanceRow {
  id: string;
  exchange: string;
  env: string;
  label: string;
  maskedKey: string;
  wsStatus: string;
  lastError: string | null;
  freeUsdt: number | null;
  usedUsdt: number | null;
  totalUsdt: number | null;
  equityUsdt: number;
  unrealizedPnlUsdt: number | null;
  marginRatioPct: number | null;
  assets: BalanceAssetChip[];
  updatedAtMs: number;
}

interface ExchangeBalancesPanelProps {
  accounts: Array<Record<string, unknown>>;
  userStreamSnapshot: UserStreamSnapshot | null;
  syncingAccountId: string | null;
  onSyncAccount: (accountId: string) => void;
  onRefreshAll?: () => void;
  refreshingAll?: boolean;
}

const EXCHANGE_ACCENT: Record<string, string> = {
  okx: "from-[#00E5FF]/25 to-[#0284C7]/15 text-[#00E5FF] border-[#00E5FF]/35",
  binance: "from-amber-400/25 to-yellow-500/10 text-amber-400 border-amber-400/35",
  bybit: "from-orange-400/25 to-amber-500/10 text-orange-400 border-orange-400/35",
  bitget: "from-teal-400/25 to-emerald-500/10 text-teal-400 border-teal-400/35",
  gate: "from-violet-400/25 to-purple-500/10 text-violet-400 border-violet-400/35",
};

function parseStreamUsdt(balances: unknown): {
  free: number | null;
  used: number | null;
  total: number | null;
  assets: BalanceAssetChip[];
} {
  const entries: Array<Record<string, unknown>> = [];
  if (Array.isArray(balances)) {
    for (const item of balances) {
      if (item && typeof item === "object") entries.push(item as Record<string, unknown>);
    }
  } else if (balances && typeof balances === "object") {
    for (const [cur, val] of Object.entries(balances as Record<string, unknown>)) {
      if (val && typeof val === "object") {
        entries.push({ currency: cur, ...(val as Record<string, unknown>) });
      }
    }
  }
  let free: number | null = null;
  let used: number | null = null;
  let total: number | null = null;
  const assets: BalanceAssetChip[] = [];
  for (const e of entries) {
    const cur = asStr(e.currency, "").toUpperCase();
    if (!cur) continue;
    const f = asNum(e.free ?? e.available, 0);
    const u = asNum(e.used ?? e.frozen, 0);
    const t = asNum(e.total, f + u);
    if (cur === "USDT") {
      free = f;
      used = u;
      total = t;
    }
    if (t >= 0.0001 || ((cur === "BTC" || cur === "ETH") && t > 1e-6)) {
      assets.push({
        currency: cur,
        free: Number(f.toFixed(6)).toString(),
        used: Number(u.toFixed(6)).toString(),
        total: Number(t.toFixed(6)).toString(),
      });
    }
  }
  return { free, used, total, assets: assets.slice(0, 8) };
}

function formatAmount(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "--";
  return v.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function shortErrorSummary(err: string): string {
  if (err.includes("restricted location") || err.includes("Eligibility")) {
    return "服务器所在区域受交易所接口访问限制";
  }
  if (err.includes("50119") || err.includes("doesn't exist")) {
    return "API Key 已失效或不存在，请检查或更换";
  }
  if (err.includes("熔断器")) {
    return "连续连接异常已触发保护性熔断重连";
  }
  return err.length > 90 ? `${err.slice(0, 90)}...` : err;
}

/**
 * 多交易所真实可用余额矩阵：汇聚全部实盘 / 模拟盘 / 测试网账户的实时可用 USDT、冻结保证金、多币种持仓与同步健康状态。
 */
export function ExchangeBalancesPanel({
  accounts,
  userStreamSnapshot,
  syncingAccountId,
  onSyncAccount,
  onRefreshAll,
  refreshingAll = false,
}: ExchangeBalancesPanelProps): ReactElement {
  const [envTab, setEnvTab] = useState<"all" | "live" | "sim">("all");

  const rows = useMemo<ExchangeBalanceRow[]>(() => {
    const streamMap = new Map((userStreamSnapshot?.accounts ?? []).map((a) => [a.account_id, a]));
    return accounts
      .map((acc) => {
        const id = asStr(acc.id);
        const exchange = asStr(acc.exchange, "okx").toLowerCase();
        const env = asStr(acc.env, "demo").toLowerCase();
        const health =
          acc.sync_health && typeof acc.sync_health === "object"
            ? (acc.sync_health as Record<string, unknown>)
            : {};
        const streamAcc = streamMap.get(id);
        const streamBal = parseStreamUsdt(streamAcc?.balances);

        const restAssetsRaw = Array.isArray(acc.assets)
          ? (acc.assets as Array<Record<string, unknown>>)
          : [];
        const restAssets: BalanceAssetChip[] = restAssetsRaw.map((a) => ({
          currency: asStr(a.currency),
          free: asStr(a.free, "0"),
          used: asStr(a.used, "0"),
          total: asStr(a.total, "0"),
        }));

        const freeUsdt =
          streamBal.free !== null
            ? streamBal.free
            : acc.free_usdt !== null && acc.free_usdt !== undefined
              ? asNum(acc.free_usdt, 0)
              : null;
        const usedUsdt =
          streamBal.used !== null
            ? streamBal.used
            : acc.used_usdt !== null && acc.used_usdt !== undefined
              ? asNum(acc.used_usdt, 0)
              : null;
        const totalUsdt =
          streamBal.total !== null
            ? streamBal.total
            : acc.total_usdt !== null && acc.total_usdt !== undefined
              ? asNum(acc.total_usdt, 0)
              : null;
        const equityUsdt =
          asNum(streamAcc?.pnl?.equity_usdt, 0) > 0
            ? asNum(streamAcc?.pnl?.equity_usdt, 0)
            : asNum(acc.equity_usdt ?? acc.cached_equity_usdt, totalUsdt ?? 0);
        const unrealizedPnlUsdt =
          streamAcc?.pnl?.unrealized_pnl_usdt !== undefined
            ? asNum(streamAcc.pnl.unrealized_pnl_usdt, 0)
            : acc.unrealized_pnl_usdt !== null && acc.unrealized_pnl_usdt !== undefined
              ? asNum(acc.unrealized_pnl_usdt, 0)
              : null;
        const marginRatioPct =
          acc.margin_ratio_pct !== null && acc.margin_ratio_pct !== undefined
            ? asNum(acc.margin_ratio_pct, 0)
            : null;
        const wsStatus = asStr(health.ws_status, asStr(acc.status, "unknown"));
        const lastError = health.last_error ? asStr(health.last_error) : null;
        const updatedAtMs = Math.max(
          asNum(acc.balances_updated_at_ms, 0),
          asNum(health.updated_at_ms, 0)
        );

        return {
          id,
          exchange,
          env,
          label: asStr(acc.label, `${exchange.toUpperCase()} 账户`),
          maskedKey: asStr(acc.masked_api_key),
          wsStatus,
          lastError,
          freeUsdt,
          usedUsdt,
          totalUsdt,
          equityUsdt,
          unrealizedPnlUsdt,
          marginRatioPct,
          assets: streamBal.assets.length > 0 ? streamBal.assets : restAssets,
          updatedAtMs,
        };
      })
      .sort((a, b) => {
        if (a.env === "live" && b.env !== "live") return -1;
        if (a.env !== "live" && b.env === "live") return 1;
        return b.equityUsdt - a.equityUsdt;
      });
  }, [accounts, userStreamSnapshot?.accounts]);

  const totals = useMemo(() => {
    let liveEquity = 0;
    let liveFree = 0;
    let simEquity = 0;
    let simFree = 0;
    let liveCount = 0;
    let simCount = 0;
    for (const r of rows) {
      if (r.env === "live") {
        liveCount += 1;
        liveEquity += r.equityUsdt;
        liveFree += r.freeUsdt ?? 0;
      } else {
        simCount += 1;
        simEquity += r.equityUsdt;
        simFree += r.freeUsdt ?? 0;
      }
    }
    return { liveEquity, liveFree, simEquity, simFree, liveCount, simCount };
  }, [rows]);

  const filteredRows = useMemo(() => {
    if (envTab === "live") return rows.filter((r) => r.env === "live");
    if (envTab === "sim") return rows.filter((r) => r.env !== "live");
    return rows;
  }, [envTab, rows]);

  return (
    <section className="lynx-glass rounded-2xl p-4 sm:p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Wallet className="h-4 w-4 text-[#00E5FF]" />
            <h2 className="text-sm font-bold sm:text-base">多交易所真实可用余额矩阵</h2>
            <Badge variant="cyan">{rows.length} 个已接入账户</Badge>
          </div>
          <p className="mt-0.5 text-[11px] text-[var(--lynx-text-muted)]">
            实时同步各交易所真实可用 USDT、挂单/保证金占用与多币种余额（实盘与模拟盘严格隔离统计）
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-0.5 text-[11px]">
            {(
              [
                ["all", `全部 (${rows.length})`],
                ["live", `实盘 (${totals.liveCount})`],
                ["sim", `模拟/测试网 (${totals.simCount})`],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => {
                  setEnvTab(k);
                }}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  envTab === k
                    ? "bg-[#00E5FF] text-[#0A0B0F]"
                    : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
          {onRefreshAll ? (
            <Button
              size="sm"
              variant="outline"
              loading={refreshingAll}
              onClick={onRefreshAll}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              刷新余额
            </Button>
          ) : null}
          <Link
            href="/accounts"
            className="inline-flex items-center gap-1 rounded-xl border border-[var(--lynx-glass-border)] px-3 py-1.5 text-[11px] font-medium text-[#00E5FF] hover:border-[#00E5FF]/60"
          >
            管理密钥
            <ArrowUpRight className="h-3 w-3" />
          </Link>
        </div>
      </div>

      {/* 实盘 / 模拟盘分账概览条 */}
      <div className="mb-4 grid gap-3 sm:grid-cols-2">
        <div className="rounded-xl border border-[#16C784]/30 bg-gradient-to-r from-[#16C784]/10 via-transparent to-transparent px-4 py-3">
          <div className="flex items-center justify-between text-[11px]">
            <span className="inline-flex items-center gap-1.5 font-semibold text-[#16C784]">
              <ShieldCheck className="h-3.5 w-3.5" />
              实盘真实资金汇总 (LIVE)
            </span>
            <span className="text-[var(--lynx-text-muted)]">{totals.liveCount} 个账户</span>
          </div>
          <div className="mt-1.5 flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <span className="text-[10px] text-[var(--lynx-text-muted)]">可用 USDT：</span>
              <span className="lynx-mono-num text-base font-bold text-[var(--lynx-text)]">
                ${formatAmount(totals.liveFree)}
              </span>
            </div>
            <div className="text-[11px] text-[var(--lynx-text-muted)]">
              折合净值：
              <span className="lynx-mono-num font-semibold text-[#16C784]">
                ${formatAmount(totals.liveEquity)}
              </span>
            </div>
          </div>
        </div>

        <div className="rounded-xl border border-amber-400/30 bg-gradient-to-r from-amber-400/10 via-transparent to-transparent px-4 py-3">
          <div className="flex items-center justify-between text-[11px]">
            <span className="inline-flex items-center gap-1.5 font-semibold text-amber-400">
              <Coins className="h-3.5 w-3.5" />
              官方模拟盘 & 测试网体验资金
            </span>
            <span className="text-[var(--lynx-text-muted)]">{totals.simCount} 个账户</span>
          </div>
          <div className="mt-1.5 flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <span className="text-[10px] text-[var(--lynx-text-muted)]">可用 USDT：</span>
              <span className="lynx-mono-num text-base font-bold text-[var(--lynx-text)]">
                ${formatAmount(totals.simFree)}
              </span>
            </div>
            <div className="text-[11px] text-[var(--lynx-text-muted)]">
              折合净值：
              <span className="lynx-mono-num font-semibold text-amber-400">
                ${formatAmount(totals.simEquity)}
              </span>
            </div>
          </div>
        </div>
      </div>

      {filteredRows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[var(--lynx-glass-border)] p-6 text-center text-xs text-[var(--lynx-text-muted)]">
          当前筛选条件下暂无已接入交易所账户。前往{" "}
          <Link href="/accounts" className="text-[#00E5FF] underline">
            交易所账户绑定
          </Link>{" "}
          添加实盘或官方模拟盘 API。
        </div>
      ) : (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {filteredRows.map((row) => {
            const accent =
              EXCHANGE_ACCENT[row.exchange] ??
              "from-slate-500/20 to-slate-600/10 text-slate-300 border-slate-500/30";
            const isConnected = row.wsStatus === "connected";
            const availPct =
              row.totalUsdt && row.totalUsdt > 0 && row.freeUsdt !== null
                ? Math.min(100, Math.max(0, (row.freeUsdt / row.totalUsdt) * 100))
                : row.equityUsdt > 0
                  ? 100
                  : 0;
            const syncedRel =
              row.updatedAtMs > 0 ? formatFriendlyTime(row.updatedAtMs).relative : "待对账";

            return (
              <div
                key={row.id}
                className="flex flex-col justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/75 p-4 text-xs transition hover:border-[#00E5FF]/45"
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2.5">
                      <div
                        className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border bg-gradient-to-br text-[11px] font-black tracking-tight ${accent}`}
                      >
                        {row.exchange.slice(0, 4).toUpperCase()}
                      </div>
                      <div className="min-w-0">
                        <div className="truncate font-bold text-[var(--lynx-text)]" title={row.label}>
                          {row.label}
                        </div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--lynx-text-muted)]">
                          <span className="lynx-mono-num">{row.maskedKey}</span>
                          <span>·</span>
                          <span>{syncedRel}</span>
                        </div>
                      </div>
                    </div>

                    <div className="flex shrink-0 flex-col items-end gap-1">
                      <Badge variant={row.env === "live" ? "profit" : "warning"}>
                        {row.env === "live" ? "实盘 LIVE" : row.env === "demo" ? "模拟 DEMO" : "TESTNET"}
                      </Badge>
                      <span
                        className={`inline-flex items-center gap-1 text-[10px] font-medium ${
                          isConnected ? "text-[#16C784]" : "text-amber-400"
                        }`}
                      >
                        {isConnected ? (
                          <>
                            <Wifi className="h-3 w-3" /> 实时已同步
                          </>
                        ) : (
                          <>
                            <WifiOff className="h-3 w-3" /> {row.wsStatus === "reconnecting" ? "重连中" : "待同步"}
                          </>
                        )}
                      </span>
                    </div>
                  </div>

                  {/* 核心可用余额 & 总净值（宽裕双列，避免大额数字被截断） */}
                  <div className="mt-3.5 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 px-3 py-2.5">
                    <div className="grid grid-cols-2 gap-3">
                      <div className="min-w-0">
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">可用 USDT</div>
                        <div className="lynx-mono-num mt-0.5 text-sm font-black text-[#00E5FF]">
                          <FlashCell value={row.freeUsdt ?? 0}>
                            {row.freeUsdt !== null ? formatAmount(row.freeUsdt) : "--"}
                          </FlashCell>
                        </div>
                      </div>
                      <div className="min-w-0 text-right">
                        <div className="text-[10px] text-[var(--lynx-text-muted)]">账户总净值</div>
                        <div className="lynx-mono-num mt-0.5 text-sm font-bold text-[var(--lynx-text)]">
                          <FlashCell value={row.equityUsdt}>${formatAmount(row.equityUsdt)}</FlashCell>
                        </div>
                      </div>
                    </div>
                    <div className="mt-2 flex items-center justify-between border-t border-[var(--lynx-glass-border)]/70 pt-1.5 text-[10px] text-[var(--lynx-text-muted)]">
                      <span>
                        冻结/占用：
                        <strong className="lynx-mono-num text-[var(--lynx-text)]">
                          {row.usedUsdt !== null ? formatAmount(row.usedUsdt) : "--"}
                        </strong>
                      </span>
                      {row.unrealizedPnlUsdt !== null ? (
                        <span>
                          浮盈：<PnLText value={row.unrealizedPnlUsdt} suffix="U" />
                        </span>
                      ) : null}
                    </div>
                  </div>

                  {/* 资金利用率条 */}
                  <div className="mt-2.5 space-y-1">
                    <div className="flex items-center justify-between text-[10px] text-[var(--lynx-text-muted)]">
                      <span>可用资金比例 {availPct.toFixed(1)}%</span>
                      <span>USDT 总计：{row.totalUsdt !== null ? formatAmount(row.totalUsdt) : "--"}</span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-500/20">
                      <div
                        className="h-full rounded-full bg-gradient-to-r from-[#00E5FF] to-[#16C784] transition-all"
                        style={{ width: `${String(availPct)}%` }}
                      />
                    </div>
                  </div>

                  {/* 多币种持仓胶囊 */}
                  {row.assets.length > 0 ? (
                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {row.assets.slice(0, 5).map((asset) => (
                        <span
                          key={asset.currency}
                          className="lynx-mono-num inline-flex items-center gap-1 rounded-md border border-[var(--lynx-glass-border)] bg-black/15 px-2 py-0.5 text-[10px]"
                          title={`可用 ${asset.free} / 冻结 ${asset.used} / 总计 ${asset.total}`}
                        >
                          <span className="font-bold text-[var(--lynx-text)]">{asset.currency}</span>
                          <span className="text-[var(--lynx-text-muted)]">{asset.free}</span>
                        </span>
                      ))}
                    </div>
                  ) : null}

                  {!isConnected && row.lastError ? (
                    <div className="mt-2.5 flex items-start gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-[10px] text-amber-400">
                      <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                      <span title={row.lastError}>{shortErrorSummary(row.lastError)}</span>
                    </div>
                  ) : null}
                </div>

                <div className="mt-3 flex items-center justify-between border-t border-[var(--lynx-glass-border)] pt-2.5 text-[11px]">
                  <button
                    type="button"
                    disabled={syncingAccountId === row.id}
                    onClick={() => {
                      onSyncAccount(row.id);
                    }}
                    className="inline-flex items-center gap-1 font-medium text-[#00E5FF] hover:underline disabled:opacity-50"
                  >
                    <RefreshCw
                      className={`h-3 w-3 ${syncingAccountId === row.id ? "animate-spin" : ""}`}
                    />
                    {syncingAccountId === row.id ? "正在对账..." : "立即同步余额"}
                  </button>
                  <Link
                    href={`/bots/create?exchange=${row.exchange}&env=${row.env}`}
                    className="inline-flex items-center gap-0.5 text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                  >
                    去创建机器人
                    <ArrowUpRight className="h-3 w-3" />
                  </Link>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
