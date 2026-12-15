"use client";

import { Badge, Button, asStr } from "@alphalynx/ui";
import { Radar, Trash2 } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";
import { radarFilterConfigSchema } from "../../lib/adminData";

/**
 * 1.1 雷达管理页：质量过滤阈值、评分权重、币种黑名单、历史信号表现统计与套餐可见范围。
 */
export default function AdminRadarPage(): ReactElement {
  const { executeAuditedAction, apiClient, isAuthenticated } = useAdminContext();

  const [minVolume, setMinVolume] = useState("2000000");
  const [maxSpread, setMaxSpread] = useState("25");
  const [minDepth, setMinDepth] = useState("25000");
  const [minDays, setMinDays] = useState("14");
  const [maxSpikePct, setMaxSpikePct] = useState("12");
  const [filterErr, setFilterErr] = useState<string | null>(null);

  const [weights, setWeights] = useState({
    volumeSpike: 20,
    momentum: 25,
    fundingArb: 10,
    oiDelta: 15,
    bookImbalance: 10,
    volatility: 10,
    liquidation: 5,
    spreadBasis: 5,
  });

  const [blacklist, setBlacklist] = useState<string[]>(["LUNA/USDT", "FTT/USDT"]);
  const [newBlacklistSym, setNewBlacklistSym] = useState("");
  const [watchlist, setWatchlist] = useState<string[]>([]);
  const [newWatchSym, setNewWatchSym] = useState("");
  const [delisting, setDelisting] = useState<string[]>([]);
  const [newDelistSym, setNewDelistSym] = useState("");

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }
    void apiClient.adminGetRadarConfig().then((res) => {
      const q = res.data.quality_filter as Record<string, unknown> | undefined;
      if (q) {
        if (q.min_volume_24h_usdt !== undefined) setMinVolume(asStr(q.min_volume_24h_usdt, "2000000"));
        if (q.min_depth_2pct_usdt !== undefined) setMinDepth(asStr(q.min_depth_2pct_usdt, "25000"));
        if (q.min_listing_days !== undefined) setMinDays(asStr(q.min_listing_days, "14"));
        if (q.max_spike_5m_pct !== undefined) setMaxSpikePct(asStr(q.max_spike_5m_pct, "12"));
        if (Array.isArray(q.platform_blacklist)) {
          setBlacklist(q.platform_blacklist.map((s) => asStr(s)));
        }
        if (Array.isArray(q.watchlist_symbols)) {
          setWatchlist(q.watchlist_symbols.map((s) => asStr(s)));
        }
        if (Array.isArray(q.delisting_symbols)) {
          setDelisting(q.delisting_symbols.map((s) => asStr(s)));
        }
      }
      const w = res.data.scoring_weights as Record<string, string> | undefined;
      if (w) {
        setWeights({
          volumeSpike: Math.round(Number(w.volume_anomaly_weight ?? w.volume_surge_weight ?? 0.2) * 100),
          momentum: Math.round(Number(w.momentum_weight ?? 0.25) * 100),
          fundingArb: Math.round(Number(w.funding_arb_weight ?? 0.1) * 100),
          oiDelta: Math.round(Number(w.breakout_weight ?? 0.15) * 100),
          bookImbalance: Math.round(Number(w.orderbook_micro_weight ?? 0.1) * 100),
          volatility: Math.round(Number(w.volatility_weight ?? 0.1) * 100),
          liquidation: Math.round(Number(w.liquidation_anomaly_weight ?? 0.05) * 100),
          spreadBasis: Math.round(Number(w.spread_basis_weight ?? 0.05) * 100),
        });
      }
      const tv = res.data.tier_visibility as
        | { free_delay_min?: number; free_top_n?: number; pro_realtime?: boolean; elite_custom_filters?: boolean }
        | undefined;
      if (tv) {
        setTiers({
          freeDelayMin: String(tv.free_delay_min ?? 5),
          freeTopN: String(tv.free_top_n ?? 10),
          proRealtime: tv.pro_realtime !== false,
          eliteCustomFilters: tv.elite_custom_filters !== false,
        });
      }
    }).catch(() => undefined);
  }, [apiClient, isAuthenticated]);

  const [tiers, setTiers] = useState({
    freeDelayMin: "5",
    freeTopN: "10",
    proRealtime: true,
    eliteCustomFilters: true,
  });

  const saveQualityFilters = (): void => {
    const parsed = radarFilterConfigSchema.safeParse({
      minVolume24hUsd: minVolume,
      maxSpreadBps: maxSpread,
      minDepth2PctUsd: minDepth,
      minListingDays: minDays,
    });
    if (!parsed.success) {
      setFilterErr(parsed.error.issues[0]?.message ?? "过滤参数校验失败");
      return;
    }
    setFilterErr(null);
    executeAuditedAction({
      action: "radar.quality_filters.update",
      target: "global_radar_filters",
      before: {},
      after: parsed.data,
      onExecute: () => undefined,
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminUpdateRadarQualityFilter(
          {
            min_volume_24h_usdt: String(parsed.data.minVolume24hUsd),
            max_spread_pct: String(parsed.data.maxSpreadBps / 100),
            min_depth_2pct_usdt: String(parsed.data.minDepth2PctUsd),
            min_listing_days: parsed.data.minListingDays,
            max_spike_5m_pct: maxSpikePct || "12",
            watchlist_symbols: watchlist,
            delisting_symbols: delisting,
            platform_blacklist: blacklist,
          },
          totpCode
        );
      },
    });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <Radar className="h-6 w-6 text-[#00E5FF]" />
          <span>Lynx Radar 雷达管理</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          管理全市场质量过滤底线（未通过自动写入风控禁交易名单）、因子权重、黑名单与套餐可见策略
        </p>
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        {/* 质量过滤阈值 */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">质量过滤阈值配置</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">24h 最小成交额 (USD)</label>
              <input
                type="number"
                value={minVolume}
                onChange={(e) => {
                  setMinVolume(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最大允许价差 (bps)</label>
              <input
                type="number"
                value={maxSpread}
                onChange={(e) => {
                  setMaxSpread(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">±2% 最小盘口深度 (USD)</label>
              <input
                type="number"
                value={minDepth}
                onChange={(e) => {
                  setMinDepth(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">最小上线天数</label>
              <input
                type="number"
                value={minDays}
                onChange={(e) => {
                  setMinDays(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">5 分钟最大插针阈值 (%)</label>
              <input
                type="number"
                step="0.5"
                value={maxSpikePct}
                onChange={(e) => {
                  setMaxSpikePct(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
          </div>
          {filterErr ? <p className="text-[#EA3943]">{filterErr}</p> : null}
          <Button variant="primary" size="sm" onClick={saveQualityFilters}>
            保存过滤阈值 (2FA)
          </Button>
        </div>

        {/* 评分权重 */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold">综合评分权重分配</h2>
            <Badge variant="cyan">
              总权重{" "}
              {weights.volumeSpike +
                weights.momentum +
                weights.fundingArb +
                weights.oiDelta +
                weights.bookImbalance +
                weights.volatility +
                weights.liquidation +
                weights.spreadBasis}
              %
            </Badge>
          </div>
          {(
            [
              { key: "volumeSpike", label: "量能突增倍数" },
              { key: "momentum", label: "多周期动量" },
              { key: "fundingArb", label: "资金费套利年化" },
              { key: "oiDelta", label: "持仓量/突破率" },
              { key: "bookImbalance", label: "盘口失衡度" },
              { key: "volatility", label: "波动率健康度" },
              { key: "liquidation", label: "爆仓异动因子" },
              { key: "spreadBasis", label: "跨所基差因子" },
            ] as const
          ).map((item) => (
            <div key={item.key} className="flex items-center gap-3">
              <span className="w-28">{item.label}</span>
              <input
                type="range"
                min={0}
                max={50}
                value={weights[item.key]}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setWeights((prev) => ({ ...prev, [item.key]: val }));
                }}
                className="flex-1 accent-[#00E5FF]"
              />
              <span className="lynx-mono-num w-10 text-right">{weights[item.key]}%</span>
            </div>
          ))}
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              executeAuditedAction({
                action: "radar.weights.update",
                target: "scoring_weights",
                before: {},
                after: weights,
                onExecute: () => undefined,
                onExecuteAsync: async (totpCode) => {
                  await apiClient.adminUpdateRadarScoringWeights(
                    {
                      momentum_weight: String(weights.momentum / 100),
                      volume_surge_weight: String(weights.volumeSpike / 100),
                      funding_arb_weight: String(weights.fundingArb / 100),
                      breakout_weight: String(weights.oiDelta / 100),
                      orderbook_micro_weight: String(weights.bookImbalance / 100),
                      volatility_weight: String(weights.volatility / 100),
                      liquidation_anomaly_weight: String(weights.liquidation / 100),
                      spread_basis_weight: String(weights.spreadBasis / 100),
                    },
                    totpCode
                  );
                },
              });
            }}
          >
            发布新评分权重 (2FA)
          </Button>
        </div>
      </div>

      {/* 币种黑名单 + 套餐可见范围 */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">平台禁用币种黑名单（联动风控禁开仓）</h2>
          <div className="flex gap-2">
            <input
              type="text"
              value={newBlacklistSym}
              onChange={(e) => {
                setNewBlacklistSym(e.target.value);
              }}
              placeholder="例如 MEMEX/USDT"
              className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                const sym = newBlacklistSym.trim().toUpperCase();
                if (!sym) {
                  return;
                }
                executeAuditedAction({
                  action: "radar.blacklist.add",
                  target: sym,
                  before: { blacklisted: false },
                  after: { blacklisted: true },
                  onExecute: () => {
                    setBlacklist((prev) => (prev.includes(sym) ? prev : [...prev, sym]));
                    setNewBlacklistSym("");
                  },
                  onExecuteAsync: async (totpCode) => {
                    const nextList = blacklist.includes(sym) ? blacklist : [...blacklist, sym];
                    await apiClient.adminUpdateRadarQualityFilter(
                      {
                        min_volume_24h_usdt: minVolume,
                        max_spread_pct: String(Number(maxSpread) / 100),
                        min_depth_2pct_usdt: minDepth,
                        min_listing_days: Number(minDays),
                        platform_blacklist: nextList,
                      },
                      totpCode
                    );
                  },
                });
              }}
            >
              加入黑名单 (2FA)
            </Button>
          </div>
          <div className="flex flex-wrap gap-2">
            {blacklist.map((sym) => (
              <span
                key={sym}
                className="lynx-mono-num inline-flex items-center gap-1.5 rounded-lg border border-[#EA3943]/40 bg-[#EA3943]/10 px-2.5 py-1 text-[#EA3943]"
              >
                <span>{sym}</span>
                <button
                  type="button"
                  onClick={() => {
                    executeAuditedAction({
                      action: "radar.blacklist.remove",
                      target: sym,
                      before: { blacklisted: true },
                      after: { blacklisted: false },
                      onExecute: () => {
                        setBlacklist((prev) => prev.filter((item) => item !== sym));
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdateRadarQualityFilter(
                          {
                            min_volume_24h_usdt: minVolume,
                            max_spread_pct: String(Number(maxSpread) / 100),
                            min_depth_2pct_usdt: minDepth,
                            min_listing_days: Number(minDays),
                            platform_blacklist: blacklist.filter((item) => item !== sym),
                          },
                          totpCode
                        );
                      },
                    });
                  }}
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </span>
            ))}
          </div>
        </div>

        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">套餐可见范围配置</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">Free 延迟分钟数</label>
              <input
                type="number"
                value={tiers.freeDelayMin}
                onChange={(e) => {
                  setTiers((prev) => ({ ...prev, freeDelayMin: e.target.value }));
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">Free 最多展示条数</label>
              <input
                type="number"
                value={tiers.freeTopN}
                onChange={(e) => {
                  setTiers((prev) => ({ ...prev, freeTopN: e.target.value }));
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
          </div>
          <p className="text-[11px] text-[var(--lynx-text-muted)]">
            Pro 解锁全量实时流；Elite 解锁自定义筛选器与动态币池。
          </p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              executeAuditedAction({
                action: "radar.tier_visibility.update",
                target: "tier_visibility",
                before: {},
                after: tiers,
                onExecute: () => undefined,
                onExecuteAsync: async (totpCode) => {
                  await apiClient.adminUpdateRadarTierVisibility(
                    {
                      free_delay_min: Number(tiers.freeDelayMin) || 5,
                      free_top_n: Number(tiers.freeTopN) || 10,
                      pro_realtime: tiers.proRealtime,
                      elite_custom_filters: tiers.eliteCustomFilters,
                    },
                    totpCode
                  );
                },
              });
            }}
          >
            保存套餐可见范围
          </Button>
        </div>
      </div>

      {/* 观察列表与下架预警列表 */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">重点观察币种列表 (Watchlist)</h2>
          <div className="flex gap-2">
            <input
              type="text"
              value={newWatchSym}
              onChange={(e) => {
                setNewWatchSym(e.target.value);
              }}
              placeholder="例如 SUI/USDT"
              className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                const sym = newWatchSym.trim().toUpperCase();
                if (!sym) return;
                const nextList = watchlist.includes(sym) ? watchlist : [...watchlist, sym];
                executeAuditedAction({
                  action: "radar.watchlist.add",
                  target: sym,
                  before: {},
                  after: { watchlist: nextList },
                  onExecute: () => {
                    setWatchlist(nextList);
                    setNewWatchSym("");
                  },
                  onExecuteAsync: async (totpCode) => {
                    await apiClient.adminUpdateRadarQualityFilter(
                      {
                        min_volume_24h_usdt: minVolume,
                        max_spread_pct: String(Number(maxSpread) / 100),
                        min_depth_2pct_usdt: minDepth,
                        min_listing_days: Number(minDays),
                        max_spike_5m_pct: maxSpikePct,
                        watchlist_symbols: nextList,
                        delisting_symbols: delisting,
                        platform_blacklist: blacklist,
                      },
                      totpCode
                    );
                  },
                });
              }}
            >
              加入观察
            </Button>
          </div>
          <div className="flex flex-wrap gap-2">
            {watchlist.map((sym) => (
              <span
                key={sym}
                className="lynx-mono-num inline-flex items-center gap-1.5 rounded-lg border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-2.5 py-1 text-[#00E5FF]"
              >
                <span>{sym}</span>
                <button
                  type="button"
                  onClick={() => {
                    const nextList = watchlist.filter((x) => x !== sym);
                    executeAuditedAction({
                      action: "radar.watchlist.remove",
                      target: sym,
                      before: {},
                      after: { watchlist: nextList },
                      onExecute: () => {
                        setWatchlist(nextList);
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdateRadarQualityFilter(
                          {
                            min_volume_24h_usdt: minVolume,
                            max_spread_pct: String(Number(maxSpread) / 100),
                            min_depth_2pct_usdt: minDepth,
                            min_listing_days: Number(minDays),
                            max_spike_5m_pct: maxSpikePct,
                            watchlist_symbols: nextList,
                            delisting_symbols: delisting,
                            platform_blacklist: blacklist,
                          },
                          totpCode
                        );
                      },
                    });
                  }}
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </span>
            ))}
          </div>
        </div>

        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">即将下架预警币种 (Delisting Watch)</h2>
          <div className="flex gap-2">
            <input
              type="text"
              value={newDelistSym}
              onChange={(e) => {
                setNewDelistSym(e.target.value);
              }}
              placeholder="例如 OMG/USDT"
              className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                const sym = newDelistSym.trim().toUpperCase();
                if (!sym) return;
                const nextList = delisting.includes(sym) ? delisting : [...delisting, sym];
                executeAuditedAction({
                  action: "radar.delisting.add",
                  target: sym,
                  before: {},
                  after: { delisting: nextList },
                  onExecute: () => {
                    setDelisting(nextList);
                    setNewDelistSym("");
                  },
                  onExecuteAsync: async (totpCode) => {
                    await apiClient.adminUpdateRadarQualityFilter(
                      {
                        min_volume_24h_usdt: minVolume,
                        max_spread_pct: String(Number(maxSpread) / 100),
                        min_depth_2pct_usdt: minDepth,
                        min_listing_days: Number(minDays),
                        max_spike_5m_pct: maxSpikePct,
                        watchlist_symbols: watchlist,
                        delisting_symbols: nextList,
                        platform_blacklist: blacklist,
                      },
                      totpCode
                    );
                  },
                });
              }}
            >
              标记下架风险
            </Button>
          </div>
          <div className="flex flex-wrap gap-2">
            {delisting.map((sym) => (
              <span
                key={sym}
                className="lynx-mono-num inline-flex items-center gap-1.5 rounded-lg border border-amber-400/40 bg-amber-400/10 px-2.5 py-1 text-amber-300"
              >
                <span>{sym}</span>
                <button
                  type="button"
                  onClick={() => {
                    const nextList = delisting.filter((x) => x !== sym);
                    executeAuditedAction({
                      action: "radar.delisting.remove",
                      target: sym,
                      before: {},
                      after: { delisting: nextList },
                      onExecute: () => {
                        setDelisting(nextList);
                      },
                      onExecuteAsync: async (totpCode) => {
                        await apiClient.adminUpdateRadarQualityFilter(
                          {
                            min_volume_24h_usdt: minVolume,
                            max_spread_pct: String(Number(maxSpread) / 100),
                            min_depth_2pct_usdt: minDepth,
                            min_listing_days: Number(minDays),
                            max_spike_5m_pct: maxSpikePct,
                            watchlist_symbols: watchlist,
                            delisting_symbols: nextList,
                            platform_blacklist: blacklist,
                          },
                          totpCode
                        );
                      },
                    });
                  }}
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </span>
            ))}
          </div>
        </div>
      </div>

      {/* 各类信号历史表现统计 */}
      <div className="lynx-glass overflow-x-auto rounded-2xl p-5 text-xs">
        <h2 className="mb-3 text-sm font-bold">各类机会信号历史表现统计（1h / 4h / 24h）</h2>
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
              <th className="py-2">机会类型</th>
              <th className="py-2 text-right">触发样本数</th>
              <th className="py-2 text-right">1h 胜率 / 均值</th>
              <th className="py-2 text-right">4h 胜率 / 均值</th>
              <th className="py-2 text-right">24h 胜率 / 均值</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--lynx-glass-border)]">
            {[
              { type: "trend_breakout", n: 412, h1: "58% / +0.8%", h4: "61% / +2.1%", h24: "63% / +4.5%" },
              { type: "funding_arb", n: 290, h1: "88% / +0.02%", h4: "91% / +0.05%", h24: "93% / +0.11%" },
              { type: "oversold_bounce", n: 185, h1: "54% / +0.6%", h4: "59% / +1.7%", h24: "60% / +3.2%" },
            ].map((row) => (
              <tr key={row.type}>
                <td className="lynx-mono-num py-2 font-bold text-[#00E5FF]">{row.type}</td>
                <td className="lynx-mono-num py-2 text-right">{row.n}</td>
                <td className="lynx-mono-num py-2 text-right text-[#16C784]">{row.h1}</td>
                <td className="lynx-mono-num py-2 text-right text-[#16C784]">{row.h4}</td>
                <td className="lynx-mono-num py-2 text-right text-[#16C784]">{row.h24}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
