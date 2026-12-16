"use client";

import { Badge, LiveBadge, Skeleton, type WsConnectionState } from "@alphalynx/ui";
import { ArrowUpRight, Lock, Radar } from "lucide-react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useEffect, useState, type ReactElement } from "react";
import { MARKETING_COPY } from "../../lib/marketing/content";
import { LynxRealtimeClient } from "../../lib/realtime/centrifugeClient";
import { resolveRuntimeApiOrigin, resolveRuntimeWsUrl } from "@alphalynx/sdk";
import { useAppStore } from "../../store/useAppStore";

const DynamicMarketTreemap = dynamic(
  async () => {
    const mod = await import("@alphalynx/ui");
    return mod.MarketTreemap;
  },
  {
    ssr: false,
    loading: () => <Skeleton className="h-[280px] w-full rounded-xl" />,
  }
);

interface PublicOpportunityRow {
  id: string;
  exchange: string;
  symbol: string;
  opportunity_type: string;
  score: number;
  change24hPct?: number;
  fundingRatePct?: number;
  ai_summary?: string | null;
}

/**
 * 2.1 实时雷达预览区块：
 * 首屏拉取公开 Free 级别（5 分钟延迟）快照并订阅 Centrifugo 公开 `radar:opportunities` 频道（零轮询），
 * 展示机会流与全市场热力图，点击引导注册解锁全量低延迟雷达。
 */
export function LiveRadarPreviewSection(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];

  const [rows, setRows] = useState<PublicOpportunityRow[]>([]);
  const [treemapItems, setTreemapItems] = useState<Array<{ symbol: string; volumeUsdt: number; changePct: number }>>(
    []
  );
  const [wsState, setWsState] = useState<WsConnectionState>("disconnected");
  const [latencyMs, setLatencyMs] = useState<number | null>(null);
  const [isLiveBacked, setIsLiveBacked] = useState(false);

  useEffect(() => {
    const baseUrl = resolveRuntimeApiOrigin();
    const wsUrl = resolveRuntimeWsUrl();
    const rt = new LynxRealtimeClient();
    const guard = { cancelled: false };

    const initStream = async (): Promise<void> => {
      try {
        const res = await fetch(`${baseUrl}/api/v1/realtime/public-radar-preview`, {
          cache: "no-store",
        });
        if (!res.ok || guard.cancelled) {
          return;
        }
        const json = (await res.json()) as {
          data?: {
            channel?: string;
            connection_token?: string;
            subscription_token?: string;
            treemap_nodes?: Array<{ symbol?: string; volumeUsdt?: number; changePct?: number }>;
            opportunities?: Array<{
              id?: string;
              exchange?: string;
              symbol?: string;
              opportunity_type?: string;
              score?: string | number;
              change24hPct?: number;
              volumeUsdt?: number;
              ai_summary?: string | null;
            }>;
          };
        };
        const payload = json.data;
        if (!payload) {
          return;
        }
        if (Array.isArray(payload.treemap_nodes) && payload.treemap_nodes.length > 0) {
          setIsLiveBacked(true);
          setTreemapItems(
            payload.treemap_nodes.map((n) => ({
              symbol: n.symbol ?? "",
              volumeUsdt: n.volumeUsdt ?? 0,
              changePct: n.changePct ?? 0,
            }))
          );
        }
        if (Array.isArray(payload.opportunities) && payload.opportunities.length > 0) {
          setIsLiveBacked(true);
          setRows(
            payload.opportunities.slice(0, 10).map((item, idx) => ({
              id: item.id ?? `live-${String(idx)}`,
              exchange: item.exchange ?? "okx",
              symbol: item.symbol ?? "BTC/USDT:USDT",
              opportunity_type: item.opportunity_type ?? "trend_breakout",
              score: Number(item.score ?? 75),
              ...(typeof item.change24hPct === "number" ? { change24hPct: item.change24hPct } : {}),
              ai_summary: item.ai_summary ?? "【公开 Free 延迟频道】实时推送结构化机会",
            }))
          );
        }

        if (wsUrl && payload.connection_token && payload.subscription_token && payload.channel) {
          const channel = payload.channel;
          rt.connect({
            wsUrl,
            connectionToken: payload.connection_token,
            channels: [channel],
            subscriptionTokens: { [channel]: payload.subscription_token },
            onStateChange: (nextState) => {
              if (!guard.cancelled) {
                setWsState(nextState);
              }
            },
            onMessage: (env, lat) => {
              if (guard.cancelled) {
                return;
              }
              setLatencyMs(lat);
              setIsLiveBacked(true);
              const incoming = env.payload.opportunities as
                | Array<Record<string, unknown>>
                | undefined;
              if (Array.isArray(incoming) && incoming.length > 0) {
                setRows(
                  incoming.slice(0, 10).map((o, idx) => ({
                    id: typeof o.id === "string" ? o.id : `ws-${String(idx)}`,
                    exchange: typeof o.exchange === "string" ? o.exchange : "okx",
                    symbol: typeof o.symbol === "string" ? o.symbol : "BTC/USDT",
                    opportunity_type:
                      typeof o.opportunity_type === "string"
                        ? o.opportunity_type
                        : "trend_breakout",
                    score: typeof o.score === "number" || typeof o.score === "string" ? Number(o.score) : 80,
                    ai_summary: typeof o.ai_summary === "string" ? o.ai_summary : null,
                  }))
                );
              }
            },
            onSeqGap: () => {
              // 公开预览在 seq 断档时保持当前快照稳定展示
            },
          });
        }
      } catch {
        // 离线预览模式或后端尚未启动时自动保留延迟演示快照
      }
    };

    void initStream();

    return () => {
      guard.cancelled = true;
      rt.disconnect();
    };
  }, []);

