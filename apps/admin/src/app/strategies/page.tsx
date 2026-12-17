"use client";

import { Badge, Button, Dialog } from "@alphalynx/ui";
import { Layers, Plus, Trash2 } from "lucide-react";
import { useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";
import type { AdminStrategyConfig } from "../../lib/adminData";

/**
 * 4. 策略管理页：支持新增自定义策略、删除自定义策略、控制策略上下架、默认参数、可用套餐、可用模式、展示排序与文案。
 */
export default function AdminStrategiesPage(): ReactElement {
  const { strategies, setStrategies, executeAuditedAction, apiClient } = useAdminContext();
  const [editing, setEditing] = useState<AdminStrategyConfig | null>(null);
  const [stratName, setStratName] = useState("");
  const [sortOrder, setSortOrder] = useState("1");
  const [minTier, setMinTier] = useState<"free" | "pro" | "elite" | "team">("free");
  const [allowedModes, setAllowedModes] = useState<string[]>(["steady", "balanced", "aggressive"]);
  const [defaultParams, setDefaultParams] = useState("");
  const [copyText, setCopyText] = useState("");

  const [createOpen, setCreateOpen] = useState(false);
  const [newCode, setNewCode] = useState("");
  const [newName, setNewName] = useState("");
  const [newCategory, setNewCategory] = useState("custom");
  const [newDesc, setNewDesc] = useState("");
  const [newParams, setNewParams] = useState('{"position_pct": 10, "stop_loss_pct": 5}');
  const [newOrder, setNewOrder] = useState("100");
  const [newMinTier, setNewMinTier] = useState<"free" | "pro" | "elite" | "team">("pro");
  const [newModes, setNewModes] = useState<string[]>(["steady", "balanced", "aggressive"]);
  const [createErr, setCreateErr] = useState<string | null>(null);

  const toggleListing = (s: AdminStrategyConfig): void => {
    const nextEnabled = !s.enabled;
    executeAuditedAction({
      action: nextEnabled ? "strategy.publish" : "strategy.unpublish",
      target: s.code,
      before: { enabled: s.enabled },
      after: { enabled: nextEnabled },
      onExecute: () => {
        setStrategies((prev) =>
          prev.map((item) => (item.code === s.code ? { ...item, enabled: nextEnabled } : item))
        );
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminPatchStrategy(s.code, { enabled: nextEnabled }, totpCode);
      },
    });
  };

  const openEdit = (s: AdminStrategyConfig): void => {
    setEditing(s);
    setStratName(s.name);
    setSortOrder(String(s.sortOrder));
    setMinTier(s.minTier);
    setAllowedModes(s.allowedModes);
    setDefaultParams(s.defaultParamsSummary);
    setCopyText(s.copySummary);
  };

  const saveEdit = (): void => {
    if (!editing) {
      return;
    }
    const target = editing;
    const nextOrder = Number(sortOrder);
    let parsedParams: Record<string, unknown> | undefined;
    try {
      const obj = JSON.parse(defaultParams || "{}") as unknown;
      if (obj && typeof obj === "object" && !Array.isArray(obj)) {
        parsedParams = obj as Record<string, unknown>;
      }
    } catch {
      parsedParams = undefined;
    }
    executeAuditedAction({
      action: "strategy.config.update",
      target: target.code,
      before: {
        name: target.name,
        sortOrder: target.sortOrder,
        minTier: target.minTier,
        allowedModes: target.allowedModes,
        defaultParamsSummary: target.defaultParamsSummary,
      },
      after: {
        name: stratName,
        sortOrder: nextOrder,
        minTier,
        allowedModes,
        defaultParamsSummary: defaultParams,
        copySummary: copyText,
      },
      onExecute: () => {
        setStrategies((prev) =>
          prev.map((item) =>
            item.code === target.code
              ? {
                  ...item,
                  name: stratName || item.name,
                  sortOrder: nextOrder,
                  minTier,
                  allowedModes,
                  defaultParamsSummary: defaultParams,
                  copySummary: copyText,
                }
              : item
          )
        );
        setEditing(null);
      },
      onExecuteAsync: async (totpCode) => {
        const tiers = ["free", "pro", "elite", "team"];
        const idx = tiers.indexOf(minTier);
        await apiClient.adminPatchStrategy(
          target.code,
          {
            name: stratName.trim() || target.name,
            description: copyText,
            ...(parsedParams ? { default_params: parsedParams } : {}),
            sort_order: Number.isFinite(nextOrder) ? nextOrder : target.sortOrder,
            allowed_plans: idx >= 0 ? tiers.slice(idx) : ["free", "pro", "elite", "team"],
            allowed_modes: allowedModes,
          },
          totpCode
        );
      },
    });
  };

  const handleCreateStrategy = (): void => {
    const code = newCode.trim().toLowerCase();
    if (!/^[a-z0-9_-]{2,64}$/.test(code)) {
      setCreateErr("策略代码仅支持 2-64 位字母、数字、下划线或短横线");
      return;
    }
    if (!newName.trim()) {
      setCreateErr("请输入策略展示名称");
      return;
    }
    let parsedParams: Record<string, unknown> = {};
    try {
      const obj = JSON.parse(newParams || "{}") as unknown;
      if (obj && typeof obj === "object" && !Array.isArray(obj)) {
        parsedParams = obj as Record<string, unknown>;
      }
    } catch {
      setCreateErr("默认参数模板必须是合法 JSON 对象");
      return;
    }
    setCreateErr(null);
    const tiers = ["free", "pro", "elite", "team"];
    const idx = tiers.indexOf(newMinTier);
    const allowedPlans = idx >= 0 ? tiers.slice(idx) : tiers;
    const orderNum = Number(newOrder) || 100;
    executeAuditedAction({
      action: "strategy.create",
      target: code,
      before: {},
      after: { code, name: newName.trim(), minTier: newMinTier, allowedModes: newModes },
      onExecute: () => {
        setStrategies((prev) => [
          ...prev,
          {
            code,
            name: newName.trim(),
            enabled: true,
            sortOrder: orderNum,
            minTier: newMinTier,
            allowedModes: newModes,
            defaultParamsSummary: JSON.stringify(parsedParams),
            copySummary: newDesc.trim(),
            isCustom: true,
          },
        ]);
        setCreateOpen(false);
        setNewCode("");
        setNewName("");
        setNewDesc("");
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminCreateStrategy(
          {
            strategy_key: code,
            name: newName.trim(),
            description: newDesc.trim(),
            category: newCategory.trim() || "custom",
            default_params: parsedParams,
            allowed_plans: allowedPlans,
            allowed_modes: newModes,
            sort_order: orderNum,
            enabled: true,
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
            <Layers className="h-6 w-6 text-[#00E5FF]" />
            <span>策略管理与上下架配置</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            管理前端策略广场的上下架状态、新增自定义策略模板、展示排序、默认参数模板、可用套餐与风险模式范围
          </p>
        </div>
        <Button
          variant="primary"
          size="sm"
          onClick={() => {
            setCreateErr(null);
            setCreateOpen(true);
          }}
        >
          <Plus className="h-3.5 w-3.5" />
          <span>新增自定义策略</span>
        </Button>
      </div>

      <div className="space-y-3">
        {[...strategies]
          .sort((a, b) => a.sortOrder - b.sortOrder)
          .map((s) => (
            <div key={s.code} className="lynx-glass rounded-2xl p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="lynx-mono-num text-[11px] text-[#00E5FF]">#{s.sortOrder}</span>
                    <span className="text-sm font-bold">{s.name}</span>
                    <Badge variant={s.enabled ? "profit" : "loss"}>
                      {s.enabled ? "已上架" : "已下架"}
                    </Badge>
                    <Badge variant="purple">最低套餐：{s.minTier.toUpperCase()}</Badge>
                  </div>
                  <div className="break-all text-[var(--lynx-text-muted)]">
                    文案：{s.copySummary || "核心量化策略模板"} · 默认参数：{s.defaultParamsSummary}
                  </div>
                  <div className="text-[11px] text-slate-400">
                    允许交易模式：{s.allowedModes.join(" / ")}
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      openEdit(s);
                    }}
                  >
                    编辑配置
                  </Button>
                  <Button
                    variant={s.enabled ? "danger" : "profit"}
                    size="sm"
                    onClick={() => {
                      toggleListing(s);
                    }}
                  >
                    {s.enabled ? "下架" : "上架"}
                  </Button>
                  {s.isCustom ? (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        executeAuditedAction({
                          action: "strategy.delete",
                          target: s.code,
                          before: { code: s.code },
                          after: { deleted: true },
                          onExecute: () => {
                            setStrategies((prev) => prev.filter((x) => x.code !== s.code));
                          },
                          onExecuteAsync: async (totpCode) => {
                            await apiClient.adminDeleteStrategy(s.code, totpCode);
                          },
                        });
                      }}
                    >
                      <Trash2 className="h-3.5 w-3.5 text-[#EA3943]" />
                    </Button>
                  ) : null}
                </div>
              </div>
            </div>
          ))}
      </div>

      <Dialog
        open={editing !== null}
        onClose={() => {
          setEditing(null);
        }}
        title={`编辑策略配置 · ${editing?.name ?? ""}`}
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">策略展示名称</label>
            <input
              type="text"
              value={stratName}
              onChange={(e) => {
                setStratName(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">排序优先级</label>
              <input
                type="number"
                value={sortOrder}
                onChange={(e) => {
                  setSortOrder(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最低可用套餐</label>
              <select
                value={minTier}
                onChange={(e) => {
                  setMinTier(e.target.value as typeof minTier);
                }}
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              >
                <option value="free">Free</option>
                <option value="pro">Pro</option>
                <option value="elite">Elite</option>
                <option value="team">Team</option>
              </select>
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">允许交易模式</label>
            <div className="flex flex-wrap gap-3">
              {["steady", "balanced", "aggressive", "extreme"].map((m) => (
                <label key={m} className="inline-flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={allowedModes.includes(m)}
                    onChange={(e) => {
                      setAllowedModes((prev) =>
                        e.target.checked ? [...new Set([...prev, m])] : prev.filter((x) => x !== m)
                      );
                    }}
                  />
                  <span>{m}</span>
                </label>
              ))}
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">默认参数模板 (JSON)</label>
            <input
              type="text"
              value={defaultParams}
              onChange={(e) => {
                setDefaultParams(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">广场展示文案</label>
            <input
              type="text"
              value={copyText}
              onChange={(e) => {
                setCopyText(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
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
            <Button variant="primary" size="sm" onClick={saveEdit}>
              保存策略配置
            </Button>
          </div>
        </div>
      </Dialog>

      <Dialog
        open={createOpen}
        onClose={() => {
          setCreateOpen(false);
        }}
        title="新增自定义策略模板"
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">策略唯一代码 (key)</label>
              <input
                type="text"
                value={newCode}
                onChange={(e) => {
                  setNewCode(e.target.value);
                }}
                placeholder="如 custom_breakout_v1"
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">策略展示名称</label>
              <input
                type="text"
                value={newName}
                onChange={(e) => {
                  setNewName(e.target.value);
                }}
                placeholder="如 自定义突破策略"
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">分类标签</label>
              <input
                type="text"
                value={newCategory}
                onChange={(e) => {
                  setNewCategory(e.target.value);
                }}
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">排序优先级</label>
              <input
                type="number"
                value={newOrder}
                onChange={(e) => {
                  setNewOrder(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">最低可用套餐</label>
            <select
              value={newMinTier}
              onChange={(e) => {
                setNewMinTier(e.target.value as typeof newMinTier);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            >
              <option value="free">Free</option>
              <option value="pro">Pro</option>
              <option value="elite">Elite</option>
              <option value="team">Team</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">允许交易模式</label>
            <div className="flex flex-wrap gap-3">
              {["conservative", "steady", "balanced", "aggressive", "extreme"].map((m) => (
                <label key={m} className="inline-flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={newModes.includes(m)}
                    onChange={(e) => {
                      setNewModes((prev) =>
                        e.target.checked ? [...new Set([...prev, m])] : prev.filter((x) => x !== m)
                      );
                    }}
                  />
                  <span>{m}</span>
                </label>
              ))}
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">默认参数模板 (JSON)</label>
            <input
              type="text"
              value={newParams}
              onChange={(e) => {
                setNewParams(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">策略简介文案</label>
            <input
              type="text"
              value={newDesc}
              onChange={(e) => {
                setNewDesc(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          {createErr ? <p className="text-[#EA3943]">{createErr}</p> : null}
          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setCreateOpen(false);
              }}
            >
              取消
            </Button>
            <Button variant="primary" size="sm" onClick={handleCreateStrategy}>
              确认新增策略
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
