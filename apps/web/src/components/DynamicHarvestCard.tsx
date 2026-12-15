"use client";

import type { DynamicPositionConfigDto } from "@alphalynx/sdk";
import { Badge, TermTooltip } from "@alphalynx/ui";
import { ShieldCheck, Sparkles, TrendingUp, Zap } from "lucide-react";
import { useMemo, type ReactElement } from "react";

export const DEFAULT_DYNAMIC_HARVEST_CONFIG: DynamicPositionConfigDto = {
  enabled: true,
  harvest_mode: "steady_harvest",
  entry_fee_bps: "5.0",
  exit_fee_bps: "5.0",
  estimated_slippage_bps: "3.0",
  breakeven_buffer_pct: "0.05",
  trailing_drawdown_pct: "1.2",
  trailing_atr_mult: "1.6",
  pulse_min_net_harvest_pct: "0.35",
  pulse_fast_close_ratio_pct: "75",
  time_decay_enabled: true,
  max_sideways_hours: "18",
  negative_funding_bleed_exit: true,
  atr_derisk_enabled: true,
  drawdown_derisk_enabled: true,
  pyramid_enabled: false,
  auto_deleverage_enabled: true,
  auto_increase_leverage_enabled: false,
  max_custom_leverage: "3",
  margin_mode: "isolated",
  harvest_ladder: [
    { trigger_net_pct: "1.5", close_ratio_pct: "50", move_sl_to_breakeven: true },
    { trigger_net_pct: "3.2", close_ratio_pct: "30", move_sl_to_breakeven: true },
  ],
};

interface DynamicHarvestCardProps {
  value: DynamicPositionConfigDto;
  onChange: (next: DynamicPositionConfigDto) => void;
  allocatedUsdt?: number;
  leverage?: number;
  entryPrice?: number;
  tradingMode?: string;
  compact?: boolean;
}

const HARVEST_MODE_META = [
  {
    key: "steady_harvest" as const,
    title: "稳健落袋型",
    badge: "先拿到手",
    icon: ShieldCheck,
    desc: "净赚 1.5% 先平 50% 落袋，剩余仓位止损立刻上移真实保本价，再跟踪回撤跑路",
  },
  {
    key: "pulse_adaptive" as const,
    title: "脉冲自适应型",
    badge: "假突破就跑 · 真趋势拿住",
    icon: Zap,
    desc: "急拉缩量/盘口卖压骤增识别为脉冲诱多并秒收；放量突破真趋势自动放宽追踪让利润奔跑",
  },
  {
    key: "trend_hold" as const,
    title: "趋势拿住型",
    badge: "宽追踪跑大波段",
    icon: TrendingUp,
    desc: "扣费覆盖保本后不急于拆仓，采用 1.8x 宽移动追踪保护，专注捕捉完整单边趋势",
  },
];

