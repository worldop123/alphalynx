"use client";

import { Check, HelpCircle, Inbox } from "lucide-react";
import { useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { useLynxUiTranslation } from "../i18n";
import { cn } from "../utils";

export const QUANT_GLOSSARY: Record<string, { title: string; plain: string; example: string }> = {
  资金费率: {
    title: "资金费率",
    plain: "做合约时多空双方每隔几小时互相付的一笔平衡费，用来让合约价格贴近现货价。",
    example: "费率为 +0.01% 时，每 1,000U 多单每隔 8 小时向空单支付约 0.1U。",
  },
  强平价: {
    title: "强平价（爆仓线）",
    plain: "当保证金快亏光时，系统为了不倒欠交易所钱而强制帮你平仓的价格。",
    example: "用 3 倍杠杆做多 48,000 的 BTC，如果跌到约 32,200 附近会触发强平。",
  },
  夏普比率: {
    title: "夏普比率",
    plain: "衡量“承担同样波动风险能换来多少超额回报”的指标，越高代表赚得越稳。",
    example: "同样赚 20%，大起大落夏普只有 0.8，稳步上涨夏普可达 2.0 以上。",
  },
  最大回撤: {
    title: "最大回撤",
    plain: "账户资金从历史最高点一路跌到最低点时的最大亏损幅度，代表最难受的那一段。",
    example: "资金从 1,000U 涨到 1,200U 后回落到 1,080U，这段最大回撤就是 10%。",
  },
  "逐仓/全仓": {
    title: "逐仓 vs 全仓",
    plain: "逐仓指单个机器人/仓位独立算风险，亏完这一份保证金不影响别的钱；全仓则是所有余额共担风险。",
    example: "新手建议用逐仓，拿 50U 跑一个网格，最多只影响这 50U。",
  },
  "Delta 中性": {
    title: "Delta 中性",
    plain: "同时买现货又等额做空合约，币价涨跌本身不赚钱也不亏钱，专门稳吃资金费率或价差。",
    example: "买 1 个 ETH 现货 + 开 1 个 ETH 空单，无论涨跌总价值几乎不变，每 8 小时收空头费率。",
  },
  "Maker/Taker": {
    title: "挂单(Maker) / 吃单(Taker)",
    plain: "挂限价单等人来成交叫 Maker（手续费极低甚至返佣）；直接按市价秒成交叫 Taker（手续费稍高）。",
    example: "1,000U 成交，Maker 手续费约 0.2U，Taker 约 0.5U。",
  },
  高水位线: {
    title: "高水位线（HWM）",
    plain: "账户曾经达到过的最高权益记录，风控回撤和分成结算通常都从这个最高点往下算。",
    example: "净值冲到 10,500U 后，即使以后跌回 9,500U，高水位依然记为 10,500U。",
  },
  影子盘: {
    title: "系统自带模拟盘（影子盘）",
    plain: "不用绑定任何交易所账号，系统用 10,000 虚拟 USDT 对接真实交易所实时行情帮你试跑策略，零本金风险。",
    example: "新用户注册后点“一键体验”即可 10 秒看机器人按真实 BTC 价格自动买卖。",
  },
  扣费净盈亏: {
    title: "扣费净盈亏（真实落袋预估）",
    plain: "不是交易所界面上的表面浮盈，而是扣除实际开仓手续费、预估平仓手续费和滑点、再加减资金费之后的真正到手利润。",
    example: "表面赚 +0.8U，但开平仓手续费+滑点合计 1.0U，净盈亏实际为 -0.2U，系统会拒绝误判“止盈”。",
  },
  真实保本价: {
    title: "真实保本价",
    plain: "把双边手续费、滑点和资金费成本都算进去之后，平仓正好不亏钱的价格；所有保本止损都会推到此价格之上。",
    example: "做多 10,000 买入时裸价是 10,000，算入 0.13% 双边成本后真实保本价约为 10,013。",
  },
};

/**
 * 新手术语科普气泡（支持桌面悬停与移动端点击弹出人话解释 + 通俗举例）。
 */
export function TermTooltip({
  term,
  plain,
  example,
  children,
  className,
}: {
  term: string;
  plain?: string;
  example?: string;
  children?: ReactNode;
  className?: string;
}): ReactElement {
  const [hovered, setHovered] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [placeBelow, setPlaceBelow] = useState(false);
  const open = hovered || pinned;
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const entry = QUANT_GLOSSARY[term];
  const resolvedPlain = plain ?? entry?.plain ?? `${term} 是量化交易中的常用指标。`;
  const resolvedExample = example ?? entry?.example;

  const updatePlacement = (): void => {
    const top = wrapRef.current?.getBoundingClientRect().top ?? 300;
    setPlaceBelow(top < 220);
  };

  useEffect(() => {
    if (!open) return undefined;
    const onDocClick = (e: MouseEvent): void => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setPinned(false);
        setHovered(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
    };
  }, [open]);

  return (
    <span ref={wrapRef} className={cn("relative inline-flex items-center gap-1", className)}>
      <span>{children ?? term}</span>
      <button
        type="button"
        aria-label={`解释术语 ${term}`}
        onClick={(e) => {
          e.stopPropagation();
          updatePlacement();
          setPinned((v) => !v);
        }}
        onMouseEnter={() => {
          updatePlacement();
          setHovered(true);
        }}
        onMouseLeave={() => {
          setHovered(false);
        }}
        className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[var(--lynx-text-muted)] transition-colors hover:bg-[#00E5FF]/15 hover:text-[#00E5FF]"
      >
        <HelpCircle className="h-3.5 w-3.5" />
      </button>
      {open ? (
        <span
          role="tooltip"
          className={cn(
            "lynx-glass fixed inset-x-4 bottom-24 z-50 rounded-xl border border-[#00E5FF]/35 bg-[var(--lynx-surface)] p-3 text-left text-xs font-normal shadow-2xl md:absolute md:inset-x-auto md:left-1/2 md:w-64 md:-translate-x-1/2",
            placeBelow ? "md:top-full md:bottom-auto md:mt-2" : "md:bottom-full md:top-auto md:mb-2"
          )}
        >
          <span className="block font-bold text-[#00E5FF]">{entry?.title ?? term}</span>
          <span className="mt-1 block leading-relaxed text-[var(--lynx-text)]">{resolvedPlain}</span>
          {resolvedExample ? (
            <span className="mt-1.5 block rounded-lg bg-white/[0.04] px-2 py-1 text-[11px] leading-relaxed text-[var(--lynx-text-muted)]">
              举例：{resolvedExample}
            </span>
          ) : null}
        </span>
      ) : null}
    </span>
  );
}

export interface StepItem {
  id: string;
  label: string;
  status: "done" | "active" | "pending";
}

/**
 * 步骤进度条 Stepper（用于建机器人向导、回测→模拟盘→实盘晋级门槛等流程）。
 */
export function Stepper({
  steps,
  className,
}: {
  steps: StepItem[];
  className?: string;
}): ReactElement {
  return (
    <ol
      data-testid="lynx-stepper"
      className={cn("flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3", className)}
    >
      {steps.map((step, idx) => {
        const isDone = step.status === "done";
        const isActive = step.status === "active";
        return (
          <li key={step.id} className="flex flex-1 items-center gap-2">
            <span
              className={cn(
                "lynx-mono-num flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-bold",
                isDone && "border-[#16C784] bg-[#16C784]/15 text-[#16C784]",
                isActive &&
                  "border-[#00E5FF] bg-gradient-to-br from-[#00E5FF]/25 to-[#7C3AED]/25 text-[#00E5FF]",
                !isDone &&
                  !isActive &&
                  "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
              )}
            >
              {isDone ? <Check className="h-3.5 w-3.5" /> : idx + 1}
            </span>
            <span
              className={cn(
                "text-xs font-medium",
                isActive
                  ? "text-[var(--lynx-text)]"
                  : isDone
                    ? "text-[#16C784]"
                    : "text-[var(--lynx-text-muted)]"
              )}
            >
              {step.label}
            </span>
            {idx < steps.length - 1 ? (
              <div className="hidden h-px flex-1 bg-[var(--lynx-glass-border)] sm:block" />
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

/**
 * 空状态占位组件 EmptyState。
 */
export function EmptyState({
  title,
  description,
  action,
  className,
}: {
  title?: string;
  description?: string;
  action?: ReactNode;
  className?: string;
}): ReactElement {
  const { t } = useLynxUiTranslation();
  return (
    <div
      data-testid="lynx-empty-state"
      className={cn(
        "flex flex-col items-center justify-center rounded-xl border border-dashed border-[var(--lynx-glass-border)] px-4 py-10 text-center",
        className
      )}
    >
      <div className="mb-2 flex h-10 w-10 items-center justify-center rounded-full bg-white/5 text-[var(--lynx-text-muted)]">
        <Inbox className="h-5 w-5" />
      </div>
      <div className="text-sm font-medium text-[var(--lynx-text)]">{title ?? t("emptyTitle")}</div>
      <div className="mt-1 max-w-xs text-xs text-[var(--lynx-text-muted)]">
        {description ?? t("emptyDesc")}
      </div>
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

/**
 * 骨架屏加载占位 Skeleton。
 */
export function Skeleton({ className }: { className?: string }): ReactElement {
  return (
    <div
      data-testid="lynx-skeleton"
      className={cn(
        "animate-pulse rounded-lg bg-slate-500/15 motion-reduce:animate-none",
        className
      )}
    />
  );
}
