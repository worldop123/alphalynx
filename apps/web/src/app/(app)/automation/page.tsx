"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, EmptyState, asNum, asStr, useLynxToast } from "@alphalynx/ui";
import { resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import { CalendarClock, Cpu, Play } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

const PRESET_TEMPLATES = [
  {
    code: "btc_drop_pause_longs",
    name: "BTC 跌破 88,000 时暂停所有做多机器人",
    logic: "OR",
    metric: "price",
    cmp: "<",
    value: "88000",
    action: "pause_long_bots",
    cooldown: 600,
  },
  {
    code: "fomc_pre_30m_steady_mode",
    name: "FOMC 前 30 分钟所有机器人降为稳健模式",
    logic: "AND",
    metric: "macro_countdown_min",
    cmp: "<=",
    value: "30",
    action: "switch_trading_mode",
    cooldown: 3600,
  },
  {
    code: "account_dd_reduce_positions",
    name: "账户总回撤超过 8% 自动减仓 50% (经风控)",
    logic: "AND",
    metric: "drawdown_pct",
    cmp: ">=",
    value: "8.0",
    action: "reduce_position",
    cooldown: 1800,
  },
];

export default function AutomationEnginePage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);

  const [ruleName, setRuleName] = useState("FOMC 前 30 分钟自动降为稳健模式");
  const [logicOp, setLogicOp] = useState<"AND" | "OR">("AND");
  const [metric, setMetric] = useState("macro_countdown_min");
  const [cmpOp, setCmpOp] = useState("<=");
  const [threshold, setThreshold] = useState("30");
  const [actionType, setActionType] = useState("switch_trading_mode");
  const [cooldown, setCooldown] = useState("1800");
  const [rules, setRules] = useState<typeof PRESET_TEMPLATES>([]);
  const [logs, setLogs] = useState<Array<{ id: string; text: string; ts: string }>>([]);
  const [macroStats, setMacroStats] = useState<
    Array<{ event_code: string; asset_symbol: string; window_label: string; avg_abs_move_pct: string; up_probability_pct: string }>
  >([]);
  const [macroHeadlines, setMacroHeadlines] = useState<Array<{ title: string; source: string; category: string }>>([]);

  useEffect(() => {
    void Promise.allSettled([
      fetch(`${resolveRuntimeApiOrigin()}/api/v1/datahub/macro-impacts`, { cache: "no-store" }).then((r) =>
        r.ok ? r.json() : null
      ),
      apiClient.getDatahubNews(4),
    ]).then(([mRes, nRes]) => {
      if (mRes.status === "fulfilled" && Array.isArray(mRes.value?.data)) {
        setMacroStats(mRes.value.data.slice(0, 6));
      }
      const newsItems = (nRes.status === "fulfilled" ? (nRes.value.data as { items?: Array<Record<string, unknown>> } | undefined)?.items : undefined);
      if (Array.isArray(newsItems)) {
        setMacroHeadlines(
          newsItems.slice(0, 4).map((it) => ({
            title: asStr(it.title),
            source: asStr(it.source),
            category: asStr(it.category),
          }))
        );
      }
    });
  }, [apiClient]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.listAutomationRules(),
      apiClient.listAutomationLogs(),
    ]).then(([rRes, lRes]) => {
      if (rRes.status === "fulfilled" && Array.isArray(rRes.value.data)) {
        setRules(
          rRes.value.data.map((r) => ({
            code: asStr(r.id),
            name: asStr(r.name),
            logic: "AND",
            metric: "custom",
            cmp: "<=",
            value: "-",
            action: asStr(r.action_type, "notify"),
            cooldown: asNum(r.cooldown_seconds, 300),
          }))
        );
      }
      if (lRes.status === "fulfilled" && Array.isArray(lRes.value.data) && lRes.value.data.length > 0) {
        setLogs(
          lRes.value.data.map((l) => ({
            id: asStr(l.id),
            text: `${asStr(l.rule_name ?? l.rule_id)} -> ${asStr(l.status)}`,
            ts: asStr(l.triggered_at ?? l.created_at),
          }))
        );
      }
    });
  }, [accessToken, apiClient]);

  const handleSaveRule = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.createAutomationRule({
          name: ruleName,
          condition_tree: {
            op: logicOp,
            rules: [{ metric, cmp: cmpOp, value: threshold, event_code: "FOMC" }],
          },
          action_type: actionType,
          action_params: { target_mode: "steady" },
          cooldown_seconds: Number(cooldown || 300),
        });
        const created = res.data;
        setRules((prev) => [
          {
            code: asStr(created.id, `custom-${String(Date.now())}`),
            name: ruleName,
            logic: logicOp,
            metric,
            cmp: cmpOp,
            value: threshold,
            action: actionType,
            cooldown: Number(cooldown || 300),
          },
          ...prev,
        ]);
      } catch (err) {
        toast({
          title: "保存自动化规则失败",
          description: err instanceof Error ? err.message : "请重试",
          variant: "error",
        });
        return;
      }
    } else {
      const item = {
        code: `custom-${String(Date.now())}`,
        name: ruleName,
        logic: logicOp,
        metric,
        cmp: cmpOp,
        value: threshold,
        action: actionType,
        cooldown: Number(cooldown || 300),
      };
      setRules((prev) => [item, ...prev]);
    }
    setLogs((prev) => [
      { id: `l-${String(Date.now())}`, text: `创建规则「${ruleName}」成功，监听实时事件流`, ts: "刚刚" },
      ...prev,
    ]);
    toast({ title: "自动化规则已保存并激活", variant: "success" });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-slate-100">IF → THEN 条件自动化引擎与宏观日历</h1>
        <p className="text-xs text-slate-400">
          支持价格/指标/资金费/雷达分/回撤/宏观事件倒计时/Cron 组合条件，涉及交易动作强制经过 LynxShield 核准。
        </p>
      </div>

      {/* 模板库 */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {PRESET_TEMPLATES.map((tpl) => (
          <Card key={tpl.code}>
            <CardContent className="space-y-2 pt-4 text-xs">
              <Badge variant="info">推荐模板</Badge>
              <div className="font-semibold text-slate-100">{tpl.name}</div>
              <div className="font-mono text-slate-400">
                IF ({tpl.logic}) {tpl.metric} {tpl.cmp} {tpl.value} → THEN {tpl.action}
              </div>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  setRuleName(tpl.name);
                  setLogicOp(tpl.logic as "AND" | "OR");
                  setMetric(tpl.metric);
                  setCmpOp(tpl.cmp);
                  setThreshold(tpl.value);
                  setActionType(tpl.action);
                  setCooldown(String(tpl.cooldown));
                  toast({ title: "已载入模板到可视化编辑器", variant: "info" });
                }}
              >
                一键应用模板
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* 可视化规则编辑器 */}
        <Card className="lg:col-span-6">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <Cpu className="h-4 w-4 text-[#00E5FF]" /> 可视化 IF → THEN 编辑器
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="text-slate-400">规则名称</span>
              <input
                value={ruleName}
                onChange={(e) => {
                  setRuleName(e.target.value);
                }}
                className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
              />
            </label>
            <div className="grid grid-cols-4 gap-2">
              <select
                value={logicOp}
                onChange={(e) => {
                  setLogicOp(e.target.value as "AND" | "OR");
                }}
                className="rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2"
              >
                <option value="AND">且 (AND)</option>
                <option value="OR">或 (OR)</option>
              </select>
              <select
                value={metric}
                onChange={(e) => {
                  setMetric(e.target.value);
                }}
                className="rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2"
              >
                <option value="price">最新价格</option>
                <option value="change_pct">涨跌幅%</option>
                <option value="funding_rate">资金费率</option>
                <option value="radar_score">雷达评分</option>
                <option value="drawdown_pct">账户回撤%</option>
                <option value="macro_countdown_min">宏观倒计时(分)</option>
              </select>
              <select
                value={cmpOp}
                onChange={(e) => {
                  setCmpOp(e.target.value);
                }}
                className="rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2 font-mono"
              >
                <option value="<=">&lt;=</option>
                <option value=">=">&gt;=</option>
                <option value="<">&lt;</option>
                <option value=">">&gt;</option>
              </select>
              <input
                value={threshold}
                onChange={(e) => {
                  setThreshold(e.target.value);
                }}
                className="rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2 font-mono"
              />
            </div>

            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-slate-400">THEN 执行动作</span>
                <select
                  value={actionType}
                  onChange={(e) => {
                    setActionType(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
                >
                  <option value="notify">多渠道通知告警</option>
                  <option value="pause_long_bots">暂停做多机器人</option>
                  <option value="switch_trading_mode">切换交易模式为稳健</option>
                  <option value="reduce_position">按比例减仓 (经 LynxShield)</option>
                  <option value="trigger_ai_analysis">触发 AI 多专家委员会分析</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">触发冷却时间 (秒)</span>
                <input
                  value={cooldown}
                  onChange={(e) => {
                    setCooldown(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
                />
              </label>
            </div>
            <Button variant="primary" className="w-full" onClick={() => void handleSaveRule()}>
              <Play className="mr-1.5 h-3.5 w-3.5" /> 发布规则并实时监听
            </Button>
          </CardContent>
        </Card>

        {/* 宏观事件日历 & 执行日志 */}
        <div className="space-y-4 lg:col-span-6">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <CalendarClock className="h-4 w-4 text-amber-400" /> DataHub 宏观历史统计与实时舆情事件
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-2 text-xs">
              {macroStats.length === 0 && macroHeadlines.length === 0 ? (
                <EmptyState
                  title="暂未拉取到宏观统计数据"
                  description="可点击左侧预设模板创建条件规则，或等待 DataHub 采集器同步最新宏观/黑天鹅舆情。"
                />
              ) : (
                <>
                  {macroStats.map((m) => (
                    <div
                      key={`${m.event_code}-${m.asset_symbol}-${m.window_label}`}
                      className="flex items-center justify-between rounded-lg border border-white/10 px-3 py-2"
                    >
                      <div>
                        <Badge variant="warning" className="mr-2">
                          {m.event_code} · {m.asset_symbol}
                        </Badge>
                        <span className="font-medium text-slate-200">{m.window_label} 历史平均振幅</span>
                      </div>
                      <span className="font-mono text-[#00E5FF]">
                        ±{Number(m.avg_abs_move_pct).toFixed(2)}% · 看涨 {Number(m.up_probability_pct).toFixed(0)}%
                      </span>
                    </div>
                  ))}
                  {macroHeadlines.map((h, i) => (
                    <div
                      key={`${h.title}-${String(i)}`}
                      className="flex items-center justify-between gap-2 rounded-lg border border-white/10 px-3 py-2"
                    >
                      <span className="truncate font-medium text-slate-200">{h.title}</span>
                      <span className="shrink-0 font-mono text-[10px] text-slate-400">{h.source}</span>
                    </div>
                  ))}
                </>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="text-base">规则与执行记录 ({rules.length} 规则)</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2 text-xs text-slate-300">
              {logs.length === 0 ? (
                <div className="text-slate-500">当前共 {rules.length} 条自动化规则在实时监听中。</div>
              ) : (
                logs.map((l) => (
                  <div key={l.id} className="flex justify-between border-b border-white/5 pb-1.5">
                    <span>{l.text}</span>
                    <span className="text-slate-500">{l.ts}</span>
                  </div>
                ))
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
