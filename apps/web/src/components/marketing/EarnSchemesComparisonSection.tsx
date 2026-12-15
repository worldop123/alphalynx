"use client";

import { Badge } from "@alphalynx/ui";
import Link from "next/link";
import { useState, type ReactElement } from "react";
import { useAppStore } from "../../store/useAppStore";

interface EarnSchemeMatrixRow {
  code: string;
  tier: string;
  name: string;
  targetYieldSource: string;
  maxLeverage: string;
  dailyCircuitPct: string;
  maxDrawdownPct: string;
  riskProfile: string;
  highlightTone: "profit" | "cyan" | "warning" | "danger" | "purple";
}

const EARN_SCHEME_ROWS: EarnSchemeMatrixRow[] = [
  {
    code: "l0_fixed_yield",
    tier: "L0",
    name: "L0 零杠杆固收宝",
    targetYieldSource: "活期理财利息 + 1x 现货正向基差套利 + 低 Delta 备兑",
    maxLeverage: "1x 禁止杠杆",
    dailyCircuitPct: "0.5%",
    maxDrawdownPct: "2.0%",
    riskProfile: "严禁任何方向性净敞口，仅面对交易所信用与极端基差波动风险",
    highlightTone: "profit",
  },
  {
    code: "l05_stable_carry",
    tier: "L0.5",
    name: "L0.5 稳定现金流",
    targetYieldSource: "多币种资金费率轮动 + 跨所费率差（严格 Delta 中性）",
    maxLeverage: "≤ 2x 对冲",
    dailyCircuitPct: "1.5%",
    maxDrawdownPct: "4.0%",
    riskProfile: "最大净敞口偏差 ≤2%，强平预警距离 ≥30%，防范费率瞬时转负",
    highlightTone: "profit",
  },
  {
    code: "l1_earn_grid",
    tier: "L1",
    name: "L1 生息网格定投",
    targetYieldSource: "生息挂单现货网格（下方资金生息）+ 价值平均定投",
    maxLeverage: "1x 纯现货",
    dailyCircuitPct: "2.0%",
    maxDrawdownPct: "8.0%",
    riskProfile: "限定高流动性白名单主流币池，需承担现货单边下行回撤风险",
    highlightTone: "cyan",
  },
  {
    code: "l2_all_weather",
    tier: "L2 · 默认",
    name: "L2 全天候平衡",
    targetYieldSource: "多币种 CTA 趋势 + 波动率目标调仓 + 期权车轮 + 现金缓冲",
    maxLeverage: "≤ 3x",
    dailyCircuitPct: "3.0%",
    maxDrawdownPct: "15.0%",
    riskProfile: "相关性集中度限制，趋势震荡切换期间存在一定回撤可能",
    highlightTone: "cyan",
  },
  {
    code: "l3_hunter_swing",
    tier: "L3",
    name: "L3 猎手波段",
    targetYieldSource: "横截面动量（多强空弱）+ 放量突破 + 合约网格 + 期权铁鹰",
    maxLeverage: "≤ 10x",
    dailyCircuitPct: "8.0%",
    maxDrawdownPct: "25.0%",
    riskProfile: "单币仓位上限 20%，中高波动需严格执行止损与阶梯降杠杆",
    highlightTone: "warning",
  },
  {
    code: "l4_rocket_option_lotto",
    tier: "L4 隔离",
    name: "L4 火箭挑战仓（期权彩票 / 浮盈滚仓 / 雷达猎杀）",
    targetYieldSource: "仅期权买方（亏损封顶权利金）/ ≥1R 浮盈滚仓 / 雷达新币动量",
    maxLeverage: "独立隔离本金",
    dailyCircuitPct: "隔离仓位封顶",
    maxDrawdownPct: "独立清零止损",
    riskProfile: "默认关闭且需风险确认；绝不占用主金库保证金，亏完触发 7 天冷静期",
    highlightTone: "danger",
  },
  {
    code: "s1_barbell_dual",
    tier: "S1 双引擎",
    name: "S1 杠铃自动双引擎",
    targetYieldSource: "90% L0–L2 稳健金库 + 10% L4 隔离火箭仓自动利润抽离回流",
    maxLeverage: "分层隔离",
    dailyCircuitPct: "主/子独立熔断",
    maxDrawdownPct: "主仓 ≤ 12%",
    riskProfile: "结构上防范高倍博弈吞噬主仓本金，仍受基础市场波动影响",
    highlightTone: "purple",
  },
  {
    code: "s2_autopilot",
    tier: "S2 AI 托管",
    name: "S2 Lynx Autopilot 全托管",
    targetYieldSource: "Lynx Council 每 4 小时识别市场体制并在授权子方案内再平衡",
    maxLeverage: "受回撤上限约束",
    dailyCircuitPct: "硬风控不可关",
    maxDrawdownPct: "自选 5%–20%",
    riskProfile: "AI 决策无直连下单权，100% 经由 Lynx Shield 一票否决审查",
    highlightTone: "purple",
  },
];

