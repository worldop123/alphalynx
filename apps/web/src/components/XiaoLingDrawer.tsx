"use client";

import { ArrowRight, Bot, Compass, Send, ShieldCheck, Sparkles, X } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useMemo, useState, type ReactElement, type SyntheticEvent } from "react";
import { MESSAGES } from "../i18n/messages";
import { createBrowserApiClient } from "../lib/realtime/centrifugeClient";
import { useAppStore } from "../store/useAppStore";

interface QuickActionCard {
  label: string;
  desc: string;
  href: string;
}

interface ChatItem {
  role: "user" | "assistant";
  text: string;
  actions?: QuickActionCard[];
}

function describeContext(pathname: string, symbol: string, env: string): {
  label: string;
  suggestions: string[];
  defaultActions: QuickActionCard[];
} {
  const envLabel = env === "live" ? "实盘账户" : "模拟盘";
  if (pathname.startsWith("/bots/create")) {
    return {
      label: `创建机器人向导 (${symbol} · ${envLabel})`,
      suggestions: ["我只有 50U 该选什么方案？", "网格和趋势策略有什么区别？", "稳健模式会帮我止损吗？"],
      defaultActions: [
        { label: "去机会雷达挑热门币", desc: "看看当前成交最活跃的主流币", href: "/radar" },
        { label: "查看风控安全规则", desc: "了解每日 3% 自动停机保护", href: "/guard" },
      ],
    };
  }
  if (pathname.startsWith("/bots/")) {
    return {
      label: `正在查看机器人详情 (${pathname.split("/").pop() ?? ""})`,
      suggestions: ["帮我看看它为什么还没下单？", "这个机器人最大可能亏多少？", "现在适合调高投入吗？"],
      defaultActions: [
        { label: "查看仓位守护设置", desc: "确认强平预警与自动减仓线", href: "/guard" },
        { label: "新建模拟盘对照", desc: "用 10,000 模拟 U 再试一个模板", href: "/bots/create" },
      ],
    };
  }
  if (pathname.startsWith("/terminal") || pathname.startsWith("/markets/")) {
    return {
      label: `${symbol} 行情与交易页面 (${envLabel})`,
      suggestions: [`${symbol} 现在适合开网格吗？`, "什么是资金费率？对我有影响吗？", "如何设置不爆仓的止损？"],
      defaultActions: [
        { label: `用 ${symbol} 一键建网格`, desc: "50U 即可在模拟盘实时预演", href: `/bots/create?symbol=${encodeURIComponent(symbol)}` },
        { label: "查看跨所价差与资金费率", desc: "对比 OKX / Binance / Bybit 实时价格", href: "/radar" },
      ],
    };
  }
  if (pathname.startsWith("/accounts")) {
    return {
      label: "交易所 API 绑定引导",
      suggestions: ["绑定 API 安全吗？能把钱转走吗？", "提示 IP 白名单报错怎么处理？", "没有交易所账号可以先试跑吗？"],
      defaultActions: [
        { label: "跳过绑定，用 10,000 模拟 U 试跑", desc: "不连交易所也能立即体验完整流程", href: "/bots/create" },
      ],
    };
  }
  return {
    label: `控制台 (${symbol} · ${envLabel})`,
    suggestions: ["新手第一步该做什么？", "只有 50U 预算能玩量化吗？", "怎么避免合约爆仓？"],
    defaultActions: [
      { label: "10 秒用 10,000 模拟 U 试跑", desc: "零本金风险体验实盘行情托管", href: "/bots/create" },
      { label: "逛逛今日机会雷达", desc: "查看全市场实时热度与资金费率", href: "/radar" },
    ],
  };
}

/**
 * 全局 AI 助手“小灵”抽屉（自动感知当前所在页面/币种上下文，并给出可点击跳转的建议卡片）。
 */
