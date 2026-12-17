"use client";

import { Badge, Button, Dialog, Drawer } from "@alphalynx/ui";
import { Ban, CheckCircle, Plus, Search, ShieldOff, Users } from "lucide-react";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";
import type { AdminUserItem } from "../../lib/adminData";

/**
 * 2. 用户管理页：新建用户/管理员、搜索/筛选、角色/套餐/资料/备注全量编辑、封禁/解封、重置 2FA。
 */
export default function AdminUsersPage(): ReactElement {
  const { users, setUsers, executeAuditedAction, apiClient, isAuthenticated } = useAdminContext();
  const [query, setQuery] = useState("");
  const [planFilter, setPlanFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [noteInput, setNoteInput] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [newPass, setNewPass] = useState("");
  const [newName, setNewName] = useState("");
  const [newRole, setNewRole] = useState<AdminUserItem["role"]>("user");
  const [newPlan, setNewPlan] = useState<AdminUserItem["planTier"]>("pro");

  useEffect(() => {
    if (!isAuthenticated || !selectedId) {
      return;
    }
    let cancelled = false;
    void apiClient.adminGetUserDetail(selectedId).then((res) => {
      if (cancelled) {
        return;
      }
      const d = res.data as {
        user?: { role?: string; totp_enabled?: boolean; invite_code?: string };
        exchange_accounts?: Array<{ exchange: string; env: string; masked_api_key: string }>;
        bots?: Array<{ id: string }>;
        subscription?: { plan_code?: string } | null;
        login_logs?: Array<{ ip_address: string; geo_country: string; occurred_at: string; success: boolean }>;
        invites?: Array<{ invitee_user_id: string | null }>;
      };
      setUsers((prev) =>
        prev.map((item) =>
          item.id === selectedId
            ? {
                ...item,
                planTier: (d.subscription?.plan_code ?? item.planTier) as AdminUserItem["planTier"],
                totpEnabled: d.user?.totp_enabled ?? item.totpEnabled,
                botsCount: d.bots?.length ?? item.botsCount,
                maskedAccounts: (d.exchange_accounts ?? []).map((acc) => ({
                  exchange: acc.exchange,
                  env: acc.env,
                  maskedKey: acc.masked_api_key,
                  balanceUsdt: 0,
                })),
                loginLogs: (d.login_logs ?? []).map((l) => ({
                  time: l.occurred_at,
                  ip: l.ip_address,
                  location: l.geo_country || "未知",
                  status: l.success ? "success" : "failed",
                })),
                inviteTree: {
                  invitedBy: item.inviteTree.invitedBy,
                  children: (d.invites ?? []).map((inv) => inv.invitee_user_id ?? "pending"),
                },
              }
            : item
        )
      );
    }).catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [apiClient, isAuthenticated, selectedId, setUsers]);

  const selectedUser = useMemo(
    () => users.find((u) => u.id === selectedId) ?? null,
    [selectedId, users]
  );

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return users.filter((u) => {
      if (planFilter !== "all" && u.planTier !== planFilter) {
        return false;
      }
      if (q && !u.email.toLowerCase().includes(q) && !u.id.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [planFilter, query, users]);

  const toggleBan = (u: AdminUserItem): void => {
    const nextStatus = u.status === "active" ? "banned" : "active";
    executeAuditedAction({
      action: nextStatus === "banned" ? "user.ban" : "user.unban",
      target: u.email,
      before: { status: u.status },
      after: { status: nextStatus },
      onExecute: () => {
        setUsers((prev) => prev.map((x) => (x.id === u.id ? { ...x, status: nextStatus } : x)));
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminBanUser(u.id, { is_active: nextStatus === "active" }, totpCode);
      },
    });
  };

  const changePlan = (u: AdminUserItem, nextPlan: AdminUserItem["planTier"]): void => {
    executeAuditedAction({
      action: "user.plan.adjust",
      target: u.email,
      before: { planTier: u.planTier },
      after: { planTier: nextPlan },
      onExecute: () => {
        setUsers((prev) => prev.map((x) => (x.id === u.id ? { ...x, planTier: nextPlan } : x)));
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminAdjustUserPlan(u.id, { plan_code: nextPlan }, totpCode);
      },
    });
  };

  const resetTotp = (u: AdminUserItem): void => {
    executeAuditedAction({
      action: "user.2fa.reset",
      target: u.email,
      before: { totpEnabled: u.totpEnabled },
      after: { totpEnabled: false },
      onExecute: () => {
        setUsers((prev) => prev.map((x) => (x.id === u.id ? { ...x, totpEnabled: false } : x)));
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminResetUser2fa(u.id, totpCode);
      },
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Users className="h-6 w-6 text-[#00E5FF]" />
            <span>用户管理（RBAC + 脱敏审计）</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            支持多维度详情穿透；交易所 Key 严格脱敏展示（前 4 后 4 位），敏感操作强制 2FA 审计
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[var(--lynx-text-muted)]" />
            <input
              type="text"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
              }}
              placeholder="搜索邮箱 / 用户 ID..."
              className="w-56 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 py-1.5 pl-8 pr-3"
            />
          </div>
          <select
            value={planFilter}
            onChange={(e) => {
              setPlanFilter(e.target.value);
            }}
            className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
          >
            <option value="all">全部套餐</option>
            <option value="free">Free</option>
            <option value="pro">Pro</option>
            <option value="elite">Elite</option>
            <option value="team">Team</option>
          </select>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              setCreateOpen(true);
            }}
          >
            <Plus className="h-3.5 w-3.5" />
            <span>新建用户/管理员</span>
          </Button>
        </div>
      </div>

      <div className="lynx-glass overflow-x-auto rounded-2xl p-4 text-xs">
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
              <th className="py-2">邮箱 / ID</th>
              <th className="py-2">角色 / 套餐</th>
              <th className="py-2">2FA / 状态</th>
              <th className="py-2">脱敏账户 / 机器人</th>
              <th className="py-2 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--lynx-glass-border)]">
            {filtered.map((u) => (
              <tr key={u.id} className="hover:bg-white/[0.02]">
                <td className="py-3">
                  <div className="font-bold">{u.email}</div>
                  <div className="lynx-mono-num text-[10px] text-[var(--lynx-text-muted)]">{u.id}</div>
                </td>
                <td className="py-3">
                  <div className="flex items-center gap-1.5">
                    <Badge variant="purple">{u.role}</Badge>
                    <Badge variant="cyan">{u.planTier.toUpperCase()}</Badge>
                  </div>
                </td>
                <td className="py-3">
                  <div className="flex items-center gap-1.5">
                    <Badge variant={u.totpEnabled ? "profit" : "warning"}>
                      {u.totpEnabled ? "2FA ✓" : "未绑 2FA"}
                    </Badge>
                    <Badge variant={u.status === "active" ? "profit" : "loss"}>{u.status}</Badge>
                  </div>
                </td>
                <td className="lynx-mono-num py-3 text-[var(--lynx-text-muted)]">
                  {u.accountsCount ?? u.maskedAccounts.length} 账户 · {u.botsCount} 机器人
                </td>
                <td className="py-3 text-right">
                  <div className="flex justify-end gap-1.5">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setSelectedId(u.id);
                        setNoteInput(u.notes);
                      }}
                    >
                      详情
                    </Button>
                    <Button
                      variant={u.status === "active" ? "danger" : "profit"}
                      size="sm"
                      onClick={() => {
                        toggleBan(u);
                      }}
                    >
                      {u.status === "active" ? (
                        <Ban className="h-3.5 w-3.5" />
                      ) : (
                        <CheckCircle className="h-3.5 w-3.5" />
                      )}
                      <span>{u.status === "active" ? "封禁" : "解封"}</span>
                    </Button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* 用户详情侧滑抽屉 */}
      <Drawer
        open={selectedUser !== null}
        onClose={() => {
          setSelectedId(null);
        }}
        title={`用户详情 · ${selectedUser?.email ?? ""}`}
      >
        {selectedUser ? (
          <div className="space-y-4 text-xs">
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="font-bold">基本信息、角色与套餐调整</div>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <select
                  aria-label="Adjust Role"
                  value={selectedUser.role}
                  onChange={(e) => {
                    const nextRole = e.target.value as AdminUserItem["role"];
                    executeAuditedAction({
                      action: "user.role.adjust",
                      target: selectedUser.email,
                      before: { role: selectedUser.role },
                      after: { role: nextRole },
                      onExecute: () => {
                        setUsers((prev) =>
                          prev.map((x) => (x.id === selectedUser.id ? { ...x, role: nextRole } : x))
                        );
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdateUser(selectedUser.id, { role_code: nextRole }, totpCode);
                      },
                    });
                  }}
                  className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/30 px-2.5 py-1.5"
                >
                  <option value="user">user (普通用户)</option>
                  <option value="agent">agent (代理商)</option>
                  <option value="support">support (客服)</option>
                  <option value="operator">operator (运营)</option>
                  <option value="super_admin">super_admin (超级管理员)</option>
                </select>
                <select
                  aria-label="Adjust Plan"
                  value={selectedUser.planTier}
                  onChange={(e) => {
                    changePlan(selectedUser, e.target.value as AdminUserItem["planTier"]);
                  }}
                  className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/30 px-2.5 py-1.5"
                >
                  <option value="free">Free</option>
                  <option value="pro">Pro</option>
                  <option value="elite">Elite</option>
                  <option value="team">Team</option>
                </select>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!selectedUser.totpEnabled}
                  onClick={() => {
                    resetTotp(selectedUser);
                  }}
                >
                  <ShieldOff className="h-3.5 w-3.5 text-[#EA3943]" />
                  <span>重置 2FA</span>
                </Button>
              </div>
            </div>

            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="mb-2 font-bold">已绑定交易所账户（仅脱敏展示）</div>
              {selectedUser.maskedAccounts.length === 0 ? (
                <span className="text-[var(--lynx-text-muted)]">未绑定</span>
              ) : (
                selectedUser.maskedAccounts.map((a) => (
                  <div key={a.maskedKey} className="lynx-mono-num flex justify-between py-1">
                    <span>
                      {a.exchange.toUpperCase()} ({a.env}) · {a.maskedKey}
                    </span>
                    <span className="text-[#16C784]">${a.balanceUsdt.toFixed(2)}</span>
                  </div>
                ))
              )}
            </div>

            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="mb-1.5 font-bold">邀请关系树</div>
              <div className="text-[var(--lynx-text-muted)]">
                上级邀请人：{selectedUser.inviteTree.invitedBy ?? "无（直客）"}
              </div>
              <div className="mt-1 text-slate-300">
                下级用户 ({selectedUser.inviteTree.children.length})：
                {selectedUser.inviteTree.children.join("、") || "暂无"}
              </div>
            </div>

            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="mb-1.5 font-bold">最近登录日志</div>
              {selectedUser.loginLogs.map((l) => (
                <div key={l.time} className="lynx-mono-num flex justify-between py-0.5 text-[11px]">
                  <span>
                    {l.ip} ({l.location})
                  </span>
                  <span>
                    {l.time} · {l.status}
                  </span>
                </div>
              ))}
            </div>

            <div className="space-y-2">
              <label className="block font-bold">管理员备注</label>
              <textarea
                rows={2}
                value={noteInput}
                onChange={(e) => {
                  setNoteInput(e.target.value);
                }}
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 p-2"
              />
              <Button
                variant="primary"
                size="sm"
                onClick={() => {
                  executeAuditedAction({
                    action: "user.notes.update",
                    target: selectedUser.email,
                    before: { notes: selectedUser.notes },
                    after: { notes: noteInput },
                    require2fa: false,
                    onExecute: () => {
                      setUsers((prev) =>
                        prev.map((x) => (x.id === selectedUser.id ? { ...x, notes: noteInput } : x))
                      );
                    },
                    onExecuteAsync: async (totpCode) => {
                      await apiClient.adminUpdateUser(selectedUser.id, { notes: noteInput }, totpCode);
                    },
                  });
                }}
              >
                保存备注并记录审计
              </Button>
            </div>
          </div>
        ) : null}
      </Drawer>

      <Dialog
        open={createOpen}
        onClose={() => {
          setCreateOpen(false);
        }}
        title="新建平台用户 / 管理员"
      >
        <div className="space-y-3 text-xs">
          <input
            type="email"
            value={newEmail}
            onChange={(e) => {
              setNewEmail(e.target.value);
            }}
            placeholder="邮箱地址（如 tester@alphalynx.ai）"
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          />
          <input
            type="password"
            value={newPass}
            onChange={(e) => {
              setNewPass(e.target.value);
            }}
            placeholder="登录密码（至少 6 位）"
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          />
          <input
            type="text"
            value={newName}
            onChange={(e) => {
              setNewName(e.target.value);
            }}
            placeholder="显示昵称（可选）"
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          />
          <div className="grid grid-cols-2 gap-2">
            <select
              value={newRole}
              onChange={(e) => {
                setNewRole(e.target.value as AdminUserItem["role"]);
              }}
              className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            >
              <option value="user">user (普通用户)</option>
              <option value="agent">agent (代理商)</option>
              <option value="support">support (客服)</option>
              <option value="operator">operator (运营)</option>
              <option value="super_admin">super_admin (超级管理员)</option>
            </select>
            <select
              value={newPlan}
              onChange={(e) => {
                setNewPlan(e.target.value as AdminUserItem["planTier"]);
              }}
              className="rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            >
              <option value="free">Free</option>
              <option value="pro">Pro</option>
              <option value="elite">Elite</option>
              <option value="team">Team</option>
            </select>
          </div>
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
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                if (!newEmail.trim() || newPass.length < 6) {
                  return;
                }
                executeAuditedAction({
                  action: "user.create",
                  target: newEmail.trim(),
                  before: {},
                  after: { email: newEmail.trim(), role: newRole, plan: newPlan },
                  onExecute: () => {
                    setCreateOpen(false);
                    setNewEmail("");
                    setNewPass("");
                    setNewName("");
                  },
                  onExecuteAsync: async (totpCode) => {
                    await apiClient.adminCreateUser(
                      {
                        email: newEmail.trim(),
                        password: newPass,
                        display_name: newName.trim(),
                        role_code: newRole,
                        plan_code: newPlan,
                      },
                      totpCode
                    );
                  },
                });
              }}
            >
              创建账号
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
