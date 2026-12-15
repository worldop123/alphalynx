"use client";

import { Badge, Button, Dialog, PnLText } from "@alphalynx/ui";
import { AlertTriangle, Bot, Pause, Square, Terminal } from "lucide-react";
import { useMemo, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";
import type { AdminBotItem } from "../../lib/adminData";

/**
 * 3. 全局机器人监控页：按状态/交易所/策略筛选，异常高亮，支持 2FA 强制暂停/停止与查看实时日志。
 */
export default function AdminBotsMonitorPage(): ReactElement {
  const { bots, setBots, executeAuditedAction, apiClient } = useAdminContext();
  const [statusFilter, setStatusFilter] = useState("all");
  const [exchangeFilter, setExchangeFilter] = useState("all");
  const [strategyFilter, setStrategyFilter] = useState("all");
  const [logBot, setLogBot] = useState<AdminBotItem | null>(null);

  const filtered = useMemo(() => {
    return bots.filter((b) => {
      if (statusFilter !== "all" && b.status !== statusFilter) {
        return false;
      }
      if (exchangeFilter !== "all" && b.exchange !== exchangeFilter) {
        return false;
      }
      if (strategyFilter !== "all" && b.strategyCode !== strategyFilter) {
        return false;
      }
      return true;
    });
  }, [bots, exchangeFilter, statusFilter, strategyFilter]);

  const forceStatus = (bot: AdminBotItem, nextStatus: "paused" | "stopped"): void => {
    executeAuditedAction({
      action: `bot.force_${nextStatus}`,
      target: `${bot.id} (${bot.userEmail})`,
      before: { status: bot.status },
      after: { status: nextStatus },
      onExecute: () => {
        setBots((prev) => prev.map((x) => (x.id === bot.id ? { ...x, status: nextStatus } : x)));
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminForceControlBot(
          bot.id,
          { action: nextStatus === "paused" ? "pause" : "stop", reason: "admin_console_force_control" },
          totpCode
        );
      },
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Bot className="h-6 w-6 text-[#00E5FF]" />
            <span>全平台机器人监控</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            实时监控熔断与异常状态机器人，管理员可在 2FA 验证后强制暂停或停止任意租户机器人
          </p>
        </div>

        <div className="flex flex-wrap gap-2 text-xs">
          <select
            aria-label="Filter status"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
          >
            <option value="all">全部状态</option>
            <option value="running">running</option>
            <option value="paused">paused</option>
            <option value="circuit_broken">circuit_broken</option>
            <option value="error">error</option>
          </select>
          <select
            aria-label="Filter exchange"
            value={exchangeFilter}
            onChange={(e) => {
              setExchangeFilter(e.target.value);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
          >
            <option value="all">全部交易所</option>
            <option value="okx">OKX</option>
            <option value="binance">Binance</option>
            <option value="bybit">Bybit</option>
          </select>
          <select
            aria-label="Filter strategy"
            value={strategyFilter}
            onChange={(e) => {
              setStrategyFilter(e.target.value);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
          >
            <option value="all">全部策略</option>
            <option value="trend_following">trend_following</option>
            <option value="futures_grid">futures_grid</option>
            <option value="funding_arbitrage">funding_arbitrage</option>
          </select>
        </div>
      </div>

      <div className="space-y-3">
        {filtered.map((bot) => {
          const isAnomaly = bot.status === "error" || bot.status === "circuit_broken";
          return (
            <div
              key={bot.id}
              data-testid={`admin-bot-${bot.id}`}
              className={`lynx-glass rounded-2xl p-4 text-xs ${
                isAnomaly ? "border-[#EA3943]/70 bg-[#EA3943]/10" : ""
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-bold">{bot.name}</span>
                    <Badge variant={isAnomaly ? "loss" : bot.status === "running" ? "profit" : "warning"}>
                      {bot.status}
                    </Badge>
                    <Badge variant="cyan">{bot.exchange.toUpperCase()}</Badge>
                    <Badge variant="purple">{bot.strategyCode}</Badge>
                    <span className="lynx-mono-num text-[var(--lynx-text-muted)]">
                      {bot.userEmail} · {bot.symbol}
                    </span>
                  </div>
                  {bot.anomalyReason ? (
                    <div className="flex items-center gap-1.5 text-[#EA3943]">
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                      <span>异常原因：{bot.anomalyReason}</span>
                    </div>
                  ) : null}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <PnLText value={bot.pnlUsdt} suffix="USDT" />
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      setLogBot(bot);
                    }}
                  >
                    <Terminal className="h-3.5 w-3.5" />
                    <span>日志</span>
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      forceStatus(bot, "paused");
                    }}
                  >
                    <Pause className="h-3.5 w-3.5" />
                    <span>强制暂停</span>
                  </Button>
                  <Button
                    variant="danger"
                    size="sm"
                    onClick={() => {
                      forceStatus(bot, "stopped");
                    }}
                  >
                    <Square className="h-3.5 w-3.5" />
                    <span>强制停止</span>
                  </Button>
                </div>
              </div>
            </div>
          );
        })}
      </div>

      <Dialog
        open={logBot !== null}
        onClose={() => {
          setLogBot(null);
        }}
        title={`机器人运行日志 · ${logBot?.name ?? ""}`}
      >
        <pre className="lynx-mono-num max-h-64 overflow-y-auto rounded-xl bg-black/50 p-3 text-[11px] leading-6 text-emerald-300">
          {logBot?.logs.join("\n") ?? ""}
        </pre>
      </Dialog>
    </div>
  );
}
