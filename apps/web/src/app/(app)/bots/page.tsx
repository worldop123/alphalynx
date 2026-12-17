"use client";

import {
  Badge,
  Button,
  ConfirmDangerDialog,
  EmptyState,
  FlashCell,
  PnLText,
  SimulationBadge,
  Skeleton,
  asNum,
  asStr,
  errMsg,
  useLynxToast,
} from "@alphalynx/ui";
import {
  Bot,
  CheckSquare,
  Copy,
  LayoutGrid,
  List,
  Pause,
  Pin,
  Play,
  PlusCircle,
  Rocket,
  Sparkles,
  Square,
  Tag,
  Wrench,
  Zap,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import { useConsoleChannel, useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import {
  mergeUserStreamEvent,
  type UserStreamSnapshot,
} from "../../../lib/realtime/userStreamMerge";
import { useAppStore } from "../../../store/useAppStore";

type BotStatusType = "running" | "paused" | "stopped";

interface BotItem {
  id: string;
  name: string;
  exchange: string;
  env: "shadow" | "demo" | "live";
  marketType: "spot" | "perp" | "options";
  symbol: string;
  strategyCode: string;
  mode: string;
  status: BotStatusType;
  allocatedUsdt: number;
  realizedUsdt: number;
  unrealizedUsdt: number;
  feesUsdt: number;
  fundingUsdt: number;
  pnlUsdt: number;
  roiPct: number;
  runtimeHours: number;
  isPinned: boolean;
  tags: string[];
  sourceBotId: string | null;
  sparkline: number[];
}

const MODE_LABELS: Record<string, string> = {
  conservative: "保守护航",
  steady: "稳健优选",
  balanced: "攻守均衡",
  aggressive: "进取加速",
  extreme: "激进冲浪",
  ai_managed: "AI 全托管",
  custom: "自定义",
};

const STATUS_LABELS: Record<BotStatusType, string> = {
  running: "运行中",
  paused: "已暂停",
  stopped: "已停止",
};

function MiniSparkline({ values }: { values: number[] }): ReactElement {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = Math.max(1e-6, max - min);
  const pts = values
    .map((v, idx) => {
      const x = (idx / Math.max(1, values.length - 1)) * 100;
      const y = 28 - ((v - min) / span) * 24;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const isUp = (values[values.length - 1] ?? 0) >= (values[0] ?? 0);
  return (
    <svg viewBox="0 0 100 32" className="h-8 w-24 overflow-visible">
      <polyline
        fill="none"
        stroke={isUp ? "var(--lynx-up)" : "var(--lynx-down)"}
        strokeWidth="2"
        points={pts}
      />
    </svg>
  );
}

/**
 * 5. 我的机器人列表页：真实数据驱动 + 10,000 模拟 U 一键试跑空状态 + 移动端卡片自适应。
 */
export default function BotsListPage(): ReactElement {
  const router = useRouter();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const userId = useAppStore((s) => s.userId);
  const accessToken = useAppStore((s) => s.accessToken);
  const setPageContext = useAppStore((s) => s.setPageContext);

  const [view, setView] = useState<"cards" | "table">("cards");
  const [bots, setBots] = useState<BotItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [startingDemo, setStartingDemo] = useState(false);
  const [stopTarget, setStopTarget] = useState<BotItem | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [activeTagFilter, setActiveTagFilter] = useState<string>("all");
  const [activeEnvFilter, setActiveEnvFilter] = useState<"all" | "demo" | "live" | "shadow">("all");
  const [batchCloseOpen, setBatchCloseOpen] = useState(false);
  const [batchModeValue, setBatchModeValue] = useState<string>("steady");
  const [batchLoading, setBatchLoading] = useState(false);

  const firstBotId = bots[0]?.id;
  const botStream = useConsoleChannel(firstBotId ? `bot:${firstBotId}` : null);
  const userStream = useConsoleChannel<UserStreamSnapshot>(
    accessToken && userId && userId !== "demo-user-001" ? `user:${userId}` : null,
    { mergeFn: mergeUserStreamEvent }
  );
  const quotesStream = useConsoleChannel<{
    quotes?: Array<{ base?: string; symbol?: string; price?: number }>;
  }>("public:market.quotes");

  useEffect(() => {
    const raw = botStream.data;
    if (!raw) return;
    const payload = (raw.payload && typeof raw.payload === "object"
      ? raw.payload
      : raw) as Record<string, unknown>;
    const bid = asStr(payload.bot_id ?? raw.bot_id, "");
    const nextEq = Number(payload.equity_usdt ?? 0);
    const nextUpnl = Number(payload.unrealized_pnl_usdt ?? 0);
    if (!bid || !(nextEq > 0)) return;
    setBots((prev) =>
      prev.map((b) => {
        if (b.id !== bid) return b;
        const netPnl = nextEq - b.allocatedUsdt;
        return {
          ...b,
          unrealizedUsdt: nextUpnl,
          pnlUsdt: netPnl,
          roiPct: b.allocatedUsdt > 0 ? (netPnl / b.allocatedUsdt) * 100 : b.roiPct,
          sparkline: [...b.sparkline.slice(-11), nextEq],
        };
      })
    );
  }, [botStream.data]);

  useEffect(() => {
    const accs = userStream.data?.accounts;
    if (!Array.isArray(accs) || accs.length === 0) return;
    const posByBot = new Map<string, number>();
    for (const acc of accs) {
      for (const p of acc.positions ?? []) {
        const bid = asStr(p.bot_id, "");
        const upnl = Number(p.unrealized_pnl_usdt ?? p.gross_unrealized_pnl_usdt ?? 0);
        if (bid && Number.isFinite(upnl)) {
          posByBot.set(bid, (posByBot.get(bid) ?? 0) + upnl);
        }
      }
    }
    if (posByBot.size === 0) return;
    setBots((prev) =>
      prev.map((b) => {
        const upnl = posByBot.get(b.id);
        if (upnl === undefined) return b;
        const netPnl = b.realizedUsdt + upnl - b.feesUsdt - b.fundingUsdt;
        const eq = b.allocatedUsdt + netPnl;
        return {
          ...b,
          unrealizedUsdt: upnl,
          pnlUsdt: netPnl,
          roiPct: b.allocatedUsdt > 0 ? (netPnl / b.allocatedUsdt) * 100 : b.roiPct,
          sparkline: [...b.sparkline.slice(-11), eq],
        };
      })
    );
  }, [userStream.data, quotesStream.data]);

  useEffect(() => {
    setPageContext({ route: "/bots", title: "我的交易机器人" });
  }, [setPageContext]);

  useEffect(() => {
    if (!accessToken) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    void apiClient
      .listBots()
      .then((res) => {
        if (cancelled) {
          return;
        }
        setBots(
          res.data.map((b) => {
            const raw = b as unknown as Record<string, unknown>;
            const allocated = asNum(raw.allocated_equity_usdt, 500);
            const realized = asNum(raw.realized_pnl_usdt, 0);
            const unrealized = asNum(raw.unrealized_pnl_usdt, 0);
            const fees = Math.abs(asNum(raw.total_fees_usdt, 0));
            const funding = asNum(raw.total_funding_usdt, 0);
            const netPnl = realized + unrealized - fees - funding;
            const current = asNum(raw.current_equity_usdt, allocated + netPnl);
            const pnl = Number.isFinite(netPnl) ? netPnl : current - allocated;
            const roi = allocated > 0 ? (pnl / allocated) * 100 : asNum(raw.total_return_pct, 0);
            const mktRaw = asStr(raw.market_type, "linear_perp").toLowerCase();
            const marketType: "spot" | "perp" | "options" =
              mktRaw === "spot" ? "spot" : mktRaw.includes("option") ? "options" : "perp";
            const envRaw = asStr(raw.environment, "demo");
            const envNorm: "shadow" | "demo" | "live" =
              envRaw === "live" ? "live" : envRaw === "shadow" ? "shadow" : "demo";
            return {
              id: asStr(raw.id),
              name: asStr(raw.name, "量化机器人"),
              exchange: asStr(raw.exchange, "okx"),
              env: envNorm,
              marketType,
              symbol: asStr(raw.symbol, "BTC/USDT:USDT"),
              strategyCode: asStr(raw.strategy_code, "trend_following"),
              mode: asStr(raw.trading_mode, "steady"),
              status: asStr(raw.status, "paused") as BotStatusType,
              allocatedUsdt: allocated,
              realizedUsdt: realized,
              unrealizedUsdt: unrealized,
              feesUsdt: fees,
              fundingUsdt: funding,
              pnlUsdt: pnl,
              roiPct: roi,
              runtimeHours: 1,
              isPinned: Boolean(raw.is_pinned),
              tags: Array.isArray(raw.tags_json) ? raw.tags_json.map((t) => String(t)) : [],
              sourceBotId: raw.source_bot_id ? asStr(raw.source_bot_id) : null,
              sparkline: [allocated, (allocated + current) / 2, current],
            };
          })
        );
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          toast({
            title: "未能获取机器人列表",
            description: errMsg(err, "请检查网络连接或重新登录后重试"),
            variant: "error",
          });
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient, toast]);

  const setBotStatus = async (id: string, nextStatus: BotStatusType): Promise<void> => {
    if (accessToken) {
      try {
        if (nextStatus === "running") {
          await apiClient.startBot(id);
        } else if (nextStatus === "paused") {
          await apiClient.pauseBot(id);
        } else {
          await apiClient.stopBot(id);
        }
      } catch (err) {
        toast({
          title: "机器人控制未成功",
          description: errMsg(err, "请稍后重试"),
          variant: "error",
        });
        return;
      }
    }
    setBots((prev) => prev.map((b) => (b.id === id ? { ...b, status: nextStatus } : b)));
    toast({ title: `已切换状态为「${STATUS_LABELS[nextStatus]}」`, variant: "info" });
  };

  const allTags = useMemo(() => {
    const set = new Set<string>();
    bots.forEach((b) => {
      b.tags.forEach((t) => {
        set.add(t);
      });
    });
    return Array.from(set);
  }, [bots]);

  const sortedFilteredBots = useMemo(() => {
    const envFiltered =
      activeEnvFilter === "all"
        ? bots
        : bots.filter((b) =>
            activeEnvFilter === "demo"
              ? b.env === "demo"
              : activeEnvFilter === "live"
                ? b.env === "live"
                : b.env === "shadow"
          );
    const filtered =
      activeTagFilter === "all"
        ? envFiltered
        : envFiltered.filter((b) => b.tags.includes(activeTagFilter));
    return [...filtered].sort((a, b) => Number(b.isPinned) - Number(a.isPinned));
  }, [activeEnvFilter, activeTagFilter, bots]);

  const toggleSelectBot = (id: string): void => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handleTogglePin = async (bot: BotItem): Promise<void> => {
    const nextPinned = !bot.isPinned;
    if (accessToken) {
      try {
        await apiClient.updateBot(bot.id, { is_pinned: nextPinned });
      } catch (err) {
        toast({ title: "置顶设置失败", description: errMsg(err, "请重试"), variant: "error" });
        return;
      }
    }
    setBots((prev) => prev.map((b) => (b.id === bot.id ? { ...b, isPinned: nextPinned } : b)));
    toast({ title: nextPinned ? `已置顶 ${bot.name}` : `已取消置顶 ${bot.name}`, variant: "info" });
  };

  const handleAssignTag = async (bot: BotItem): Promise<void> => {
    const presetTag = bot.tags.includes("主力") ? "观察" : "主力";
    const nextTags = bot.tags.includes(presetTag) ? bot.tags : [...bot.tags.filter((t) => t !== "主力" && t !== "观察"), presetTag];
    if (accessToken) {
      try {
        await apiClient.updateBot(bot.id, { tags: nextTags });
      } catch (err) {
        toast({ title: "标签更新失败", description: errMsg(err, "请重试"), variant: "error" });
        return;
      }
    }
    setBots((prev) => prev.map((b) => (b.id === bot.id ? { ...b, tags: nextTags } : b)));
    toast({ title: `已标记分组「${presetTag}」`, variant: "success" });
  };

  const handleCloneBot = async (bot: BotItem): Promise<void> => {
    if (!accessToken) {
      router.push(`/bots/create?symbol=${encodeURIComponent(bot.symbol)}&strategy=${encodeURIComponent(bot.strategyCode)}&exchange=${encodeURIComponent(bot.exchange)}`);
      return;
    }
    try {
      const res = await apiClient.cloneBot(bot.id, { start_immediately: false });
      const newId = asStr(res.data.id);
      toast({
        title: `已复制配置「${bot.name}」`,
        description: "你可以改改币种或资金再启动",
        variant: "success",
      });
      if (newId) {
        router.push(`/bots/${newId}`);
      }
    } catch (err) {
      toast({ title: "复制配置失败", description: errMsg(err, "请重试"), variant: "error" });
    }
  };

  const handleAutoHeal = async (bot: BotItem): Promise<void> => {
    if (!accessToken) return;
    try {
      const res = await apiClient.autoHealBot(bot.id, "min_notional");
      const msg = asStr(res.data.human_message, "已按最优参数自愈并恢复运行");
      setBots((prev) => prev.map((b) => (b.id === bot.id ? { ...b, status: "running" } : b)));
      toast({ title: "自愈修复成功", description: msg, variant: "success" });
    } catch (err) {
      toast({ title: "一键自愈未成功", description: errMsg(err, "请进详情页检查参数"), variant: "error" });
    }
  };

  const runBatchAction = async (
    action: "start" | "pause" | "stop" | "emergency_close" | "set_mode",
    confirmed = false
  ): Promise<void> => {
    if (selectedIds.length === 0) return;
    setBatchLoading(true);
    try {
      if (accessToken) {
        await apiClient.batchManageBots({
          bot_ids: selectedIds,
          action,
          ...(action === "set_mode" ? { trading_mode: batchModeValue } : {}),
          confirmed,
        });
      }
      setBots((prev) =>
        prev.map((b) => {
          if (!selectedIds.includes(b.id)) return b;
          if (action === "start") return { ...b, status: "running" };
          if (action === "pause") return { ...b, status: "paused" };
          if (action === "stop" || action === "emergency_close") return { ...b, status: "stopped" };
          return { ...b, mode: batchModeValue };
        })
      );
      toast({
        title: `已批量处理 ${String(selectedIds.length)} 台机器人`,
        variant: "success",
      });
      setSelectedIds([]);
    } catch (err) {
      toast({ title: "批量操作失败", description: errMsg(err, "请重试"), variant: "error" });
    } finally {
      setBatchLoading(false);
    }
  };

  const handleQuickShadowDemo = async (): Promise<void> => {
    setStartingDemo(true);
    try {
      const res = await apiClient.quickShadowDemo({
        symbol: "BTC/USDT:USDT",
        allocated_equity_usdt: "500",
      });
      toast({
        title: "已启用内置 10,000 模拟 U 并运行",
        description: "正在进入实时详情与 K 线挂单看板",
        variant: "success",
      });
      router.push(`/bots/${res.data.id}`);
    } catch (err) {
      toast({
        title: "快速体验启动失败",
        description: errMsg(err, "请先登录后再试"),
        variant: "error",
      });
    } finally {
      setStartingDemo(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-bold tracking-tight sm:text-2xl">
            <Bot className="h-6 w-6 text-[#00E5FF]" />
            <span>我的交易机器人</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            支持 10,000 模拟 U 影子盘试跑、实时大白话运行诊断以及一键安全启停
          </p>
        </div>

        <div className="flex items-center gap-2">
          <div className="lynx-glass hidden rounded-lg p-0.5 md:inline-flex">
            <button
              type="button"
              aria-label="卡片视图"
              onClick={() => {
                setView("cards");
              }}
              className={`rounded-md p-1.5 ${view === "cards" ? "bg-[#00E5FF] text-[#0A0B0F]" : "text-[var(--lynx-text-muted)]"}`}
            >
              <LayoutGrid className="h-4 w-4" />
            </button>
            <button
              type="button"
              aria-label="表格视图"
              onClick={() => {
                setView("table");
              }}
              className={`rounded-md p-1.5 ${view === "table" ? "bg-[#00E5FF] text-[#0A0B0F]" : "text-[var(--lynx-text-muted)]"}`}
            >
              <List className="h-4 w-4" />
            </button>
          </div>
          <Link
            href="/bots/create"
            className="inline-flex min-h-[44px] items-center gap-1.5 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-xs font-bold text-[#0A0B0F]"
          >
            <PlusCircle className="h-4 w-4" />
            <span>3 步新建机器人</span>
          </Link>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <button
            type="button"
            onClick={() => {
              setActiveTagFilter("all");
              setActiveEnvFilter("all");
            }}
            className={`min-h-[34px] rounded-lg border px-3 transition ${
              activeTagFilter === "all" && activeEnvFilter === "all"
                ? "border-[#00E5FF] bg-[#00E5FF]/15 font-semibold text-[#00E5FF]"
                : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
            }`}
          >
            全部 ({bots.length})
          </button>
          <button
            type="button"
            onClick={() => {
              setActiveEnvFilter((prev) => (prev === "demo" ? "all" : "demo"));
            }}
            className={`min-h-[34px] rounded-lg border px-3 transition ${
              activeEnvFilter === "demo"
                ? "border-amber-400 bg-amber-400/15 font-semibold text-amber-300"
                : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
            }`}
          >
            官方模拟盘 ({bots.filter((b) => b.env === "demo").length})
          </button>
          {bots.some((b) => b.env === "live") ? (
            <button
              type="button"
              onClick={() => {
                setActiveEnvFilter((prev) => (prev === "live" ? "all" : "live"));
              }}
              className={`min-h-[34px] rounded-lg border px-3 transition ${
                activeEnvFilter === "live"
                  ? "border-[#16C784] bg-[#16C784]/15 font-semibold text-[#16C784]"
                  : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              }`}
            >
              实盘 ({bots.filter((b) => b.env === "live").length})
            </button>
          ) : null}
          {bots.some((b) => b.env === "shadow") ? (
            <button
              type="button"
              onClick={() => {
                setActiveEnvFilter((prev) => (prev === "shadow" ? "all" : "shadow"));
              }}
              className={`min-h-[34px] rounded-lg border px-3 transition ${
                activeEnvFilter === "shadow"
                  ? "border-purple-400 bg-purple-400/15 font-semibold text-purple-300"
                  : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              }`}
            >
              本地影子盘 ({bots.filter((b) => b.env === "shadow").length})
            </button>
          ) : null}
          {allTags.map((tag) => (
            <button
              key={tag}
              type="button"
              onClick={() => {
                setActiveTagFilter(tag);
              }}
              className={`min-h-[34px] rounded-lg border px-3 transition ${
                activeTagFilter === tag
                  ? "border-[#00E5FF] bg-[#00E5FF]/15 font-semibold text-[#00E5FF]"
                  : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              }`}
            >
              # {tag}
            </button>
          ))}
        </div>
        {bots.length > 0 ? (
          <button
            type="button"
            onClick={() => {
              if (selectedIds.length === sortedFilteredBots.length) {
                setSelectedIds([]);
              } else {
                setSelectedIds(sortedFilteredBots.map((b) => b.id));
              }
            }}
            className="inline-flex min-h-[34px] items-center gap-1.5 rounded-lg border border-[var(--lynx-glass-border)] px-3 text-xs text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
          >
            <CheckSquare className="h-3.5 w-3.5 text-[#00E5FF]" />
            <span>{selectedIds.length === sortedFilteredBots.length && sortedFilteredBots.length > 0 ? "取消全选" : "全选批量管理"}</span>
          </button>
        ) : null}
      </div>

      {/* 批量操作工具栏 */}
      {selectedIds.length > 0 ? (
        <div className="lynx-glass flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-[#00E5FF]/45 bg-[#00E5FF]/10 px-4 py-3 text-xs">
          <span className="font-bold text-[#00E5FF]">已选中 {selectedIds.length} 台机器人</span>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button size="sm" variant="profit" loading={batchLoading} onClick={() => { void runBatchAction("start"); }}>
              批量启动
            </Button>
            <Button size="sm" variant="outline" loading={batchLoading} onClick={() => { void runBatchAction("pause"); }}>
              批量暂停
            </Button>
            <Button size="sm" variant="outline" loading={batchLoading} onClick={() => { void runBatchAction("stop"); }}>
              批量停止
            </Button>
            <select
              value={batchModeValue}
              onChange={(e) => {
                setBatchModeValue(e.target.value);
              }}
              className="min-h-[34px] rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 text-xs text-[var(--lynx-text)]"
            >
              {Object.entries(MODE_LABELS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
            <Button size="sm" variant="outline" loading={batchLoading} onClick={() => { void runBatchAction("set_mode"); }}>
              统一切换档位
            </Button>
            <Button size="sm" variant="danger" loading={batchLoading} onClick={() => { setBatchCloseOpen(true); }}>
              批量全平
            </Button>
          </div>
        </div>
      ) : null}

      {loading ? (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 3 }).map((_, idx) => (
            <div key={idx} className="lynx-glass space-y-3 rounded-2xl p-5">
              <Skeleton className="h-5 w-40" />
              <Skeleton className="h-4 w-28" />
              <Skeleton className="h-10 w-full" />
            </div>
          ))}
        </div>
      ) : bots.length === 0 ? (
        <EmptyState
          title="你还没有运行中的机器人"
          description="就算还没有绑定交易所 API，也可以立刻用系统送的 10,000 模拟 U（影子盘）10 秒跑起第一台体验机器人！"
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Button
                variant="primary"
                size="md"
                loading={startingDemo}
                onClick={() => {
                  void handleQuickShadowDemo();
                }}
              >
                <Zap className="h-4 w-4" />
                用 10,000 模拟 U 一键试跑
              </Button>
              <Link
                href="/bots/create"
                className="inline-flex min-h-[44px] items-center gap-1.5 rounded-xl border border-[var(--lynx-glass-border)] px-4 py-2 text-xs font-medium text-[var(--lynx-text)] hover:border-[#00E5FF]"
              >
                <Sparkles className="h-3.5 w-3.5 text-[#00E5FF]" />
                打开 3 步自定义向导
              </Link>
            </div>
          }
        />
      ) : view === "cards" ? (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {sortedFilteredBots.map((bot) => {
            const rawLivePnl =
              bot.id === firstBotId && botStream.data?.equity_usdt
                ? Number(botStream.data.equity_usdt) - bot.allocatedUsdt
                : bot.pnlUsdt;
            const livePnl = Math.abs(rawLivePnl) < 0.005 ? 0 : rawLivePnl;
            const cleanRoiPct = Math.abs(bot.roiPct) < 0.005 ? 0 : bot.roiPct;
            const isSelected = selectedIds.includes(bot.id);
            return (
              <div
                key={bot.id}
                className={`lynx-glass flex flex-col justify-between rounded-2xl p-5 transition ${
                  isSelected ? "ring-2 ring-[#00E5FF]" : ""
                }`}
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-2">
                      <input
                        type="checkbox"
                        aria-label={`选择 ${bot.name}`}
                        checked={isSelected}
                        onChange={() => {
                          toggleSelectBot(bot.id);
                        }}
                        className="h-4 w-4 shrink-0 accent-[#00E5FF]"
                      />
                      <Link
                        href={`/bots/${bot.id}`}
                        className="truncate text-base font-bold text-[var(--lynx-text)] hover:text-[#00E5FF]"
                        title={bot.name}
                      >
                        {bot.name}
                      </Link>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        aria-label={`置顶 ${bot.name}`}
                        onClick={() => {
                          void handleTogglePin(bot);
                        }}
                        className={`rounded-lg p-1.5 transition ${
                          bot.isPinned ? "text-amber-400" : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                        }`}
                        title={bot.isPinned ? "取消置顶" : "置顶"}
                      >
                        <Pin className="h-3.5 w-3.5" />
                      </button>
                      <Badge
                        variant={
                          bot.status === "running"
                            ? "profit"
                            : bot.status === "paused"
                              ? "warning"
                              : "loss"
                        }
                      >
                        {STATUS_LABELS[bot.status]}
                      </Badge>
                    </div>
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px]">
                    <Badge variant="cyan">{bot.exchange.toUpperCase()}</Badge>
                    <Badge variant={bot.marketType === "spot" ? "default" : bot.marketType === "options" ? "purple" : "cyan"}>
                      {bot.marketType === "spot" ? "现货" : bot.marketType === "options" ? "期权" : "合约"}
                    </Badge>
                    <span className="lynx-mono-num text-[var(--lynx-text-muted)]">{bot.symbol}</span>
                    {bot.env !== "live" ? <SimulationBadge environment={bot.env} /> : null}
                    {bot.tags.map((t) => (
                      <Badge key={t} variant="purple">#{t}</Badge>
                    ))}
                    <button
                      type="button"
                      onClick={() => {
                        void handleAssignTag(bot);
                      }}
                      className="inline-flex items-center gap-0.5 rounded border border-dashed border-[var(--lynx-glass-border)] px-1.5 py-0.5 text-[10px] text-[var(--lynx-text-muted)] hover:border-[#00E5FF]"
                    >
                      <Tag className="h-2.5 w-2.5" /> 分组
                    </button>
                  </div>

                  <div className="mt-4 flex items-center justify-between">
                    <div>
                      <div className="text-[10px] text-[var(--lynx-text-muted)]">
                        投入 {bot.allocatedUsdt}U · 扣费后总净盈亏（已实现 {bot.realizedUsdt >= 0 ? "+" : ""}{bot.realizedUsdt.toFixed(2)} / 浮盈 {bot.unrealizedUsdt >= 0 ? "+" : ""}{bot.unrealizedUsdt.toFixed(2)}）
                      </div>
                      <FlashCell value={livePnl}>
                        <PnLText value={livePnl} suffix="U" />
                      </FlashCell>
                      <span className="ml-1.5 text-xs">
                        (<PnLText value={cleanRoiPct} suffix="%" />)
                      </span>
                    </div>
                    <MiniSparkline values={bot.sparkline} />
                  </div>
                </div>

                {/* 暂停态原地一键自愈提示 */}
                {bot.status === "paused" ? (
                  <div className="mt-3 flex items-center justify-between gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-2.5 py-2 text-[11px]">
                    <span className="text-amber-500">已暂停？尝试原地自愈最小额并恢复</span>
                    <button
                      type="button"
                      onClick={() => {
                        void handleAutoHeal(bot);
                      }}
                      className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-amber-500 px-2 py-1 font-semibold text-black"
                    >
                      <Wrench className="h-3 w-3" /> 一键自愈
                    </button>
                  </div>
                ) : null}

                <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--lynx-glass-border)] pt-3 text-xs">
                  <div className="flex items-center gap-2">
                    <Link
                      href={`/bots/${bot.id}`}
                      className="font-medium text-[#00E5FF] hover:underline"
                    >
                      看诊断 →
                    </Link>
                    <button
                      type="button"
                      onClick={() => {
                        void handleCloneBot(bot);
                      }}
                      className="inline-flex items-center gap-1 text-[11px] text-[var(--lynx-text-muted)] hover:text-[#00E5FF]"
                    >
                      <Copy className="h-3 w-3" /> 复制再开
                    </button>
                    {bot.env !== "live" ? (
                      <Link
                        href={`/bots/${bot.id}?graduate=1`}
                        className="inline-flex items-center gap-1 text-[11px] text-amber-400 hover:underline"
                      >
                        <Rocket className="h-3 w-3" /> 转实盘
                      </Link>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {bot.status !== "running" ? (
                      <Button
                        variant="profit"
                        size="sm"
                        aria-label={`启动 ${bot.name}`}
                        onClick={() => {
                          void setBotStatus(bot.id, "running");
                        }}
                      >
                        <Play className="h-3.5 w-3.5" />
                      </Button>
                    ) : (
                      <Button
                        variant="outline"
                        size="sm"
                        aria-label={`暂停 ${bot.name}`}
                        onClick={() => {
                          void setBotStatus(bot.id, "paused");
                        }}
                      >
                        <Pause className="h-3.5 w-3.5" />
                      </Button>
                    )}
                    <Button
                      variant="danger"
                      size="sm"
                      aria-label={`停止 ${bot.name}`}
                      onClick={() => {
                        setStopTarget(bot);
                      }}
                    >
                      <Square className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="lynx-glass hidden overflow-x-auto rounded-2xl p-4 md:block">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
                <th className="py-2">名称</th>
                <th className="py-2">交易对</th>
                <th className="py-2">状态</th>
                <th className="py-2">档位</th>
                <th className="py-2 text-right">投入</th>
                <th className="py-2 text-right">实时盈亏</th>
                <th className="py-2 text-right">迷你曲线</th>
                <th className="py-2 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--lynx-glass-border)]">
              {sortedFilteredBots.map((bot) => (
                <tr key={bot.id}>
                  <td className="py-2.5 font-bold">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Link href={`/bots/${bot.id}`} className="hover:text-[#00E5FF]">
                        {bot.name}
                      </Link>
                      {bot.env !== "live" ? <SimulationBadge environment={bot.env} /> : <Badge variant="profit">实盘</Badge>}
                    </div>
                  </td>
                  <td className="lynx-mono-num py-2.5">{bot.symbol}</td>
                  <td className="py-2.5">
                    <Badge
                      variant={
                        bot.status === "running"
                          ? "profit"
                          : bot.status === "paused"
                            ? "warning"
                            : "loss"
                      }
                    >
                      {STATUS_LABELS[bot.status]}
                    </Badge>
                  </td>
                  <td className="py-2.5 text-[var(--lynx-text-muted)]">
                    {MODE_LABELS[bot.mode] ?? bot.mode}
                  </td>
                  <td className="lynx-mono-num py-2.5 text-right">${bot.allocatedUsdt}</td>
                  <td className="py-2.5 text-right">
                    <PnLText value={bot.pnlUsdt} suffix="U" />
                  </td>
                  <td className="py-2.5 text-right">
                    <div className="inline-block">
                      <MiniSparkline values={bot.sparkline} />
                    </div>
                  </td>
                  <td className="py-2.5 text-right">
                    <Link href={`/bots/${bot.id}`} className="text-[#00E5FF] hover:underline">
                      详情控制台 →
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <ConfirmDangerDialog
        open={batchCloseOpen}
        onClose={() => {
          setBatchCloseOpen(false);
        }}
        onConfirm={() => {
          setBatchCloseOpen(false);
          void runBatchAction("emergency_close", true);
        }}
        title={`确认批量平仓 ${String(selectedIds.length)} 台机器人`}
        description="将按当前市价平掉所选机器人的全部持仓并撤销所有挂单。"
        consequences={[
          `涉及 ${String(selectedIds.length)} 台机器人立即停止运行`,
          "全部未成交挂单将撤单，现有持仓市价平出",
        ]}
        confirmPhrase="BATCH CLOSE"
      />

      <ConfirmDangerDialog
        open={stopTarget !== null}
        onClose={() => {
          setStopTarget(null);
        }}
        onConfirm={() => {
          if (stopTarget) {
            void setBotStatus(stopTarget.id, "stopped");
          }
          setStopTarget(null);
        }}
        title={`确认停止机器人 ${stopTarget?.name ?? ""}`}
        description="停止操作会结束策略的自动盯盘和挂单循环。"
        consequences={[
          "立即撤销该机器人当前尚未成交的挂单",
          "若仍有持仓在身，请前往详情页手动平仓或使用“紧急全平”",
          `当前投入资金：${String(stopTarget?.allocatedUsdt ?? 0)} U`,
        ]}
        confirmPhrase="STOP BOT"
      />
    </div>
  );
}
