"use client";

import { Badge } from "@alphalynx/ui";
import { Eye, ShieldCheck } from "lucide-react";
import Link from "next/link";
import type { ReactElement } from "react";

interface ShadowBenchmarkCard {
  templateCode: string;
  schemeName: string;
  envLabel: string;
  sampleDays: number;
  shadowNetRoiPct: string;
  shadowMaxDdPct: string;
  status: string;
}

const SHADOW_TRANSPARENCY_ROWS: ShadowBenchmarkCard[] = [
  {
    templateCode: "TPL-L0-BASIS-1K",
    schemeName: "L0 正向期现基差套利（1,000U 档）",
    envLabel: "官方影子盘实盘行情",
    sampleDays: 30,
    shadowNetRoiPct: "+1.42%",
    shadowMaxDdPct: "0.38%",
    status: "实证通过 · 活跃",
  },
  {
    templateCode: "TPL-L1-EARN-GRID-500",
    schemeName: "L1 生息现货网格 ETH/USDT（500U 档）",
    envLabel: "官方影子盘实盘行情",
    sampleDays: 30,
    shadowNetRoiPct: "+3.85%",
    shadowMaxDdPct: "3.12%",
    status: "实证通过 · 活跃",
  },
  {
    templateCode: "TPL-L2-CTA-PORTFOLIO-5K",
    schemeName: "L2 多币 CTA + 波动率目标（5,000U 档）",
    envLabel: "官方影子盘实盘行情",
    sampleDays: 30,
    shadowNetRoiPct: "+6.20%",
    shadowMaxDdPct: "6.45%",
    status: "实证通过 · 活跃",
  },
  {
    templateCode: "TPL-L3-IRON-CONDOR-2K",
    schemeName: "L3 期权铁鹰 + 动量突破（2,000U 档）",
    envLabel: "官方影子盘 · 观察期",
    sampleDays: 14,
    shadowNetRoiPct: "-1.15%",
    shadowMaxDdPct: "5.90%",
    status: "衰退预警 · 降权观察",
  },
];

export function ShadowTransparencySection(): ReactElement {
  return (
    <section className="mx-auto max-w-7xl px-4 py-12 sm:px-6 lg:px-8">
      <div className="lynx-glass rounded-3xl border border-white/10 p-6 sm:p-8">
        <div className="flex flex-col justify-between gap-4 md:flex-row md:items-center">
          <div>
            <div className="flex items-center gap-2">
              <Badge variant="purple">官方影子盘透明度看板</Badge>
              <Badge variant="cyan">示例实证展示</Badge>
            </div>
            <h2 className="mt-3 text-xl font-bold tracking-tight sm:text-2xl">
              拒绝“只晒高光回测”：正负样本同台展示，自动衰退下架机制
            </h2>
            <p className="mt-1.5 max-w-2xl text-xs text-[var(--lynx-text-muted)] sm:text-sm">
              所有内置策略模板每周自动在最新行情上滚动重测，并附带真实滑点/手续费影子盘追踪。连续不达标模板自动打标【衰退警告】并从推荐位摘除。
            </p>
          </div>
          <Link
            href="/templates"
            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-4 py-2 text-xs font-semibold text-[#00E5FF] hover:bg-[#00E5FF]/20"
          >
            <Eye className="h-4 w-4" />
            查看全部 260+ 模板与剧本
          </Link>
        </div>

        <div className="mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {SHADOW_TRANSPARENCY_ROWS.map((row) => {
            const positive = row.shadowNetRoiPct.startsWith("+");
            const warning = row.status.includes("衰退");
            return (
              <div
                key={row.templateCode}
                className="rounded-xl border border-white/10 bg-black/30 p-4 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="lynx-mono-num text-[10px] text-[var(--lynx-text-muted)]">
                    {row.templateCode}
                  </span>
                  <Badge variant={warning ? "warning" : "profit"}>{row.status}</Badge>
                </div>
                <div className="mt-2 font-semibold">{row.schemeName}</div>
                <div className="mt-1 text-[11px] text-[var(--lynx-text-muted)]">
                  {row.envLabel} · {row.sampleDays} 天窗口
                </div>
                <div className="mt-3 flex items-baseline justify-between border-t border-white/10 pt-2.5">
                  <div>
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">扣除费用后净表现</div>
                    <div
                      className={`lynx-mono-num text-base font-bold ${
                        positive ? "text-[#16C784]" : "text-[#EA3943]"
                      }`}
                    >
                      {row.shadowNetRoiPct}
                    </div>
                  </div>
                  <div className="text-right">
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">影子最大回撤</div>
                    <div className="lynx-mono-num font-semibold text-amber-300">
                      -{row.shadowMaxDdPct}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>

        <div className="mt-4 flex items-center gap-2 text-[11px] text-[var(--lynx-text-muted)]">
          <ShieldCheck className="h-4 w-4 text-[#16C784]" />
          <span>
            说明：以上为影子盘实证评估机制展示卡片，影子盘净表现与历史回测均不代表未来实际盈利；交易盈亏受流动性与滑点影响。
          </span>
        </div>
      </div>
    </section>
  );
}
