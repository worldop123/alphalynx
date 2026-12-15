"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  Skeleton,
  asStr,
  useLynxToast,
} from "@alphalynx/ui";
import { Database, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { MESSAGES } from "../../../i18n/messages";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

function fmtMetric(v: unknown, decimals = 2, fallback = "--"): string {
  if (v === null || v === undefined || v === "") return fallback;
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(decimals) : fallback;
}

export default function DataHubOverviewPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const locale = useAppStore((s) => s.locale);
  const { toast } = useLynxToast();
  const msg = MESSAGES[locale];

  const [loading, setLoading] = useState(true);
  const [indices, setIndices] = useState<Record<string, unknown>[]>([]);
  const [macroImpacts, setMacroImpacts] = useState<Record<string, unknown>[]>([]);
  const [blackSwans, setBlackSwans] = useState<Record<string, unknown>[]>([]);
  const [lineage, setLineage] = useState<Record<string, unknown>[]>([]);
  const [newsFeed, setNewsFeed] = useState<Record<string, unknown> | null>(null);

  const loadDataHub = useCallback(async () => {
    setLoading(true);
    try {
      const [idxRes, macroRes, bsRes, linRes, newsRes] = await Promise.all([
        apiClient.getDatahubIndices(12),
        apiClient.getDatahubMacroImpacts(),
        apiClient.getDatahubBlackSwans(),
        apiClient.getDatahubLineage(),
        apiClient.getDatahubNews(20).catch(() => null),
      ]);
      setIndices(Array.isArray(idxRes.data) ? idxRes.data : []);
      setMacroImpacts(Array.isArray(macroRes.data) ? macroRes.data : []);
      setBlackSwans(Array.isArray(bsRes.data) ? bsRes.data : []);
      setLineage(Array.isArray(linRes.data) ? linRes.data : []);
      if (newsRes && newsRes.data) {
        setNewsFeed(newsRes.data);
      }
    } catch (err) {
      toast({
        variant: "error",
        title: "加载 DataHub 2.0 失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setLoading(false);
    }
  }, [apiClient, toast]);

  useEffect(() => {
    void loadDataHub();
  }, [loadDataHub]);

  const latestIdx = indices[0] ?? {};

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold tracking-tight">{msg.dataHubTitle}</h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            整合无幸存者偏差（含已下架/改名）历史样本、合成全景因子、宏观事件振幅统计与 5 大黑天鹅冷启动数据包。
          </p>
        </div>
        <Button size="sm" variant="outline" disabled={loading} onClick={() => void loadDataHub()}>
          <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新数据仓
        </Button>
      </div>

      {loading ? (
        <Skeleton className="h-36 w-full" />
      ) : (
        <div className="grid gap-3 sm:grid-cols-4">
          <Card>
            <CardHeader className="pb-1">
              <CardTitle className="text-xs text-[var(--lynx-text-muted)]">山寨季指数 (Altcoin Season)</CardTitle>
            </CardHeader>
            <CardContent className="lynx-mono-num text-2xl font-bold text-[#00E5FF]">
              {fmtMetric(latestIdx.altcoin_season_index, 1)}
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-1">
              <CardTitle className="text-xs text-[var(--lynx-text-muted)]">期权 25D Skew</CardTitle>
            </CardHeader>
            <CardContent className="lynx-mono-num text-2xl font-bold text-amber-300">
              {fmtMetric(latestIdx.option_skew_25d, 2)}
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-1">
              <CardTitle className="text-xs text-[var(--lynx-text-muted)]">波动率风险溢价 (VRP)</CardTitle>
            </CardHeader>
            <CardContent className="lynx-mono-num text-2xl font-bold text-[#16C784]">
              {fmtMetric(latestIdx.vrp_pct, 2)}%
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-1">
              <CardTitle className="text-xs text-[var(--lynx-text-muted)]">已跟踪下架/更名映射</CardTitle>
            </CardHeader>
            <CardContent className="lynx-mono-num text-2xl font-bold text-[#7C3AED]">
              {lineage.length}
            </CardContent>
          </Card>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Database className="h-4 w-4 text-[#00E5FF]" />
              无幸存者偏差币种谱系映射（含已下架 / 改名合约）
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            {lineage.length === 0 ? (
              <EmptyState title="暂无下架谱系记录" description="管理端导入冷启动数据包后展示全部币种历史沿革" />
            ) : (
              lineage.slice(0, 10).map((item, idx) => (
                <div
                  key={`${asStr(item.canonical_symbol)}-${String(idx)}`}
                  className="flex items-center justify-between rounded-lg border border-white/10 bg-black/25 px-3 py-2"
                >
                  <div>
                    <span className="font-bold">{asStr(item.raw_symbol)}</span>
                    <span className="mx-1.5 text-[var(--lynx-text-muted)]">→</span>
                    <span className="text-[#00E5FF]">{asStr(item.canonical_symbol)}</span>
                  </div>
                  <Badge variant={asStr(item.status) === "delisted" ? "loss" : "profit"}>
                    {asStr(item.status)}
                  </Badge>
                </div>
              ))
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-sm">历史宏观事件振幅与黑天鹅归档包</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            {macroImpacts.length === 0 && blackSwans.length === 0 ? (
              <EmptyState title="待接入宏观振幅统计" description="可通过后台管理面板一键初始化全套冷启动数据包" />
            ) : (
              <>
                {macroImpacts.slice(0, 5).map((m, idx) => (
                  <div
                    key={`${asStr(m.event_code)}-${String(idx)}`}
                    className="flex items-center justify-between rounded-lg border border-white/10 bg-black/25 px-3 py-2"
                  >
                    <span>
                      {asStr(m.event_code)} · {asStr(m.asset_symbol ?? m.asset)}
                    </span>
                    <span className="lynx-mono-num text-amber-300">
                      平均振幅 {fmtMetric(m.avg_abs_move_pct, 2)}%
                    </span>
                  </div>
                ))}
                {blackSwans.map((bs) => (
                  <div
                    key={asStr(bs.code)}
                    className="flex items-center justify-between rounded-lg border border-[#EA3943]/30 bg-[#EA3943]/5 px-3 py-2"
                  >
                    <span>{asStr(bs.title ?? bs.name_zh ?? bs.code)}</span>
                    <Badge variant="loss">{asStr(bs.severity, "EXTREME")}</Badge>
                  </div>
                ))}
              </>
            )}
          </CardContent>
        </Card>
      </div>

      {/* 全球加密 + 美股/宏观动荡去重实时新闻流（机器人 & AI 交易员直接消费） */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="text-sm">全球加密 / 美股 / 宏观动荡去重情报流（AI 与机器人实时联动）</CardTitle>
            <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">
              聚合 Finnhub、Alpha Vantage、Polygon、CoinDesk、Cointelegraph、MarketWatch 等，经 URL + 标题指纹 + Jaccard 语义去重后直接注入 AI 议会与机器人风控缩放。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant={Boolean(newsFeed?.halt_new_longs) ? "loss" : "profit"}>
              动荡等级: {asStr(newsFeed?.turbulence_regime, "CALM")}
            </Badge>
            <Badge variant="cyan">
              建议仓位系数: {asStr(newsFeed?.recommended_risk_multiplier, "1.0")}x
            </Badge>
            <Badge variant="default">
              已去重: {asStr(newsFeed?.total_deduped, "0")} 条
            </Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-2 text-xs">
          {newsFeed?.ai_context_summary ? (
            <div className="rounded-lg border border-[#00E5FF]/25 bg-[#00E5FF]/5 px-3 py-2 text-[11px] text-[var(--lynx-text)]">
              AI / 机器人当前注入摘要：{asStr(newsFeed.ai_context_summary)}
            </div>
          ) : null}
          {Array.isArray(newsFeed?.items) && (newsFeed.items as Record<string, unknown>[]).length > 0 ? (
            <div className="grid gap-2 md:grid-cols-2">
              {(newsFeed.items as Record<string, unknown>[]).slice(0, 12).map((item, idx) => (
                <div
                  key={`${asStr(item.url_hash, String(idx))}-${String(idx)}`}
                  className="flex flex-col justify-between gap-1.5 rounded-lg border border-white/10 bg-black/25 p-3"
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-semibold leading-snug text-[var(--lynx-text)]">
                      {asStr(item.title)}
                    </span>
                    <Badge variant={Number(item.turbulence_weight ?? 0) >= 0.7 ? "loss" : "cyan"}>
                      {asStr(item.category, "macro")}
                    </Badge>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--lynx-text-muted)]">
                    <span>
                      来源: {asStr(item.source, "feed")} · 情绪 {asStr(item.sentiment_score, "0")}
                    </span>
                    {asStr(item.url) ? (
                      <a
                        href={asStr(item.url)}
                        target="_blank"
                        rel="noreferrer"
                        className="text-[#00E5FF] hover:underline"
                      >
                        原文链接 ↗
                      </a>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <EmptyState title="等待首次新闻聚合采集" description="后台雷达每轮自动抓取并去重全球加密/美股宏观新闻" />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
