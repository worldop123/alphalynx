"use client";

import { Badge, EmptyState } from "@alphalynx/ui";
import { AlertCircle, ArrowRight, Layers } from "lucide-react";
import Link from "next/link";
import { useMemo, useState, type ReactElement } from "react";
import { ALL_17_STRATEGIES } from "../../../lib/console/data";

/**
 * 8. 策略广场页：17 套内置事件驱动策略，支持分类、风险等级、适用市场与最低资金筛选。
 */
export default function StrategyHubPage(): ReactElement {
  const [category, setCategory] = useState("all");
  const [risk, setRisk] = useState("all");
  const [market, setMarket] = useState("all");
  const [maxMinCapital, setMaxMinCapital] = useState(5000);

  const categories = useMemo(
    () => Array.from(new Set(ALL_17_STRATEGIES.map((s) => s.category))),
    []
  );

  const filtered = useMemo(() => {
    return ALL_17_STRATEGIES.filter((s) => {
      if (category !== "all" && s.category !== category) {
        return false;
      }
      if (risk !== "all" && s.riskLevel !== risk) {
        return false;
      }
      if (market !== "all" && !s.markets.includes(market)) {
        return false;
      }
      return s.minCapitalUsdt <= maxMinCapital;
    });
  }, [category, maxMinCapital, market, risk]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Layers className="h-6 w-6 text-[#00E5FF]" />
            <span>Lynx Hub · 策略广场（共 17 套同构策略）</span>
          </h1>
          <p className="mt-1 flex items-center gap-1.5 text-xs text-amber-300">
            <AlertCircle className="h-3.5 w-3.5" />
            <span>全部策略均声明允许的交易模式并受 Lynx Shield 管控；历史回测不代表未来收益</span>
          </p>
        </div>
        <Link
          href="/hub/community"
          className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2 text-xs font-semibold text-black"
        >
          <span>社区跟单市场 &amp; 模拟大赛</span>
          <ArrowRight className="h-3.5 w-3.5" />
        </Link>
      </div>

      {/* 筛选栏 */}
      <div className="lynx-glass grid gap-3 rounded-2xl p-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <label className="mb-1 block text-[var(--lynx-text-muted)]">策略分类</label>
          <select
            aria-label="Category filter"
            value={category}
            onChange={(e) => {
              setCategory(e.target.value);
            }}
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          >
            <option value="all">全部分类</option>
            {categories.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="mb-1 block text-[var(--lynx-text-muted)]">风险等级</label>
          <select
            aria-label="Risk filter"
            value={risk}
            onChange={(e) => {
              setRisk(e.target.value);
            }}
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          >
            <option value="all">全部风险</option>
            <option value="低">低</option>
            <option value="中">中</option>
            <option value="中高">中高</option>
            <option value="高">高</option>
          </select>
        </div>

        <div>
          <label className="mb-1 block text-[var(--lynx-text-muted)]">支持市场</label>
          <select
            aria-label="Market filter"
            value={market}
            onChange={(e) => {
              setMarket(e.target.value);
            }}
            className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
          >
            <option value="all">全部市场</option>
            <option value="现货">现货</option>
            <option value="U本位永续">U本位永续</option>
            <option value="币本位合约">币本位合约</option>
            <option value="交割合约">交割合约</option>
            <option value="期权">期权</option>
          </select>
        </div>

        <div>
          <label className="mb-1 block text-[var(--lynx-text-muted)]">
            建议最小资金上限 ≤ ${maxMinCapital}
          </label>
          <input
            type="range"
            min={50}
            max={5000}
            step={50}
            value={maxMinCapital}
            onChange={(e) => {
              setMaxMinCapital(Number(e.target.value));
            }}
            className="mt-2 w-full accent-[#00E5FF]"
          />
        </div>
      </div>

      {filtered.length === 0 ? (
        <EmptyState title="没有匹配筛选条件的策略" description="请尝试放宽风险等级或资金门槛筛选条件" />
      ) : (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {filtered.map((s) => (
            <Link
              key={s.code}
              href={`/hub/${s.code}`}
              prefetch={false}
              className="lynx-glass group flex flex-col justify-between rounded-2xl p-5 transition-colors hover:border-[#00E5FF]/60"
            >
              <div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Badge variant="purple">{s.batch}</Badge>
                  <Badge
                    variant={
                      s.riskLevel === "低"
                        ? "profit"
                        : s.riskLevel === "中"
                          ? "cyan"
                          : "warning"
                    }
                  >
                    风险：{s.riskLevel}
                  </Badge>
                </div>
                <h2 className="mt-3 text-base font-bold group-hover:text-[#00E5FF]">{s.name}</h2>
                <p className="mt-1 text-xs text-[#00E5FF]">
                  {s.category} · 建议 ≥ ${s.minCapitalUsdt}
                </p>
                <p className="mt-2 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                  {s.description}
                </p>
              </div>

              <div className="mt-4 flex items-center justify-between border-t border-[var(--lynx-glass-border)] pt-3 text-xs">
                <span className="lynx-mono-num text-[#16C784]">
                  默认回测 +{s.sampleBacktest.returnPct}% (夏普 {s.sampleBacktest.sharpe})
                </span>
                <span className="inline-flex items-center gap-1 font-semibold text-[#00E5FF]">
                  <span>详情</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </span>
              </div>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