const OPP_LABEL_MAP: Record<string, string> = {
  trend_breakout: "趋势突破",
  range_grid: "区间网格",
  funding_arb: "费率套利",
  oversold_bounce: "超跌反弹",
  new_listing: "新币上线",
  momentum_surge: "放量启动",
};

  return (
    <section id="radar" className="mx-auto max-w-7xl overflow-hidden px-4 py-14 sm:px-6 lg:px-8">
      <div className="mb-6 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <div className="mb-2 inline-flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[#00E5FF]">
            <Radar className="h-4 w-4" />
            <span>Free Tier Public Stream · 5m Delay</span>
          </div>
          <h2 className="text-2xl font-bold tracking-tight sm:text-3xl">{copy.radarSectionTitle}</h2>
          <p className="mt-1.5 text-sm text-[var(--lynx-text-muted)]">{copy.radarSectionSub}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <LiveBadge state={wsState} latencyMs={latencyMs} />
          <Badge variant="warning">
            {isLiveBacked ? "公开雷达频道（5 分钟延迟）" : "演示延迟快照（5 分钟延迟）"}
          </Badge>
        </div>
      </div>

      <div className="grid gap-5 lg:grid-cols-12">
        {/* 实时机会流列表 */}
        <div className="lynx-glass min-w-0 rounded-2xl p-4 sm:p-5 lg:col-span-7">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">实时候选机会流（前 10 预览）</h3>
            <Link
              href="/register"
              className="inline-flex items-center gap-1 text-xs font-semibold text-[#00E5FF] hover:underline"
            >
              <Lock className="h-3 w-3 shrink-0" />
              <span>{copy.radarUnlockCta}</span>
            </Link>
          </div>

          <div className="space-y-2.5">
            {rows.length === 0 ? (
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/40 p-6 text-center text-xs text-[var(--lynx-text-muted)]">
                正在同步公开实时雷达机会流...
              </div>
            ) : (
              rows.map((item) => (
                <Link
                  key={item.id}
                  href="/register"
                  className="group flex flex-col justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3 transition-colors hover:border-[#00E5FF]/50 sm:flex-row sm:items-center"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="lynx-mono-num text-sm font-bold text-[var(--lynx-text)]">
                        {item.symbol}
                      </span>
                      <Badge variant="cyan">{item.exchange.toUpperCase()}</Badge>
                      <Badge variant="purple">
                        {OPP_LABEL_MAP[item.opportunity_type] ?? item.opportunity_type}
                      </Badge>
                    </div>
                    <p className="mt-1 truncate text-xs text-[var(--lynx-text-muted)]">
                      {item.ai_summary ?? "点击注册解锁完整 DeepSeek 策略解读与一键回测"}
                    </p>
                  </div>

                  <div className="flex shrink-0 items-center gap-3">
                    <div className="text-right">
                      <div className="text-[10px] text-[var(--lynx-text-muted)]">雷达评分</div>
                      <div className="lynx-mono-num text-base font-bold text-[#00E5FF]">
                        {item.score.toFixed(1)}
                      </div>
                    </div>
                    <ArrowUpRight className="h-4 w-4 text-[var(--lynx-text-muted)] transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-[#00E5FF]" />
                  </div>
                </Link>
              ))
            )}
          </div>
        </div>

        {/* 全市场涨跌热力图 */}
        <div className="lynx-glass flex min-w-0 flex-col justify-between rounded-2xl p-4 sm:p-5 lg:col-span-5">
          <div>
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold">全市场成交与涨跌热力图</h3>
              <Badge variant="default">
                {isLiveBacked ? "实时延迟流同步" : "多交易所聚合"}
              </Badge>
            </div>
            {treemapItems.length > 0 ? (
              <DynamicMarketTreemap items={treemapItems} height={280} />
            ) : (
              <div className="flex h-[280px] items-center justify-center rounded-xl border border-[var(--lynx-glass-border)] text-xs text-[var(--lynx-text-muted)]">
                正在加载多交易所实时行情热力图...
              </div>
            )}
          </div>

          <div className="mt-4 rounded-xl border border-[#00E5FF]/30 bg-[#00E5FF]/10 p-3.5">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="text-xs font-bold text-[#00E5FF]">解锁 Pro / Elite 实时全量雷达</div>
                <div className="mt-0.5 text-[11px] text-[var(--lynx-text-muted)]">
                  零延迟 L2 订单簿深扫 + 自定义筛选器 + 动态币池自动轮动
                </div>
              </div>
              <Link
                href="/register"
                className="shrink-0 rounded-lg bg-[#00E5FF] px-3 py-1.5 text-xs font-bold text-[#0A0B0F]"
              >
                免费注册
              </Link>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