export function XiaoLingDrawer(): ReactElement | null {
  const pathname = usePathname() || "/dashboard";
  const router = useRouter();
  const open = useAppStore((s) => s.xiaoLingOpen);
  const setOpen = useAppStore((s) => s.setXiaoLingOpen);
  const locale = useAppStore((s) => s.locale);
  const accessToken = useAppStore((s) => s.accessToken);
  const activeSymbol = useAppStore((s) => s.activeSymbol);
  const environment = useAppStore((s) => s.environment);
  const msg = MESSAGES[locale];

  const ctxInfo = useMemo(
    () => describeContext(pathname, activeSymbol, environment),
    [activeSymbol, environment, pathname]
  );

  const [input, setInput] = useState("");
  const [useCloudLlm, setUseCloudLlm] = useState(false);
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState<ChatItem[]>([
    {
      role: "assistant",
      text: "你好，我是小灵！不懂技术指标、只有 50U 也没关系，你可以直接问我任何操作问题，我只会给你通俗的人话解释和风控确认。",
      actions: ctxInfo.defaultActions,
    },
  ]);

  if (!open) {
    return null;
  }

  const sendQuestion = async (rawQ: string): Promise<void> => {
    const q = rawQ.trim();
    if (!q || loading) {
      return;
    }
    setInput("");
    setHistory((prev) => [...prev, { role: "user", text: q }]);
    setLoading(true);
    try {
      if (!accessToken) {
        setHistory((prev) => [
          ...prev,
          {
            role: "assistant",
            text: `【当前上下文：${ctxInfo.label}】\n建议新手先从“系统 10,000 模拟 U 影子盘”和稳健模式开始试跑，所有真实下单都会经过 Lynx Shield 安全门禁（每日亏损超 3% 自动暂停新单），不存在固定回报或必胜承诺，系统严格帮你守住风险底线。`,
            actions: ctxInfo.defaultActions,
          },
        ]);
        return;
      }
      const api = createBrowserApiClient(() => accessToken);
      const res = await api.chatWithXiaoLing({
        question: `[页面上下文: ${ctxInfo.label}] ${q}`,
        locale,
        use_cloud_llm: useCloudLlm,
      });
      const metaParts: string[] = [];
      if (res.data.model) metaParts.push(res.data.model);
      if (typeof res.data.latency_ms === "number" && res.data.latency_ms > 0) {
        metaParts.push(`${res.data.latency_ms.toFixed(1)}ms`);
      }
      if (typeof res.data.tokens_per_sec === "number" && res.data.tokens_per_sec > 0) {
        metaParts.push(`${res.data.tokens_per_sec.toFixed(0)} tok/s`);
      }
      if (typeof res.data.llm_tokens_used === "number") {
        metaParts.push(`${String(res.data.llm_tokens_used)} Token`);
      }
      const perfBadge = metaParts.length > 0 ? `\n\n⚡ 引擎：${metaParts.join(" · ")}` : "";
      setHistory((prev) => [
        ...prev,
        {
          role: "assistant",
          text: `${res.data.answer}${perfBadge}\n💡 提示：任何快捷操作执行前仍需您本人确认并通过风控检查。`,
          actions: ctxInfo.defaultActions,
        },
      ]);
    } catch {
      setHistory((prev) => [
        ...prev,
        {
          role: "assistant",
          text: "小灵暂时没连上后台模型服务，您也可以先用下方的快捷入口继续体验，所有风控保护都在正常运转。",
          actions: ctxInfo.defaultActions,
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = (e: SyntheticEvent<HTMLFormElement>): void => {
    e.preventDefault();
    void sendQuestion(input);
  };

  return (
    <div
      role="dialog"
      aria-label="小灵 AI 助手"
      onClick={() => {
        setOpen(false);
      }}
      className="fixed inset-0 z-50 flex items-end justify-end bg-black/50 backdrop-blur-xs md:items-stretch"
    >
      <aside
        onClick={(e) => {
          e.stopPropagation();
        }}
        className="flex h-[85dvh] w-full flex-col rounded-t-3xl border border-slate-800 bg-[#0F1118] pb-[env(safe-area-inset-bottom)] shadow-2xl md:h-full md:max-w-md md:rounded-none md:border-l"
      >
        <div className="mx-auto mt-2 h-1 w-10 rounded-full bg-white/20 md:hidden" />
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2 font-semibold text-[#00E5FF]">
              <Bot className="h-5 w-5 shrink-0" />
              <span className="truncate">{msg.xiaoLingTitle}</span>
            </div>
            <div className="mt-0.5 flex items-center gap-1 truncate text-[11px] text-slate-400">
              <Compass className="h-3 w-3 shrink-0 text-[#00E5FF]" />
              <span className="truncate">已带入：{ctxInfo.label}</span>
            </div>
          </div>
          <button
            type="button"
            aria-label="关闭小灵助手"
            onClick={() => {
              setOpen(false);
            }}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg text-slate-400 hover:bg-slate-800 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* 模型模式切换（默认自家本地极速模型，可选 DeepSeek Flash 深度解析） + 快捷发问芯片 */}
        <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-1.5 text-[11px]">
          <span className="text-slate-400">
            引擎：{useCloudLlm ? "DeepSeek-Chat (云端)" : "自研本地模型 (0 Token 极速)"}
          </span>
          <button
            type="button"
            onClick={() => {
              setUseCloudLlm((v) => !v);
            }}
            className={`rounded-lg border px-2 py-0.5 text-[10px] transition ${
              useCloudLlm
                ? "border-amber-400/50 bg-amber-400/15 text-amber-300"
                : "border-[#00E5FF]/40 bg-[#00E5FF]/10 text-[#00E5FF]"
            }`}
          >
            {useCloudLlm ? "切回自研本地" : "切换 DeepSeek 深度分析"}
          </button>
        </div>
        <div className="flex gap-1.5 overflow-x-auto border-b border-slate-800/80 px-4 py-2">
          {ctxInfo.suggestions.map((sug) => (
            <button
              key={sug}
              type="button"
              onClick={() => {
                void sendQuestion(sug);
              }}
              className="shrink-0 rounded-full border border-[#00E5FF]/35 bg-[#00E5FF]/10 px-2.5 py-1 text-[11px] text-[#00E5FF] hover:bg-[#00E5FF]/20"
            >
              {sug}
            </button>
          ))}
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto p-4">
          {history.map((item, idx) => (
            <div
              key={idx}
              className={`rounded-xl p-3 text-xs leading-relaxed whitespace-pre-wrap ${
                item.role === "user"
                  ? "ml-8 bg-[#7C3AED]/25 text-slate-100"
                  : "mr-4 border border-slate-800 bg-[#141722] text-slate-200"
              }`}
            >
              <div>{item.text}</div>
              {item.actions && item.actions.length > 0 ? (
                <div className="mt-2.5 space-y-1.5 border-t border-slate-800 pt-2">
                  {item.actions.map((act) => (
                    <button
                      key={act.href + act.label}
                      type="button"
                      onClick={() => {
                        setOpen(false);
                        router.push(act.href);
                      }}
                      className="flex w-full items-center justify-between gap-2 rounded-lg border border-[#00E5FF]/30 bg-[#00E5FF]/5 px-2.5 py-2 text-left transition-colors hover:bg-[#00E5FF]/15"
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-1 font-semibold text-[#00E5FF]">
                          <Sparkles className="h-3 w-3 shrink-0" />
                          <span className="truncate">{act.label}</span>
                        </div>
                        <div className="truncate text-[10px] text-slate-400">{act.desc}</div>
                      </div>
                      <ArrowRight className="h-3.5 w-3.5 shrink-0 text-[#00E5FF]" />
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          ))}
        </div>

        <div className="flex items-center gap-1.5 px-4 pt-1 text-[10px] text-slate-400">
          <ShieldCheck className="h-3 w-3 text-[#16C784]" />
          <span>所有策略建议均需您手动确认并经风控校验</span>
        </div>

        <form onSubmit={handleSubmit} className="flex gap-2 border-t border-slate-800 p-3">
          <input
            value={input}
            onChange={(e) => {
              setInput(e.target.value);
            }}
            placeholder={msg.askXiaoLingPlaceholder}
            className="min-h-[44px] flex-1 rounded-lg border border-slate-700 bg-[#0A0B0F] px-3 py-2 text-sm text-slate-100 outline-none focus:border-[#00E5FF]"
          />
          <button
            type="submit"
            disabled={loading}
            aria-label="发送消息"
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg bg-[#00E5FF] px-3 text-slate-950 font-semibold disabled:opacity-50"
          >
            <Send className="h-4 w-4" />
          </button>
        </form>
      </aside>
    </div>
  );
}
