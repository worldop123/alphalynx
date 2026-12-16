"use client";

import { Badge, Button, EmptyState, asStr, errMsg, useLynxToast } from "@alphalynx/ui";
import { Bell, CheckCheck, MoonStar } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import type { SAMPLE_NOTIFICATIONS } from "../../../lib/console/data";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

/**
 * 11. 通知中心页面（支持智能汇总降噪与夜间免打扰时段）。
 */
export default function NotificationsPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const markAllReadStore = useAppStore((s) => s.markAllNotificationsRead);
  const [items, setItems] = useState<typeof SAMPLE_NOTIFICATIONS>([]);
  const [filter, setFilter] = useState<"all" | "risk" | "radar" | "order" | "system">("all");
  const [dndEnabled, setDndEnabled] = useState(true);
  const [dndStart, setDndStart] = useState("23:00");
  const [dndEnd, setDndEnd] = useState("08:00");
  const [savingDnd, setSavingDnd] = useState(false);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([apiClient.listNotifications(), apiClient.getQuietHours()]).then(
      ([nRes, dndRes]) => {
        if (nRes.status === "fulfilled" && Array.isArray(nRes.value.data) && nRes.value.data.length > 0) {
          setItems(
            nRes.value.data.map((n, idx) => {
              const cat = asStr(n.event_type ?? n.category, "system");
              const safeCat =
                cat === "risk" || cat === "radar" || cat === "order" || cat === "system"
                  ? cat
                  : "system";
              return {
                id: asStr(n.id, `n-${String(idx)}`),
                category: safeCat,
                title: asStr(n.title),
                body: asStr(n.body ?? n.message),
                time: asStr(n.created_at),
                read: Boolean(n.is_read ?? false),
              };
            })
          );
        }
        if (dndRes.status === "fulfilled") {
          setDndEnabled(dndRes.value.data.quiet_hours_enabled);
          setDndStart(asStr(dndRes.value.data.quiet_hours_start, "23:00"));
          setDndEnd(asStr(dndRes.value.data.quiet_hours_end, "08:00"));
        }
      }
    );
  }, [accessToken, apiClient]);

  const handleSaveDnd = async (): Promise<void> => {
    if (!accessToken) {
      toast({ title: "免打扰时段已预览更新（登录后同步云端）", variant: "info" });
      return;
    }
    setSavingDnd(true);
    try {
      await apiClient.updateQuietHours({
        quiet_hours_enabled: dndEnabled,
        quiet_hours_start: dndStart,
        quiet_hours_end: dndEnd,
        quiet_hours_tz: "Asia/Shanghai",
      });
      toast({
        title: dndEnabled ? `已开启夜间免打扰（${dndStart} – ${dndEnd}）` : "已关闭夜间免打扰",
        description: "免打扰期间普通成交与雷达推送静音，仅强平预警与日亏熔断秒级触达",
        variant: "success",
      });
    } catch (err) {
      toast({ title: "保存免打扰设置失败", description: errMsg(err, "请重试"), variant: "error" });
    } finally {
      setSavingDnd(false);
    }
  };

  const visible = items.filter((n) => filter === "all" || n.category === filter);

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Bell className="h-6 w-6 text-[#00E5FF]" />
            <span>通知中心</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            风控拦截事件、雷达条件树命中、委托成交通知与系统复盘报告
          </p>
        </div>

        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            if (accessToken) {
              void apiClient.markAllNotificationsRead().catch(() => undefined);
            }
            setItems((prev) => prev.map((i) => ({ ...i, read: true })));
            markAllReadStore();
          }}
        >
          <CheckCheck className="h-3.5 w-3.5" />
          <span>全部标记已读</span>
        </Button>
      </div>

      {/* 夜间免打扰与降噪汇总开关 */}
      <div className="lynx-glass flex flex-wrap items-center justify-between gap-3 rounded-2xl p-4 text-xs">
        <div className="flex items-start gap-2.5">
          <MoonStar className="mt-0.5 h-4 w-4 shrink-0 text-[#00E5FF]" />
          <div>
            <div className="font-bold text-[var(--lynx-text)]">
              防信息轰炸：夜间免打扰与智能成交汇总
            </div>
            <p className="mt-0.5 text-[11px] text-[var(--lynx-text-muted)]">
              开启后，此时段内屏蔽普通雷达与小额成交推送，但止损触发、爆仓预警与风控熔断仍强制秒级通知
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              checked={dndEnabled}
              onChange={(e) => {
                setDndEnabled(e.target.checked);
              }}
              className="accent-[#00E5FF]"
            />
            <span>启用免打扰</span>
          </label>
          <input
            type="time"
            value={dndStart}
            disabled={!dndEnabled}
            onChange={(e) => {
              setDndStart(e.target.value);
            }}
            className="min-h-[36px] rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
          />
          <span>—</span>
          <input
            type="time"
            value={dndEnd}
            disabled={!dndEnabled}
            onChange={(e) => {
              setDndEnd(e.target.value);
            }}
            className="min-h-[36px] rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-[var(--lynx-text)]"
          />
          <Button
            variant="primary"
            size="sm"
            loading={savingDnd}
            onClick={() => {
              void handleSaveDnd();
            }}
          >
            保存降噪规则
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        {[
          { id: "all", label: "全部" },
          { id: "risk", label: "风控告警" },
          { id: "radar", label: "雷达命中" },
          { id: "order", label: "交易同步" },
          { id: "system", label: "系统报告" },
        ].map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => {
              setFilter(tab.id as typeof filter);
            }}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
              filter === tab.id
                ? "bg-[#00E5FF] font-bold text-[#0A0B0F]"
                : "lynx-glass text-[var(--lynx-text-muted)]"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {visible.length === 0 ? (
        <EmptyState title="当前分类暂无通知" />
      ) : (
        <div className="space-y-3">
          {visible.map((n) => (
            <div
              key={n.id}
              className={`lynx-glass rounded-2xl p-4 text-xs ${
                !n.read ? "border-[#00E5FF]/50" : "opacity-80"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Badge
                    variant={
                      n.category === "risk"
                        ? "warning"
                        : n.category === "radar"
                          ? "cyan"
                          : "profit"
                    }
                  >
                    {n.category}
                  </Badge>
                  <span className="font-bold">{n.title}</span>
                  {!n.read ? <span className="h-2 w-2 rounded-full bg-[#00E5FF]" /> : null}
                </div>
                <span className="text-[11px] text-[var(--lynx-text-muted)]">{n.time}</span>
              </div>
              <p className="mt-2 leading-relaxed text-slate-300">{n.body}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
