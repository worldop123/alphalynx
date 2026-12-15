"use client";

import { Badge, useLynxTheme, useLynxToast } from "@alphalynx/ui";
import { Bot, Command, Pause, Radar, Search, Sparkles, Terminal, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../lib/realtime/consoleContext";
import { useAppStore } from "../store/useAppStore";

interface CommandItem {
  id: string;
  group: "动作" | "币种行情" | "我的机器人" | "页面跳转";
  label: string;
  desc: string;
  onRun: () => void;
}

export function CommandPalette({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}): ReactElement | null {
  const router = useRouter();
  const { toast } = useLynxToast();
  const { toggleColorHabit, toggleTheme } = useLynxTheme();
  const { apiClient, exchangeHealthList } = useConsoleRealtime();
  const preferredSimEnv = exchangeHealthList.some((h) => h.env === "demo")
    ? "demo"
    : exchangeHealthList.some((h) => h.env === "testnet")
      ? "testnet"
      : "shadow";
  const accessToken = useAppStore((s) => s.accessToken);
  const environment = useAppStore((s) => s.environment);
  const setEnvironment = useAppStore((s) => s.setEnvironment);
  const setXiaoLingOpen = useAppStore((s) => s.setXiaoLingOpen);

  const [query, setQuery] = useState("");
  const [bots, setBots] = useState<Array<{ id: string; name: string; symbol: string; status: string }>>([]);
  const [symbols, setSymbols] = useState<Array<{ symbol: string; name: string; price: number }>>([]);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    void apiClient
      .searchExchangeMarkets({ exchange: "okx", market_type: "linear_perp", limit: 30 })
      .then((res) => {
        setSymbols(
          res.data.items.map((i) => ({ symbol: i.symbol, name: i.name, price: i.price }))
        );
      })
      .catch(() => undefined);
    if (accessToken) {
      void apiClient
        .listBots()
        .then((res) => {
          setBots(
            res.data.map((b) => ({
              id: b.id,
              name: b.name || "机器人",
              symbol: b.symbol,
              status: b.status,
            }))
          );
        })
        .catch(() => undefined);
    }
  }, [accessToken, apiClient, open]);

  const commands = useMemo<CommandItem[]>(() => {
    const actions: CommandItem[] = [
      {
        id: "act-pause-all",
        group: "动作",
        label: "一键暂停所有运行中的机器人",
        desc: "不再开新单，保留已有仓位与参数",
        onRun: () => {
          const runningIds = bots.filter((b) => b.status === "running").map((b) => b.id);
          if (!accessToken || runningIds.length === 0) {
            toast({ title: runningIds.length === 0 ? "当前没有运行中的机器人" : "请先登录", variant: "info" });
            onClose();
            return;
          }
          void apiClient
            .batchManageBots({ bot_ids: runningIds, action: "pause", confirmed: true })
            .then((res) => {
              toast({ title: `已一键暂停 ${String(res.data.updated_count)} 台机器人`, variant: "warning" });
            })
            .catch(() => undefined);
          onClose();
        },
      },
      {
        id: "act-toggle-env",
        group: "动作",
        label: environment === "live" ? "切换回模拟盘 (Demo / Shadow)" : "切换至实盘视图 (Live)",
        desc: "立即改变顶栏与终端运行环境上下文",
        onRun: () => {
          setEnvironment(environment === "live" ? preferredSimEnv : "live");
          toast({ title: `已切换为${environment === "live" ? "模拟盘" : "实盘"}视图`, variant: "info" });
          onClose();
        },
      },
      {
        id: "act-xiaoling",
        group: "动作",
        label: "打开 AI 助手「小灵」",
        desc: "结合当前页面自动答疑与参数建议",
        onRun: () => {
          setXiaoLingOpen(true);
          onClose();
        },
      },
      {
        id: "act-color",
        group: "动作",
        label: "切换涨跌颜色（红涨绿跌 / 绿涨红跌）",
        desc: "同步全站 K 线、热力图和盈亏数字",
        onRun: () => {
          toggleColorHabit();
          onClose();
        },
      },
      {
        id: "act-theme",
        group: "动作",
        label: "切换深色 / 浅色外观主题",
        desc: "自适应护眼配色",
        onRun: () => {
          toggleTheme();
          onClose();
        },
      },
    ];

    const navPages: CommandItem[] = [
      { id: "nav-create", group: "页面跳转", label: "3 步创建交易机器人", desc: "支持系统智能自动选币与 50U 适配", onRun: () => { router.push("/bots/create"); onClose(); } },
      { id: "nav-bots", group: "页面跳转", label: "我的机器人列表与批量管理", desc: "启停、复制克隆、模拟转实盘", onRun: () => { router.push("/bots"); onClose(); } },
      { id: "nav-radar", group: "页面跳转", label: "Lynx Radar 机会雷达", desc: "扫描全市场热门与高费率机会", onRun: () => { router.push("/radar"); onClose(); } },
      { id: "nav-terminal", group: "页面跳转", label: "手动智能交易终端", desc: "三态 U/币/% 下单与拖拽止盈止损", onRun: () => { router.push("/terminal"); onClose(); } },
      { id: "nav-accounts", group: "页面跳转", label: "交易所账户与 API 绑定", desc: "管理实盘/模拟盘密钥与跨户余额诊断", onRun: () => { router.push("/accounts"); onClose(); } },
      { id: "nav-notifications", group: "页面跳转", label: "通知中心与夜间免打扰设置", desc: "防刷屏汇总与 23:00-08:00 静音规则", onRun: () => { router.push("/notifications"); onClose(); } },
    ];

    const botItems: CommandItem[] = bots.map((b) => ({
      id: `bot-${b.id}`,
      group: "我的机器人",
      label: b.name,
      desc: `${b.symbol} · 状态: ${b.status}`,
      onRun: () => {
        router.push(`/bots/${b.id}`);
        onClose();
      },
    }));

    const symItems: CommandItem[] = symbols.map((s) => ({
      id: `sym-${s.symbol}`,
      group: "币种行情",
      label: s.symbol,
      desc: `${s.name} · 现价 $${String(s.price)}`,
      onRun: () => {
        router.push(`/markets/${s.symbol.replace("/", "-").replace(":", "-")}`);
        onClose();
      },
    }));

    return [...actions, ...botItems, ...symItems, ...navPages];
  }, [accessToken, apiClient, bots, environment, onClose, router, setEnvironment, setXiaoLingOpen, symbols, toast, toggleColorHabit, toggleTheme]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands.slice(0, 14);
    return commands
      .filter((c) => `${c.label} ${c.desc} ${c.group}`.toLowerCase().includes(q))
      .slice(0, 16);
  }, [commands, query]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-label="全局快捷命令面板"
      onClick={onClose}
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 px-4 pt-16 backdrop-blur-sm"
    >
      <div
        onClick={(e) => {
          e.stopPropagation();
        }}
        className="lynx-glass w-full max-w-xl overflow-hidden rounded-2xl border border-[#00E5FF]/40 bg-[var(--lynx-bg)] shadow-2xl"
      >
        <div className="flex items-center gap-2 border-b border-[var(--lynx-glass-border)] px-4 py-3">
          <Search className="h-4 w-4 text-[#00E5FF]" />
          <input
            autoFocus
            type="text"
            data-testid="cmd-palette-input"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
            }}
            placeholder="输入命令、币种(如 BTC/大饼/SOL)、机器人或页面..."
            className="flex-1 bg-transparent text-sm text-[var(--lynx-text)] placeholder:text-[var(--lynx-text-muted)] focus:outline-none"
          />
          <button
            type="button"
            aria-label="关闭命令面板"
            onClick={onClose}
            className="rounded-lg p-1 text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="max-h-[400px] overflow-y-auto p-2">
          {filtered.length === 0 ? (
            <div className="py-10 text-center text-xs text-[var(--lynx-text-muted)]">
              没有匹配的结果
            </div>
          ) : (
            filtered.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={item.onRun}
                className="flex min-h-[44px] w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left text-xs transition hover:bg-[#00E5FF]/10"
              >
                <div className="flex min-w-0 items-center gap-2.5">
                  {item.group === "动作" ? (
                    <Sparkles className="h-4 w-4 shrink-0 text-[#00E5FF]" />
                  ) : item.group === "我的机器人" ? (
                    <Bot className="h-4 w-4 shrink-0 text-[#16C784]" />
                  ) : item.group === "币种行情" ? (
                    <Radar className="h-4 w-4 shrink-0 text-[#7C3AED]" />
                  ) : (
                    <Terminal className="h-4 w-4 shrink-0 text-[var(--lynx-text-muted)]" />
                  )}
                  <div className="min-w-0">
                    <div className="truncate font-semibold text-[var(--lynx-text)]">{item.label}</div>
                    <div className="truncate text-[11px] text-[var(--lynx-text-muted)]">{item.desc}</div>
                  </div>
                </div>
                <Badge variant="default">{item.group}</Badge>
              </button>
            ))
          )}
        </div>

        <div className="flex items-center justify-between border-t border-[var(--lynx-glass-border)] px-4 py-2 text-[11px] text-[var(--lynx-text-muted)]">
          <span className="inline-flex items-center gap-1">
            <Command className="h-3 w-3" /> 快捷键：Cmd / Ctrl + K 呼出，Esc 关闭
          </span>
          <span className="inline-flex items-center gap-1">
            <Pause className="h-3 w-3" /> 支持一键暂停全部机器人
          </span>
        </div>
      </div>
    </div>
  );
}
