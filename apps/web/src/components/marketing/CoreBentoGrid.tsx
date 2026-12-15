"use client";

import { Badge, Card, CardContent, CardDescription, CardHeader, CardTitle, cn } from "@alphalynx/ui";
import {
  Activity,
  BellRing,
  Bot,
  Cpu,
  FlaskConical,
  Layers,
  Radar,
  ShieldAlert,
} from "lucide-react";
import type { ReactElement } from "react";
import { BENTO_FEATURES, MARKETING_COPY } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

const ICON_MAP = {
  radar: Radar,
  council: Bot,
  strategies: Layers,
  shield: ShieldAlert,
  lab: FlaskConical,
  realtime: Activity,
  guard: Cpu,
  alerts: BellRing,
} as const;

/**
 * 4. 核心功能 Bento Grid：涵盖 Lynx Radar、Lynx Council、多策略库、Lynx Shield、Lynx Lab、实时同步、Lynx Guard 与实时通知。
 */
export function CoreBentoGrid(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];

  return (
    <section id="features" className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="mb-10 max-w-2xl">
        <Badge variant="cyan">8 Core Modules</Badge>
        <h2 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">{copy.bentoTitle}</h2>
        <p className="mt-2 text-sm text-[var(--lynx-text-muted)]">{copy.bentoSub}</p>
      </div>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {BENTO_FEATURES.map((feat) => {
          const Icon = ICON_MAP[feat.id as keyof typeof ICON_MAP];
          return (
            <Card
              key={feat.id}
              glow={feat.span === "wide" ? "cyan" : "none"}
              className={cn(
                "flex flex-col justify-between transition-transform duration-200 hover:-translate-y-0.5",
                feat.span === "wide" ? "lg:col-span-2" : "lg:col-span-1"
              )}
            >
              <CardHeader>
                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl border border-[#00E5FF]/30 bg-[#00E5FF]/10 text-[#00E5FF]">
                      <Icon className="h-4 w-4" />
                    </span>
                    <Badge variant={feat.id === "shield" ? "profit" : "purple"}>
                      {feat.badge}
                    </Badge>
                  </div>
                  <CardTitle>{feat.title}</CardTitle>
                  <CardDescription>{feat.description}</CardDescription>
                </div>
              </CardHeader>
              <CardContent className="pt-2">
                <div className="lynx-mono-num rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5 text-[11px] text-[#00E5FF]">
                  {feat.highlight}
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>
    </section>
  );
}
