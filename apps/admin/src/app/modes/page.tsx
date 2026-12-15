"use client";

import { Badge, Button, Dialog } from "@alphalynx/ui";
import { ShieldCheck, Sliders } from "lucide-react";
import { useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";
import { tradingModeEditSchema, type AdminTradingModeConfig } from "../../lib/adminData";

/**
 * 5. 交易模式管理页：在线编辑各模式杠杆、单笔风险%、日亏损熔断%、总回撤熔断%（日/总回撤熔断强制开启不可关闭）。
 */
export default function AdminTradingModesPage(): ReactElement {
  const { modes, setModes, executeAuditedAction, apiClient } = useAdminContext();
  const [editing, setEditing] = useState<AdminTradingModeConfig | null>(null);
  const [maxLev, setMaxLev] = useState("3");
  const [riskPct, setRiskPct] = useState("1.5");
  const [dailyPct, setDailyPct] = useState("3");
  const [ddPct, setDdPct] = useState("12");
  const [allowedStrats, setAllowedStrats] = useState("");
  const [err, setErr] = useState<string | null>(null);

  const openEdit = (m: AdminTradingModeConfig): void => {
    setEditing(m);
    setMaxLev(String(m.maxLeverage));
    setRiskPct(String(m.perTradeRiskPct));
    setDailyPct(String(m.dailyLossCircuitPct));
    setDdPct(String(m.maxDrawdownCircuitPct));
    setAllowedStrats(m.allowedStrategies.join(", "));
    setErr(null);
  };

  const saveMode = (): void => {
    if (!editing) {
      return;
    }
    const parsed = tradingModeEditSchema.safeParse({
      maxLeverage: maxLev,
      perTradeRiskPct: riskPct,
      dailyLossCircuitPct: dailyPct,
      maxDrawdownCircuitPct: ddPct,
    });
    if (!parsed.success) {
      setErr(parsed.error.issues[0]?.message ?? "参数范围无效");
      return;
    }
    const target = editing;
    const nextAllowed = allowedStrats
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    executeAuditedAction({
      action: "trading_mode.update",
      target: target.key,
      before: {
        maxLeverage: target.maxLeverage,
        perTradeRiskPct: target.perTradeRiskPct,
        dailyLossCircuitPct: target.dailyLossCircuitPct,
        maxDrawdownCircuitPct: target.maxDrawdownCircuitPct,
        allowedStrategies: target.allowedStrategies,
      },
      after: { ...parsed.data, allowedStrategies: nextAllowed },
      onExecute: () => {
        setModes((prev) =>
          prev.map((item) =>
            item.key === target.key
              ? { ...item, ...parsed.data, allowedStrategies: nextAllowed }
              : item
          )
        );
        setEditing(null);
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminUpdateTradingMode(
          target.key,
          {
            max_leverage: String(parsed.data.maxLeverage),
            risk_per_trade_pct: String(parsed.data.perTradeRiskPct),
            daily_loss_limit_pct: String(parsed.data.dailyLossCircuitPct),
            max_drawdown_limit_pct: String(parsed.data.maxDrawdownCircuitPct),
            allowed_strategies: nextAllowed,
            is_circuit_breaker_enabled: true,
          },
          totpCode
        );
      },
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Sliders className="h-6 w-6 text-[#00E5FF]" />
            <span>交易模式风控参数管理</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            同步至 trading_modes 表与 Lynx Shield 引擎；日亏损熔断与总回撤熔断在任意模式下均不可关闭
          </p>
        </div>
        <Badge variant="profit">
          <span className="inline-flex items-center gap-1">
            <ShieldCheck className="h-3.5 w-3.5" /> 强制熔断不可关闭
          </span>
        </Badge>
      </div>

      <div className="lynx-glass overflow-x-auto rounded-2xl p-4 text-xs">
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
              <th className="py-2">交易模式</th>
              <th className="py-2 text-right">最大杠杆</th>
              <th className="py-2 text-right">单笔风险%</th>
              <th className="py-2 text-right">日亏损熔断%</th>
              <th className="py-2 text-right">总回撤熔断%</th>
              <th className="py-2 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--lynx-glass-border)]">
            {modes.map((m) => (
              <tr key={m.key}>
                <td className="py-3 font-bold">{m.name}</td>
                <td className="lynx-mono-num py-3 text-right text-[#00E5FF]">{m.maxLeverage}x</td>
                <td className="lynx-mono-num py-3 text-right">{m.perTradeRiskPct}%</td>
                <td className="lynx-mono-num py-3 text-right text-amber-300">
                  {m.dailyLossCircuitPct}%
                </td>
                <td className="lynx-mono-num py-3 text-right text-[#EA3943]">
                  {m.maxDrawdownCircuitPct}%
                </td>
                <td className="py-3 text-right">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      openEdit(m);
                    }}
                  >
                    调整参数 (2FA)
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Dialog
        open={editing !== null}
        onClose={() => {
          setEditing(null);
        }}
        title={`修改风控模式参数 · ${editing?.name ?? ""}`}
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最大杠杆 (x)</label>
              <input
                type="number"
                value={maxLev}
                onChange={(e) => {
                  setMaxLev(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">单笔风险 (%)</label>
              <input
                type="number"
                step="0.1"
                value={riskPct}
                onChange={(e) => {
                  setRiskPct(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">日亏损熔断 (%)</label>
              <input
                type="number"
                step="0.5"
                value={dailyPct}
                onChange={(e) => {
                  setDailyPct(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">总回撤熔断 (%)</label>
              <input
                type="number"
                step="0.5"
                value={ddPct}
                onChange={(e) => {
                  setDdPct(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">允许策略白名单（逗号分隔）</label>
            <input
              type="text"
              value={allowedStrats}
              onChange={(e) => {
                setAllowedStrats(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          {err ? <p className="text-[#EA3943]">{err}</p> : null}
          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setEditing(null);
              }}
            >
              取消
            </Button>
            <Button variant="primary" size="sm" onClick={saveMode}>
              提交变更
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
