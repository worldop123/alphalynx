"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  Skeleton,
  asStr,
  useLynxToast,
} from "@alphalynx/ui";
import { AlertTriangle, Play, Sparkles } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { MESSAGES } from "../../../i18n/messages";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function TemplatesAndPlaybooksPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const locale = useAppStore((s) => s.locale);
  const { toast } = useLynxToast();
  const msg = MESSAGES[locale];

  const [loading, setLoading] = useState(true);
  const [playbooks, setPlaybooks] = useState<Record<string, unknown>[]>([]);
  const [templates, setTemplates] = useState<Record<string, unknown>[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [capitalTierFilter, setCapitalTierFilter] = useState("");
  const [earnTierFilter, setEarnTierFilter] = useState("");
  const [userCapital, setUserCapital] = useState("500");
  const [adaptedPreview, setAdaptedPreview] = useState<Record<string, unknown> | null>(null);

  const loadTemplates = useCallback(async () => {
    setLoading(true);
    try {
      const [pbRes, tplRes] = await Promise.all([
        apiClient.listMarketPlaybooks(),
        apiClient.listTemplateCatalog({
          ...(capitalTierFilter ? { capital_tier: capitalTierFilter } : {}),
          ...(earnTierFilter ? { earn_tier: earnTierFilter } : {}),
        }),
      ]);
      setPlaybooks(Array.isArray(pbRes.data) ? pbRes.data : []);
      setTemplates(Array.isArray(tplRes.data.items) ? tplRes.data.items : []);
      setTotalCount(tplRes.data.total);
    } catch (err) {
      toast({
        variant: "error",
        title: "加载模板库与剧本失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setLoading(false);
    }
  }, [apiClient, capitalTierFilter, earnTierFilter, toast]);

  useEffect(() => {
    void loadTemplates();
  }, [loadTemplates]);

  const handleAdaptTemplate = async (templateId: string): Promise<void> => {
    try {
      const res = await apiClient.adaptCatalogTemplate(templateId, {
        available_capital_usdt: userCapital || "500",
      });
      setAdaptedPreview(res.data);
      toast({ variant: "success", title: "已完成资金规模安全适配校验" });
    } catch (err) {
      toast({
        variant: "error",
        title: "适配失败",
        description: err instanceof Error ? err.message : "请检查金额",
      });
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold tracking-tight">{msg.templatesTitle}</h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            共收录 {totalCount} 份分资金档验证模板（历史表现与影子实证均不代表未来收益；每周自动检查衰退风险）。
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <span>可用试算资金(USDT):</span>
          <input
            type="number"
            value={userCapital}
            onChange={(e) => {
              setUserCapital(e.target.value);
            }}
            className="lynx-mono-num w-24 rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5"
          />
        </div>
      </div>

      {/* 6 大市场情景剧本 */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <Sparkles className="h-4 w-4 text-[#00E5FF]" />
            {msg.playbooksTitle}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {loading ? (
            <Skeleton className="h-32 w-full" />
          ) : (
            <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
              {playbooks.map((pb) => {
                const code = asStr(pb.code);
                return (
                  <div key={code} className="rounded-xl border border-white/10 bg-black/25 p-4 text-xs space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="font-bold">{asStr(pb.name_zh)}</span>
                      <Badge variant="purple">{asStr(pb.recommended_scheme)}</Badge>
                    </div>
                    <p className="text-[var(--lynx-text-muted)]">{asStr(pb.subtitle_zh)}</p>
                    <p className="text-[11px] text-amber-300/90">风险来源：{asStr(pb.risk_warning_zh)}</p>
                    <div className="flex justify-end pt-1">
                      <Link href={`/bots/create?playbook=${encodeURIComponent(code)}`}>
                        <Button size="sm" variant="outline">
                          <Play className="mr-1 h-3 w-3" />
                          按剧本建机器人
                        </Button>
                      </Link>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {adaptedPreview ? (
        <Card className="border-[#00E5FF]/40 bg-[#00E5FF]/5">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm text-[#00E5FF]">小资金智能降级与适配结果</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1 text-xs">
            <div>推荐格数 / 参数调整：{JSON.stringify(adaptedPreview.adjusted_params ?? {})}</div>
            {adaptedPreview.warning ? (
              <div className="flex items-center gap-1.5 text-amber-300">
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>{asStr(adaptedPreview.warning)}</span>
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}

      {/* 模板列表与筛选 */}
      <Card>
        <CardHeader className="flex flex-wrap items-center justify-between gap-3">
          <CardTitle className="text-sm">多资金档官方实证模板（按资金规模与风险方案筛选）</CardTitle>
          <div className="flex flex-wrap gap-2 text-xs">
            <select
              value={capitalTierFilter}
              onChange={(e) => {
                setCapitalTierFilter(e.target.value);
              }}
              className="rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5"
            >
              <option value="">全部资金档</option>
              <option value="100U">100U 档</option>
              <option value="500U">500U 档</option>
              <option value="2000U">2,000U 档</option>
              <option value="10000U">10,000U 档</option>
              <option value="50000U">50,000U 档</option>
            </select>
            <select
              value={earnTierFilter}
              onChange={(e) => {
                setEarnTierFilter(e.target.value);
              }}
              className="rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5"
            >
              <option value="">全部方案等级</option>
              <option value="l0_fixed_yield">L0 零杠杆固收</option>
              <option value="l05_stable_carry">L0.5 稳定现金流</option>
              <option value="l1_earn_grid">L1 生息网格定投</option>
              <option value="l2_all_weather">L2 全天候平衡</option>
              <option value="l3_hunter_swing">L3 猎手波段</option>
              <option value="l4_rocket_option_lotto">L4 火箭挑战</option>
              <option value="s1_barbell_dual">S1 杠铃双引擎</option>
              <option value="s2_autopilot">S2 AI 全托管</option>
            </select>
          </div>
        </CardHeader>
        <CardContent>
          {loading ? (
            <Skeleton className="h-44 w-full" />
          ) : templates.length === 0 ? (
            <EmptyState title="当前筛选条件下暂无模板" description="请切换资金档或方案等级查看全部 260+ 模板" />
          ) : (
            <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
              {templates.slice(0, 36).map((tpl) => {
                const tid = asStr(tpl.template_id);
                const status = asStr(tpl.evidence_status, "shadow_verified");
                const isDecay = status.includes("decay") || status.includes("demoted");
                return (
                  <div key={tid} className="rounded-xl border border-white/10 bg-black/25 p-3.5 text-xs space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold">{asStr(tpl.title_zh)}</span>
                      <Badge variant={isDecay ? "loss" : "profit"}>
                        {isDecay ? "衰退降权" : "实证追踪"}
                      </Badge>
                    </div>
                    <div className="flex flex-wrap gap-1.5 text-[11px] text-[var(--lynx-text-muted)]">
                      <span>策略: {asStr(tpl.strategy_key)}</span>
                      <span>· 标的: {asStr(tpl.symbol)}</span>
                      <span>· 资金档: {asStr(tpl.capital_tier)}</span>
                    </div>
                    <div className="flex items-center justify-between border-t border-white/10 pt-2">
                      <Button size="sm" variant="outline" onClick={() => void handleAdaptTemplate(tid)}>
                        按 {userCapital}U 智能试算
                      </Button>
                      <Link
                        href={`/bots/create?strategy=${encodeURIComponent(asStr(tpl.strategy_key))}&symbol=${encodeURIComponent(asStr(tpl.symbol))}`}
                      >
                        <Button size="sm" variant="primary">
                          一键部署模拟盘
                        </Button>
                      </Link>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
