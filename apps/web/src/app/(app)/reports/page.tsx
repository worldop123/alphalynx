"use client";

import { Badge, EmptyState, PnLText, asNum, asStr } from "@alphalynx/ui";
import { FileBarChart } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import type { SAMPLE_REVIEWS } from "../../../lib/console/data";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

/**
 * 10. AI 每日 / 每周复盘报告页面。
 */
export default function AiReportsPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [reviews, setReviews] = useState<typeof SAMPLE_REVIEWS>([]);
  const [selectedId, setSelectedId] = useState("");

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void apiClient
      .listBriefings()
      .then((res) => {
        if (res.data.length > 0) {
          const mapped = res.data.map((b, idx) => ({
            id: asStr(b.id, `brief-${String(idx)}`),
            period: asStr(b.period, "daily") === "weekly" ? "weekly" : "daily",
            date: asStr(b.created_at),
            title: asStr(b.title, "AI 复盘早报/晚报"),
            botName: asStr(b.scope, "全账户"),
            netPnlUsdt: asNum(b.net_pnl_usdt, 0),
            winRatePct: asNum(b.win_rate_pct, 0),
            summary: asStr(b.summary ?? b.content),
            suggestions: Array.isArray(b.suggestions) ? b.suggestions.map((s) => asStr(s)) : ["保持当前风控纪律"],
          })) as typeof SAMPLE_REVIEWS;
          setReviews(mapped);
          setSelectedId(mapped[0]?.id ?? "");
        }
      })
      .catch(() => undefined);
  }, [accessToken, apiClient]);

  const active = reviews.find((r) => r.id === selectedId) ?? reviews[0];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <FileBarChart className="h-6 w-6 text-[#00E5FF]" />
          <span>AI 复盘报告中心（每日 / 每周）</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          由 DeepSeek 复盘官自动归因盈亏、风控拦截率与参数调优建议
        </p>
      </div>

      <div className="grid gap-5 lg:grid-cols-12">
        {reviews.length === 0 ? (
          <div className="lg:col-span-12">
            <EmptyState
              title="暂无 AI 复盘报告记录"
              description="当账户或机器人产生真实成交并触发每日/每周复盘任务后，这里将展示完整 AI 盈亏归因与调参建议。"
            />
          </div>
        ) : (
          <>
            <div className="space-y-3 lg:col-span-5">
          {reviews.map((rep) => (
            <button
              key={rep.id}
              type="button"
              onClick={() => {
                setSelectedId(rep.id);
              }}
              className={`lynx-glass block w-full rounded-2xl p-4 text-left transition-colors ${
                active?.id === rep.id ? "border-[#00E5FF]" : ""
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <Badge variant={rep.period === "daily" ? "cyan" : "purple"}>
                  {rep.period === "daily" ? "每日复盘" : "每周复盘"}
                </Badge>
                <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                  {rep.date}
                </span>
              </div>
              <h2 className="mt-2 text-sm font-bold">{rep.title}</h2>
              <div className="mt-2 flex items-center justify-between text-xs">
                <span className="text-[var(--lynx-text-muted)]">{rep.botName}</span>
                <PnLText value={rep.netPnlUsdt} suffix="USDT" />
              </div>
            </button>
          ))}
        </div>

        <div className="lynx-glass rounded-2xl p-6 lg:col-span-7">
          {active ? (
            <div className="space-y-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--lynx-glass-border)] pb-4">
                <div>
                  <h2 className="text-lg font-bold">{active.title}</h2>
                  <p className="mt-1 text-[var(--lynx-text-muted)]">
                    统计周期：{active.date} · 标的机器人：{active.botName}
                  </p>
                </div>
                <div className="text-right">
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">周期净盈亏</div>
                  <div className="text-lg font-bold">
                    <PnLText value={active.netPnlUsdt} suffix="USDT" />
                  </div>
                </div>
              </div>

              <div>
                <h3 className="mb-1.5 font-bold text-[#00E5FF]">核心复盘结论</h3>
                <p className="leading-relaxed text-slate-300">{active.summary}</p>
              </div>

              <div>
                <h3 className="mb-2 font-bold text-[#16C784]">参数调优建议（需用户确认或 AI 托管下自动生效）</h3>
                <ul className="space-y-2">
                  {active.suggestions.map((sug) => (
                    <li
                      key={sug}
                      className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3 text-slate-300"
                    >
                      • {sug}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          ) : null}
        </div>
          </>
        )}
      </div>
    </div>
  );
}
