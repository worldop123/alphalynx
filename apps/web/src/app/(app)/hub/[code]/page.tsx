"use client";

import { Badge, EquityCurve } from "@alphalynx/ui";
import { ArrowLeft, FlaskConical, PlayCircle } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useMemo, type ReactElement } from "react";
import { ALL_17_STRATEGIES } from "../../../../lib/console/data";

/**
 * 8. 策略详情页：包含原理流图解、参数 Schema 说明与 BTC/ETH 默认回测结果。
 */
export default function StrategyDetailPage(): ReactElement {
  const params = useParams<{ code: string }>();
  const strat =
    ALL_17_STRATEGIES.find((s) => s.code === params.code) ?? ALL_17_STRATEGIES[0];

  const backtestCurve = useMemo(
    () =>
      Array.from({ length: 30 }, (_, i) => ({
        time: 1731500000 + i * 86400,
        value: Number(
          (10000 + i * ((strat?.sampleBacktest.returnPct ?? 24) * 3.2) + Math.cos(i / 3) * 110).toFixed(2)
        ),
      })),
    [strat?.sampleBacktest.returnPct]
  );

  if (!strat) {
    return <div className="p-6 text-xs">未找到策略</div>;
  }

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <Link
        href="/hub"
        className="inline-flex items-center gap-1.5 text-xs text-[var(--lynx-text-muted)] hover:text-[#00E5FF]"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
        <span>返回策略广场</span>
      </Link>

      <div className="lynx-glass rounded-2xl p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex flex-wrap gap-2">
              <Badge variant="purple">{strat.batch}</Badge>
              <Badge variant="cyan">{strat.category}</Badge>
              <Badge variant="profit">建议资金 ≥ ${strat.minCapitalUsdt}</Badge>
            </div>
            <h1 className="mt-3 text-2xl font-black">{strat.name}</h1>
            <p className="mt-2 max-w-2xl text-xs leading-relaxed text-slate-300">
              {strat.description}
            </p>
          </div>

          <div className="flex flex-wrap gap-2">
            <Link
              href={`/lab?strategy=${encodeURIComponent(strat.code)}`}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--lynx-glass-border)] px-3.5 py-2 text-xs font-semibold hover:border-[#00E5FF]"
            >
              <FlaskConical className="h-3.5 w-3.5 text-[#00E5FF]" />
              <span>运行自定义回测</span>
            </Link>
            <Link
              href={`/bots/create?strategy=${encodeURIComponent(strat.code)}`}
              className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-xs font-bold text-[#0A0B0F]"
            >
              <PlayCircle className="h-3.5 w-3.5" />
              <span>使用此策略建机器人</span>
            </Link>
          </div>
        </div>
      </div>

      {/* 原理步骤图解 */}
      <div className="lynx-glass rounded-2xl p-5">
        <h2 className="mb-4 text-sm font-bold">策略执行原理流</h2>
        <div className="grid gap-3 sm:grid-cols-3">
          {strat.principleSteps.map((stepText, idx) => (
            <div
              key={stepText}
              className="rounded-xl border border-[#00E5FF]/30 bg-[#00E5FF]/5 p-4 text-xs"
            >
              <div className="lynx-mono-num text-[11px] font-bold text-[#00E5FF]">
                STAGE 0{idx + 1}
              </div>
              <div className="mt-1.5 font-medium text-slate-200">{stepText}</div>
            </div>
          ))}
        </div>
      </div>

      {/* 默认回测结果与曲线 */}
      <div className="lynx-glass space-y-4 rounded-2xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold">默认 BTC/ETH 近 2 年样本回测表现</h2>
          <span className="text-xs text-amber-300">历史回测不代表未来收益</span>
        </div>
        <div className="grid gap-3 sm:grid-cols-5">
          {[
            { label: "样本总收益", val: `+${String(strat.sampleBacktest.returnPct)}%`, cls: "text-[#16C784]" },
            { label: "年化收益", val: `+${String(strat.sampleBacktest.annualizedPct)}%`, cls: "text-[#16C784]" },
            { label: "最大回撤", val: `-${String(strat.sampleBacktest.maxDrawdownPct)}%`, cls: "text-[#EA3943]" },
            { label: "夏普比率", val: String(strat.sampleBacktest.sharpe), cls: "text-[#00E5FF]" },
            { label: "胜率", val: `${String(strat.sampleBacktest.winRatePct)}%`, cls: "text-[var(--lynx-text)]" },
          ].map((m) => (
            <div key={m.label} className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3 text-xs">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">{m.label}</div>
              <div className={`lynx-mono-num mt-1 text-base font-bold ${m.cls}`}>{m.val}</div>
            </div>
          ))}
        </div>
        <EquityCurve data={backtestCurve} height={220} />
      </div>

      {/* 参数 Schema */}
      <div className="lynx-glass rounded-2xl p-5 text-xs">
        <h2 className="mb-3 text-sm font-bold">策略参数 Schema（允许模式：{strat.allowedModes.join(" / ")}）</h2>
        <div className="space-y-2">
          {strat.paramSchema.map((p) => (
            <div
              key={p.key}
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 px-4 py-2.5"
            >
              <div>
                <span className="font-bold">{p.label}</span>
                <span className="lynx-mono-num ml-2 text-[#00E5FF]">({p.key})</span>
                <p className="text-[11px] text-[var(--lynx-text-muted)]">{p.tooltip}</p>
              </div>
              <Badge variant="default">默认值: {String(p.defaultValue)}</Badge>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
