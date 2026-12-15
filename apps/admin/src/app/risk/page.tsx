"use client";

import { Badge, Button, ConfirmDangerDialog, asStr } from "@alphalynx/ui";
import { AlertOctagon, ShieldAlert } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";

/**
 * 7. 全局风控中心：平台级熔断参数、全局紧急停止开关（停开新仓 / 平掉全仓，含二次输入确认+强制2FA）、交易所暂停开关与风险事件日志。
 */
export default function AdminRiskCenterPage(): ReactElement {
  const {
    killSwitchStopNew,
    setKillSwitchStopNew,
    killSwitchCloseAll,
    setKillSwitchCloseAll,
    executeAuditedAction,
    apiClient,
    isAuthenticated,
  } = useAdminContext();

  const [btcFlashPct, setBtcFlashPct] = useState("6.0");
  const [confirmMode, setConfirmMode] = useState<"stop_new" | "close_all" | null>(null);
  const [exchangePaused, setExchangePaused] = useState<Record<string, boolean>>({
    okx: false,
    binance: false,
    bybit: false,
    deribit: false,
  });
  const [riskEvents, setRiskEvents] = useState([
    { id: "re-1", rule: "DAILY_LOSS_CIRCUIT", target: "bot-009 (quant.studio@io.dev)", action: "REJECT + 停止开新仓", time: "2026-12-14 02:02:11Z" },
    { id: "re-2", rule: "SELF_TRADE_PREVENTION", target: "usr-1001 (BTC/USDT)", action: "REJECT", time: "2026-12-14 01:25:19Z" },
    { id: "re-3", rule: "FAT_FINGER_DEVIATION", target: "bot-014 (SOL/USDT)", action: "REDUCE (-25%)", time: "2026-12-14 00:40:02Z" },
  ]);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }
    void Promise.all([
      apiClient.adminGetPlatformRiskStatus(),
      apiClient.adminListRiskEvents(),
    ]).then(([statusRes, eventsRes]) => {
      const s = statusRes.data as {
        global_emergency_stop?: boolean;
        paused_exchanges?: string[];
        extreme_market_threshold_pct?: string;
      };
      setKillSwitchStopNew(Boolean(s.global_emergency_stop));
      if (s.extreme_market_threshold_pct) {
        setBtcFlashPct(s.extreme_market_threshold_pct);
      }
      const pausedSet = new Set(s.paused_exchanges ?? []);
      setExchangePaused((prev) => {
        const next: Record<string, boolean> = {};
        for (const k of Object.keys(prev)) {
          next[k] = pausedSet.has(k);
        }
        return next;
      });
      setRiskEvents(
        eventsRes.data.map((ev) => ({
          id: asStr(ev.id),
          rule: asStr(ev.rule_code),
          target: `${asStr(ev.symbol, "ALL")} (${asStr(ev.decision)})`,
          action: asStr(ev.reason ?? ev.action),
          time: asStr(ev.occurred_at),
        }))
      );
    }).catch(() => undefined);
  }, [apiClient, isAuthenticated, setKillSwitchStopNew]);

  const handleConfirmDanger = (): void => {
    const mode = confirmMode;
    setConfirmMode(null);
    if (mode === "stop_new") {
      const next = !killSwitchStopNew;
      executeAuditedAction({
        action: "risk.kill_switch.stop_new_entries",
        target: "platform_global",
        before: { stopNewEntries: killSwitchStopNew },
        after: { stopNewEntries: next },
        onExecute: () => {
          setKillSwitchStopNew(next);
        },
        onExecuteAsync: async (totpCode) => {
          await apiClient.adminToggleEmergencyStop(next, "admin_kill_switch_stop_new", totpCode);
        },
      });
    } else if (mode === "close_all") {
      const next = !killSwitchCloseAll;
      executeAuditedAction({
        action: "risk.kill_switch.close_all_positions",
        target: "platform_global",
        before: { closeAllPositions: killSwitchCloseAll },
        after: { closeAllPositions: next },
        onExecute: () => {
          setKillSwitchCloseAll(next);
        },
        onExecuteAsync: async (totpCode) => {
          await apiClient.adminToggleEmergencyStop(next, "admin_kill_switch_close_all", totpCode);
        },
      });
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight text-[#EA3943]">
          <ShieldAlert className="h-6 w-6" />
          <span>Lynx Shield · 全局风控中心</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          操控平台级极端行情熔断、交易所通道暂停与全平台紧急停止开关（均需输入确认词 + 强制 2FA）
        </p>
      </div>

      {/* 全局紧急开关 */}
      <div className="rounded-2xl border border-[#EA3943]/50 bg-[#EA3943]/10 p-5">
        <div className="mb-3 flex items-center gap-2 text-sm font-bold text-[#EA3943]">
          <AlertOctagon className="h-5 w-5" />
          <span>全局紧急停止开关（Kill Switch）</span>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="lynx-glass flex items-center justify-between gap-3 rounded-xl p-4 text-xs">
            <div>
              <div className="font-bold">1. 全平台停止新开仓</div>
              <div className="mt-1 text-[var(--lynx-text-muted)]">
                拒绝全平台全部机器人与策略的开仓信号，保留平仓与止损能力
              </div>
            </div>
            <Button
              variant={killSwitchStopNew ? "profit" : "danger"}
              size="sm"
              onClick={() => {
                setConfirmMode("stop_new");
              }}
            >
              {killSwitchStopNew ? "解除禁开新仓" : "触发禁开新仓"}
            </Button>
          </div>

          <div className="lynx-glass flex items-center justify-between gap-3 rounded-xl p-4 text-xs">
            <div>
              <div className="font-bold">2. 全平台紧急平掉全部仓位</div>
              <div className="mt-1 text-[var(--lynx-text-muted)]">
                向全部活跃机器人广播紧急全平并撤单指令（最高风险级别）
              </div>
            </div>
            <Button
              variant={killSwitchCloseAll ? "profit" : "danger"}
              size="sm"
              onClick={() => {
                setConfirmMode("close_all");
              }}
            >
              {killSwitchCloseAll ? "重置全平开关" : "紧急全平全部仓位"}
            </Button>
          </div>
        </div>
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        {/* 平台级极端行情熔断 */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">平台级极端行情熔断参数</h2>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">
              BTC 5 分钟剧烈涨跌幅禁开新仓阈值 (%)
            </label>
            <input
              type="number"
              step="0.5"
              value={btcFlashPct}
              onChange={(e) => {
                setBtcFlashPct(e.target.value);
              }}
              className="lynx-mono-num w-40 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              executeAuditedAction({
                action: "risk.platform_circuit.update",
                target: "btc_5m_threshold",
                before: {},
                after: { btcFlashPct: Number(btcFlashPct) },
                onExecute: () => undefined,
                onExecuteAsync: async (totpCode) => {
                  await apiClient.adminUpdateExtremeMarket(
                    { btc_5m_change_pct: "0", extreme_market_threshold_pct: btcFlashPct },
                    totpCode
                  );
                },
              });
            }}
          >
            保存平台熔断阈值 (2FA)
          </Button>
        </div>

        {/* 交易所级暂停开关 */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">交易所级别暂停开关（交易所维护 / API 异常时启用）</h2>
          <div className="grid grid-cols-2 gap-2.5">
            {Object.entries(exchangePaused).map(([ex, paused]) => (
              <div
                key={ex}
                className="flex items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              >
                <span className="font-bold uppercase">{ex}</span>
                <Button
                  variant={paused ? "profit" : "outline"}
                  size="sm"
                  onClick={() => {
                    executeAuditedAction({
                      action: paused ? "risk.exchange.resume" : "risk.exchange.pause",
                      target: ex,
                      before: { paused },
                      after: { paused: !paused },
                      onExecute: () => {
                        setExchangePaused((prev) => ({ ...prev, [ex]: !paused }));
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminPauseExchange(
                          ex,
                          !paused,
                          !paused ? "admin_pause" : "admin_resume",
                          totpCode
                        );
                      },
                    });
                  }}
                >
                  {paused ? "恢复交易" : "暂停接入"}
                </Button>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* 风险事件日志 */}
      <div className="lynx-glass rounded-2xl p-5 text-xs">
        <h2 className="mb-3 text-sm font-bold">近期全局风控拦截日志（risk_events）</h2>
        <div className="space-y-2">
          {riskEvents.map((ev) => (
            <div
              key={ev.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-4 py-2.5"
            >
              <div className="flex items-center gap-2">
                <Badge variant="warning">{ev.rule}</Badge>
                <span className="font-semibold">{ev.target}</span>
              </div>
              <span className="text-[#00E5FF]">{ev.action}</span>
              <span className="lynx-mono-num text-[var(--lynx-text-muted)]">{ev.time}</span>
            </div>
          ))}
        </div>
      </div>

      <ConfirmDangerDialog
        open={confirmMode !== null}
        onClose={() => {
          setConfirmMode(null);
        }}
        onConfirm={handleConfirmDanger}
        title={
          confirmMode === "close_all"
            ? "高危确认：全平台紧急平掉全部仓位"
            : "确认操作：全平台停止所有新开仓"
        }
        description="确认后将立即进入强制 2FA 校验并广播风控指令至全部交易引擎节点。"
        confirmPhrase={confirmMode === "close_all" ? "KILL ALL POSITIONS" : "STOP NEW ENTRIES"}
      />
    </div>
  );
}
