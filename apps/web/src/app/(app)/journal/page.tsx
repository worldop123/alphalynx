"use client";

import { resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, asStr, errMsg, useLynxToast } from "@alphalynx/ui";
import { BookOpen, Download } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function TradeJournalAndReportsPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [symbolFilter, setSymbolFilter] = useState("");
  const [notes, setNotes] = useState("顺势突破确认后进场，严格执行 2% 止损。");
  const [tags, setTags] = useState("trend,breakout");
  const [entries, setEntries] = useState([
    {
      id: "j-1",
      symbol: "BTC/USDT:USDT",
      exchange: "okx",
      strategy: "trend_following",
      notes: "突破回踩完美买点，未追高",
      tags: ["trend", "discipline"],
      time: "2026-12-13 18:20 UTC",
    },
  ]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void apiClient
      .listJournalEntries()
      .then((res) => {
        if (res.data.length > 0) {
          setEntries(
            res.data.map((j) => ({
              id: asStr(j.id),
              symbol: asStr(j.symbol, "BTC/USDT:USDT"),
              exchange: asStr(j.exchange, "okx"),
              strategy: asStr(j.strategy_code, "manual"),
              notes: asStr(j.notes),
              tags: Array.isArray(j.tags) ? j.tags.map((t) => asStr(t)) : [],
              time: asStr(j.created_at),
            }))
          );
        }
      })
      .catch(() => undefined);
  }, [accessToken, apiClient]);

  const triggerDownload = (fmt: "csv" | "xlsx") => {
    const apiBase = resolveRuntimeApiOrigin();
    if (!accessToken) {
      toast({ title: `已生成 ${fmt.toUpperCase()} 报税对账报表模板`, variant: "info" });
      return;
    }
    void fetch(`${apiBase}/api/v1/reports/export?format=${fmt}`, {
      headers: { Authorization: `Bearer ${accessToken}` },
    })
      .then(async (resp) => {
        if (!resp.ok) {
          throw new Error(`HTTP ${String(resp.status)}`);
        }
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `alphalynx_report.${fmt}`;
        link.click();
        URL.revokeObjectURL(url);
      })
      .catch((err: unknown) => {
        toast({
          title: "导出报表失败",
          description: errMsg(err, "请重试"),
          variant: "error",
        });
      });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-bold text-slate-100">
            <BookOpen className="h-5 w-5 text-[#00E5FF]" /> 交易日记与报税对账导出
          </h1>
          <p className="text-xs text-slate-400">
            支持为每笔成交添加备注、标签与截图，并按 CSV / Excel (.xlsx) 导出成交、资金费、手续费与盈亏汇总。
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              triggerDownload("csv");
            }}
          >
            <Download className="mr-1 h-3.5 w-3.5" /> 导出 CSV
          </Button>
          <Button
            size="sm"
            variant="primary"
            onClick={() => {
              triggerDownload("xlsx");
            }}
          >
            <Download className="mr-1 h-3.5 w-3.5" /> 导出 Excel (.xlsx)
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-5">
          <CardHeader>
            <CardTitle className="text-sm">记录成交日记</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="text-slate-400">标签 (逗号分隔)</span>
              <input
                value={tags}
                onChange={(e) => {
                  setTags(e.target.value);
                }}
                className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-slate-400">复盘笔记</span>
              <textarea
                rows={3}
                value={notes}
                onChange={(e) => {
                  setNotes(e.target.value);
                }}
                className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
              />
            </label>
            <Button
              variant="primary"
              className="w-full"
              onClick={() => {
                const tagList = tags.split(",").map((x) => x.trim()).filter(Boolean);
                const targetSym = symbolFilter || "BTC/USDT:USDT";
                if (accessToken) {
                  void apiClient
                    .createJournalEntry({
                      symbol: targetSym,
                      exchange: "okx",
                      notes,
                      tags: tagList,
                    })
                    .then((res) => {
                      setEntries((prev) => [
                        {
                          id: asStr(res.data.id, `j-${String(Date.now())}`),
                          symbol: targetSym,
                          exchange: "okx",
                          strategy: "trend_following",
                          notes,
                          tags: tagList,
                          time: "刚刚",
                        },
                        ...prev,
                      ]);
                      toast({ title: "交易日记已持久化保存", variant: "success" });
                    })
                    .catch((err: unknown) => {
                      toast({
                        title: "保存日记失败",
                        description: errMsg(err, "请重试"),
                        variant: "error",
                      });
                    });
                } else {
                  setEntries((prev) => [
                    {
                      id: `j-${String(Date.now())}`,
                      symbol: targetSym,
                      exchange: "okx",
                      strategy: "trend_following",
                      notes,
                      tags: tagList,
                      time: "刚刚",
                    },
                    ...prev,
                  ]);
                  toast({ title: "交易日记已保存", variant: "success" });
                }
              }}
            >
              保存日记条目
            </Button>
          </CardContent>
        </Card>

        <Card className="lg:col-span-7">
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="text-sm">历史交易日记</CardTitle>
            <input
              placeholder="按交易对筛选..."
              value={symbolFilter}
              onChange={(e) => {
                setSymbolFilter(e.target.value);
              }}
              className="rounded-lg border border-white/10 bg-[#0A0B0F] px-2.5 py-1 text-xs"
            />
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            {entries
              .filter((e) => !symbolFilter || e.symbol.toLowerCase().includes(symbolFilter.toLowerCase()))
              .map((item) => (
                <div key={item.id} className="space-y-1 rounded-lg border border-white/10 p-3">
                  <div className="flex items-center justify-between font-mono">
                    <span className="font-semibold text-slate-100">
                      {item.symbol} · {item.exchange}
                    </span>
                    <span className="text-slate-500">{item.time}</span>
                  </div>
                  <p className="text-slate-300">{item.notes}</p>
                  <div className="flex gap-1.5">
                    {item.tags.map((t) => (
                      <Badge key={t} variant="default">
                        #{t}
                      </Badge>
                    ))}
                  </div>
                </div>
              ))}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