export function DynamicHarvestCard({
  value,
  onChange,
  allocatedUsdt = 500,
  leverage = 2,
  entryPrice = 65000,
  tradingMode = "steady",
  compact = false,
}: DynamicHarvestCardProps): ReactElement {
  const modeCeiling =
    tradingMode === "conservative"
      ? 1
      : tradingMode === "steady" || tradingMode === "ai_managed" || tradingMode === "custom"
        ? 3
        : tradingMode === "balanced"
          ? 5
          : tradingMode === "aggressive"
            ? 10
            : 20;

  // 本地高精度近似预览（用于即时拖动交互显示，提交服务端时统一由 FeeAwareNetPnlCalculator Decimal 核算）
  const preview = useMemo(() => {
    const entryBps = Number(value.entry_fee_bps ?? 5);
    const exitBps = Number(value.exit_fee_bps ?? 5);
    const slipBps = Number(value.estimated_slippage_bps ?? 3);
    const bufPct = Number(value.breakeven_buffer_pct ?? 0.05);
    const roundtripCostPct = (entryBps + exitBps + slipBps) / 100; // e.g. 13 bps -> 0.13%
    const trueBreakevenMovePct = roundtripCostPct + bufPct; // e.g. 0.18%
    const firstRung = value.harvest_ladder?.[0] ?? { trigger_net_pct: "1.5", close_ratio_pct: "50" };
    const trigNetPct = Number(firstRung.trigger_net_pct || 1.5);
    const closeRatioPct = Number(firstRung.close_ratio_pct || 50);
    const estCostUsdt = allocatedUsdt * Math.max(1, leverage) * (roundtripCostPct / 100);
    const estNetHarvestUsdt = allocatedUsdt * (trigNetPct / 100) * (closeRatioPct / 100);
    const trailPct =
      value.harvest_mode === "trend_hold"
        ? Number(value.trailing_drawdown_pct ?? 1.2) * 1.8
        : Number(value.trailing_drawdown_pct ?? 1.2);

    const trueBePx = entryPrice > 0 ? entryPrice * (1 + trueBreakevenMovePct / 100) : 0;
    return {
      roundtripCostPct: roundtripCostPct.toFixed(2),
      trueBreakevenMovePct: trueBreakevenMovePct.toFixed(2),
      trueBePx: trueBePx.toFixed(2),
      trigNetPct: trigNetPct.toFixed(1),
      closeRatioPct: closeRatioPct.toFixed(0),
      estCostUsdt: estCostUsdt.toFixed(2),
      estNetHarvestUsdt: estNetHarvestUsdt.toFixed(2),
      trailPct: trailPct.toFixed(2),
    };
  }, [allocatedUsdt, entryPrice, leverage, value]);

  const patch = (partial: Partial<DynamicPositionConfigDto>): void => {
    onChange({ ...value, ...partial });
  };

  return (
    <div
      data-testid="dynamic-harvest-card"
      className="space-y-3.5 rounded-2xl border border-[#00E5FF]/35 bg-[#00E5FF]/[0.04] p-4 text-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-1.5 font-bold text-[var(--lynx-text)]">
            <Sparkles className="h-4 w-4 text-[#00E5FF]" />
            <span>智能收割与动态仓位引擎</span>
            <Badge variant={value.enabled ? "profit" : "default"}>
              {value.enabled ? "已开启守护" : "未启用"}
            </Badge>
          </div>
          <p className="mt-0.5 text-[11px] text-[var(--lynx-text-muted)]">
            按「真实扣费净盈亏」计算保本价与止盈梯次，严禁亏损死扛摊平及浮亏加杠杆。
          </p>
        </div>

        <label className="inline-flex min-h-[38px] cursor-pointer items-center gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-1.5">
          <input
            type="checkbox"
            checked={value.enabled}
            onChange={(e) => {
              patch({ enabled: e.target.checked });
            }}
          />
          <span className="font-semibold text-[var(--lynx-text)]">启用智能收割</span>
        </label>
      </div>

      {value.enabled ? (
        <>
          {/* 三档模式选择 */}
          <div className={`grid gap-2 ${compact ? "sm:grid-cols-3" : "md:grid-cols-3"}`}>
            {HARVEST_MODE_META.map((item) => {
              const Icon = item.icon;
              const active = value.harvest_mode === item.key;
              return (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => {
                    patch({ harvest_mode: item.key });
                  }}
                  className={`flex flex-col justify-between rounded-xl border p-3 text-left transition ${
                    active
                      ? "border-[#00E5FF] bg-[#00E5FF]/15 text-[var(--lynx-text)]"
                      : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/70 text-[var(--lynx-text-muted)] hover:border-[#00E5FF]/50"
                  }`}
                >
                  <div>
                    <div className="flex items-center justify-between gap-1">
                      <span className="inline-flex items-center gap-1 font-bold text-[var(--lynx-text)]">
                        <Icon className="h-3.5 w-3.5 text-[#00E5FF]" />
                        {item.title}
                      </span>
                    </div>
                    <div className="mt-1 text-[10px] font-semibold text-[#16C784]">{item.badge}</div>
                    <p className="mt-1.5 text-[11px] leading-relaxed">{item.desc}</p>
                  </div>
                </button>
              );
            })}
          </div>

          {/* 扣费净利与落袋图形化预览 */}
          <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/80 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <TermTooltip term="扣费净盈亏">
                <span className="font-bold text-[var(--lynx-text)]">
                  📊 扣费净利与保本线实测预演（当前 {allocatedUsdt}U · {leverage}x）
                </span>
              </TermTooltip>
              <span className="lynx-mono-num text-[var(--lynx-text-muted)]">
                双边费用+滑点约 {preview.roundtripCostPct}%（约 {preview.estCostUsdt} U）
              </span>
            </div>

            <div className="grid gap-2 text-[11px] sm:grid-cols-3">
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2">
                <div className="text-[var(--lynx-text-muted)]">真实保本保护线</div>
                <div className="lynx-mono-num mt-0.5 font-bold text-amber-400">
                  +{preview.trueBreakevenMovePct}%
                  {Number(preview.trueBePx) > 0 ? ` (${preview.trueBePx})` : ""}
                </div>
                <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
                  低于此涨幅均拦截「伪盈利止盈」
                </div>
              </div>
              <div className="rounded-lg border border-[#16C784]/35 bg-[#16C784]/10 p-2">
                <div className="text-[var(--lynx-text-muted)]">第 1 档分批落袋</div>
                <div className="lynx-mono-num mt-0.5 font-bold text-[#16C784]">
                  净赚 +{preview.trigNetPct}% 平 {preview.closeRatioPct}%
                </div>
                <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
                  锁定净利 ≈ +{preview.estNetHarvestUsdt} U，余仓止损移至保本
                </div>
              </div>
              <div className="rounded-lg border border-[#00E5FF]/35 bg-[#00E5FF]/10 p-2">
                <div className="text-[var(--lynx-text-muted)]">最高净利追踪回撤</div>
                <div className="lynx-mono-num mt-0.5 font-bold text-[#00E5FF]">
                  回撤 {preview.trailPct}% 自动全平
                </div>
                <div className="mt-0.5 text-[10px] text-[var(--lynx-text-muted)]">
                  {value.harvest_mode === "pulse_adaptive"
                    ? `脉冲识别净赚≥${String(value.pulse_min_net_harvest_pct ?? 0.35)}%即快收`
                    : "自动保护已浮盈利润不吐回"}
                </div>
              </div>
            </div>
          </div>

          {/* 细项调节与安全开关 */}
          <div className="grid gap-2 sm:grid-cols-3">
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--lynx-text-muted)]">第1档触发净利 %</span>
              <input
                type="number"
                step="0.2"
                min="0.3"
                value={String(value.harvest_ladder?.[0]?.trigger_net_pct ?? "1.5")}
                onChange={(e) => {
                  const cur = [...(value.harvest_ladder ?? [])];
                  cur[0] = {
                    trigger_net_pct: e.target.value,
                    close_ratio_pct: cur[0]?.close_ratio_pct ?? "50",
                    move_sl_to_breakeven: true,
                  };
                  patch({ harvest_ladder: cur });
                }}
                className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[var(--lynx-text)]"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--lynx-text-muted)]">追踪回撤止盈 %</span>
              <input
                type="number"
                step="0.1"
                min="0.2"
                value={String(value.trailing_drawdown_pct ?? "1.2")}
                onChange={(e) => {
                  patch({ trailing_drawdown_pct: e.target.value });
                }}
                className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[var(--lynx-text)]"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--lynx-text-muted)]">横盘/负费率衰减撤退 (h)</span>
              <input
                type="number"
                step="2"
                min="1"
                value={String(value.max_sideways_hours ?? "18")}
                onChange={(e) => {
                  patch({ max_sideways_hours: e.target.value });
                }}
                className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[var(--lynx-text)]"
              />
            </label>
          </div>

          <div className="grid gap-2 text-[11px] sm:grid-cols-2">
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2">
              <input
                type="checkbox"
                checked={value.atr_derisk_enabled ?? true}
                onChange={(e) => {
                  patch({ atr_derisk_enabled: e.target.checked, drawdown_derisk_enabled: e.target.checked });
                }}
              />
              <span>波动飙升 / 回撤阶梯自动减仓（保护本金）</span>
            </label>
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2">
              <input
                type="checkbox"
                checked={value.pyramid_enabled ?? false}
                onChange={(e) => {
                  patch({ pyramid_enabled: e.target.checked });
                }}
              />
              <span>仅在推至真实保本后允许递减浮盈滚仓（严禁亏损补仓）</span>
            </label>
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-2">
              <input
                type="checkbox"
                checked={value.auto_deleverage_enabled ?? true}
                onChange={(e) => {
                  patch({ auto_deleverage_enabled: e.target.checked });
                }}
              />
              <span>波动加剧或连亏时自动降杠杆（默认开启）</span>
            </label>
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 p-2">
              <input
                type="checkbox"
                checked={value.auto_increase_leverage_enabled ?? false}
                onChange={(e) => {
                  patch({
                    auto_increase_leverage_enabled: e.target.checked,
                    max_custom_leverage: String(modeCeiling),
                  });
                }}
              />
              <span>
                允许低波强趋势下安全升杠杆（上限 {modeCeiling}x，浮亏/刚止损严禁触发）
              </span>
            </label>
          </div>
        </>
      ) : null}
    </div>
  );
}