export function EarnSchemesComparisonSection(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const [selectedTier, setSelectedTier] = useState<string>("all");

  const visibleRows =
    selectedTier === "all"
      ? EARN_SCHEME_ROWS
      : EARN_SCHEME_ROWS.filter((r) => r.code.startsWith(selectedTier));

  const isEn = locale === "en";

  return (
    <section id="earn-schemes" className="mx-auto max-w-7xl px-4 py-14 sm:px-6 lg:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 md:flex-row md:items-end">
        <div>
          <Badge variant="cyan">8 大全谱系赚U方案矩阵</Badge>
          <h2 className="mt-3 text-2xl font-extrabold tracking-tight sm:text-3xl">
            {isEn
              ? "From L0 Zero-Leverage Yield to L4 Loss-Capped Challenges"
              : "从 L0 零杠杆固收到 L4 亏损隔离封顶，自主选择风险预算"}
          </h2>
          <p className="mt-2 max-w-2xl text-xs text-[var(--lynx-text-muted)] sm:text-sm">
            每套方案均明确披露收益来源与真实风险边界，日亏损熔断、总回撤阶梯降杠杆与利润保险箱（Profit Lockbox）全员强制激活且不可关闭。
          </p>
        </div>
        <div className="flex flex-wrap gap-2 text-xs">
          {[
            { id: "all", label: "全部 8 套" },
            { id: "l0", label: "L0–L1 保守生息" },
            { id: "l2", label: "L2–L3 均衡波段" },
            { id: "l4", label: "L4 / S1 隔离挑战" },
            { id: "s2", label: "S2 AI 托管" },
          ].map((btn) => (
            <button
              key={btn.id}
              type="button"
              onClick={() => {
                setSelectedTier(btn.id);
              }}
              className={`rounded-full border px-3 py-1.5 font-medium transition-colors ${
                selectedTier === btn.id
                  ? "border-[#00E5FF] bg-[#00E5FF]/15 text-[#00E5FF]"
                  : "border-white/10 text-[var(--lynx-text-muted)] hover:border-white/25"
              }`}
            >
              {btn.label}
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {visibleRows.map((row) => (
          <div
            key={row.code}
            className="lynx-glass flex flex-col justify-between rounded-2xl border border-white/10 p-4 transition-colors hover:border-[#00E5FF]/40"
          >
            <div className="space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <Badge variant={row.highlightTone === "danger" ? "loss" : row.highlightTone}>
                  {row.tier}
                </Badge>
                <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                  杠杆 {row.maxLeverage}
                </span>
              </div>
              <h3 className="text-sm font-bold">{row.name}</h3>
              <p className="text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                {row.targetYieldSource}
              </p>
            </div>

            <div className="mt-4 space-y-2 border-t border-white/10 pt-3 text-[11px]">
              <div className="flex justify-between">
                <span className="text-[var(--lynx-text-muted)]">日亏损 / 总回撤熔断</span>
                <span className="lynx-mono-num font-semibold text-[#16C784]">
                  {row.dailyCircuitPct} / {row.maxDrawdownPct}
                </span>
              </div>
              <p className="text-[11px] leading-snug text-amber-300/90">风险边界：{row.riskProfile}</p>
            </div>
          </div>
        ))}
      </div>

      <div className="mt-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/10 bg-black/30 px-4 py-3 text-xs text-[var(--lynx-text-muted)]">
        <span>提示：任何策略均存在市场风险，请先完成 5 题资金人格测评并通过官方模拟盘/影子盘验证参数。</span>
        <Link
          href="/vaults"
          className="font-semibold text-[#00E5FF] hover:underline"
        >
          进入资金仓测评向导 →
        </Link>
      </div>
    </section>
  );
}
