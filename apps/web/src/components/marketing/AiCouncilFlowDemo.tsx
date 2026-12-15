"use client";

import { Badge, Button, cn } from "@alphalynx/ui";
import { useReducedMotion } from "framer-motion";
import { ArrowRight, BrainCircuit, CheckCircle2, Play, ShieldCheck, Zap } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { COUNCIL_STAGES, MARKETING_COPY } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 5. AI 多专家委员会动画流程演示：
 * 4 位专家并发研判 -> 首席决策官汇总 -> Lynx Shield 硬核风控审核 -> Execution OMS 执行。
 */
export function AiCouncilFlowDemo(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];
  const reduced = useReducedMotion();

  // 0: 4位专家并发；1: 首席决策官；2: Lynx Shield 风控；3: OMS 执行
  const [phase, setPhase] = useState(0);
  const [autoPlay, setAutoPlay] = useState(true);

  useEffect(() => {
    if (!autoPlay || reduced) {
      return undefined;
    }
    const id = window.setInterval(() => {
      setPhase((prev) => (prev + 1) % 4);
    }, 2600);
    return () => {
      window.clearInterval(id);
    };
  }, [autoPlay, reduced]);

  const experts = COUNCIL_STAGES.slice(0, 4);
  const pipelineTail = COUNCIL_STAGES.slice(4);

  return (
    <section id="council" className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <Badge variant="purple">Lynx Council + Lynx Shield</Badge>
          <h2 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">{copy.councilTitle}</h2>
          <p className="mt-1.5 text-sm text-[var(--lynx-text-muted)]">{copy.councilSub}</p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setAutoPlay((p) => !p);
            }}
          >
            <Play className="h-3.5 w-3.5" />
            <span>{autoPlay ? "暂停自动流转" : "开启自动演示"}</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              setPhase((prev) => (prev + 1) % 4);
            }}
          >
            <span>推演下一步</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      <div className="lynx-glass rounded-2xl p-5 sm:p-6">
        {/* 第一阶段：4 位专家并发研判 */}
        <div className="mb-4 flex items-center justify-between">
          <span className="inline-flex items-center gap-2 text-xs font-semibold text-[#00E5FF]">
            <BrainCircuit className="h-4 w-4" />
            <span>STEP 1 · 4 位专业 Agent 并发会诊</span>
          </span>
          <Badge variant={phase === 0 ? "cyan" : "profit"}>
            {phase === 0 ? "并发推理中..." : "专家意见已归集"}
          </Badge>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {experts.map((expert) => (
            <div
              key={expert.id}
              onClick={() => {
                setPhase(0);
              }}
              className={cn(
                "cursor-pointer rounded-xl border p-3.5 transition-all",
                phase === 0
                  ? "border-[#00E5FF]/70 bg-[#00E5FF]/10 shadow-lg shadow-[#00E5FF]/10"
                  : "border-[var(--lynx-glass-border)] bg-black/20"
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-bold">{expert.role}</span>
                <Badge variant={expert.tone}>{expert.metric}</Badge>
              </div>
              <div className="lynx-mono-num mt-1 text-[10px] text-[var(--lynx-text-muted)]">
                {expert.badge}
              </div>
              <p className="mt-2 text-xs leading-relaxed text-slate-300">{expert.summary}</p>
            </div>
          ))}
        </div>

        {/* 第二阶段：首席决策官 -> Lynx Shield -> Execution */}
        <div className="mt-6 grid gap-3 lg:grid-cols-3">
          {pipelineTail.map((stage, idx) => {
            const stagePhase = idx + 1;
            const active = phase === stagePhase;
            const completed = phase > stagePhase;
            const Icon =
              stage.id === "shield" ? ShieldCheck : stage.id === "exec" ? Zap : BrainCircuit;
            return (
              <div
                key={stage.id}
                onClick={() => {
                  setPhase(stagePhase);
                }}
                className={cn(
                  "cursor-pointer rounded-xl border p-4 transition-all",
                  active
                    ? "border-[#00E5FF] bg-gradient-to-br from-[#00E5FF]/15 to-[#7C3AED]/15 shadow-lg shadow-[#00E5FF]/15"
                    : completed
                      ? "border-[#16C784]/50 bg-[#16C784]/10"
                      : "border-[var(--lynx-glass-border)] bg-black/25"
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-bold">
                    <Icon
                      className={cn(
                        "h-4 w-4",
                        stage.id === "shield" ? "text-[#16C784]" : "text-[#00E5FF]"
                      )}
                    />
                    <span>
                      STEP {stagePhase + 1} · {stage.role}
                    </span>
                  </span>
                  {completed ? (
                    <CheckCircle2 className="h-4 w-4 text-[#16C784]" />
                  ) : (
                    <Badge variant={stage.tone}>{stage.metric}</Badge>
                  )}
                </div>
                <div className="lynx-mono-num mt-1 text-[10px] text-[var(--lynx-text-muted)]">
                  {stage.badge}
                </div>
                <p className="mt-2 text-xs leading-relaxed text-slate-300">{stage.summary}</p>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
