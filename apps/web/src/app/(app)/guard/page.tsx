"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, asStr, errMsg, useLynxToast } from "@alphalynx/ui";
import { Shield, ShieldAlert, Zap } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

interface GuardRuleVm {
  id: string;
  name: string;
  exchange: string;
  symbol: string;
  direction: string;
  slMode: string;
  slValue: string;
  tpPct: string;
  breakevenPct: string;
  liqAlertPct: string;
  liqReducePct: string;
}

export default function LynxGuardPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [rules, setRules] = useState<GuardRuleVm[]>([
    {
      id: "rule-default",
      name: "全局默认守护 (Free 含基础止损)",
      exchange: "全部交易所",
      symbol: "全部币种",
      direction: "both",
      slMode: "fixed_pct",
      slValue: "3.0",
      tpPct: "8.0",
      breakevenPct: "2.5",
      liqAlertPct: "8.0",
      liqReducePct: "50",
    },
  ]);
  const [name, setName] = useState("OKX App 手动单守护");
  const [exchange, setExchange] = useState("okx");
  const [symbol, setSymbol] = useState("BTC/USDT:USDT");
  const [slMode, setSlMode] = useState<"fixed_pct" | "atr" | "max_loss_usdt">("fixed_pct");
  const [slValue, setSlValue] = useState("2.5");
  const [breakevenPct, setBreakevenPct] = useState("2.0");
  const [liqAlertPct, setLiqAlertPct] = useState("8.0");
  const [liqReducePct, setLiqReducePct] = useState("50");
  const [events, setEvents] = useState<Array<{ id: string; text: string; time: string }>>([
    {
      id: "ev-1",
      text: "已发现交易所 App 手动仓位 BTC/USDT:USDT (多)，自动挂载 2.5% 止损并设置距强平 < 8% 预警",
      time: "刚刚",
    },
  ]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.listGuardRules(),
      apiClient.listGuardEvents(),
    ]).then(([rRes, eRes]) => {
      if (rRes.status === "fulfilled" && rRes.value.data.length > 0) {
        setRules(
          rRes.value.data.map((r) => ({
            id: asStr(r.id),
            name: asStr(r.name),
            exchange: asStr(r.exchange, "ALL"),
            symbol: asStr(r.symbol, "ALL"),
            direction: asStr(r.direction, "both"),
            slMode: asStr(r.sl_mode, "fixed_pct"),
            slValue: asStr(r.sl_value, "3.0"),
            tpPct: asStr(r.tp_pct, "6.0"),
            breakevenPct: asStr(r.breakeven_trigger_pct, "2.0"),
            liqAlertPct: asStr(r.liq_alert_pct, "8.0"),
            liqReducePct: asStr(r.liq_auto_reduce_pct, "50"),
          }))
        );
      }
      if (eRes.status === "fulfilled" && eRes.value.data.length > 0) {
        setEvents(
          eRes.value.data.map((ev) => ({
            id: asStr(ev.id),
            text: `${asStr(ev.symbol)} · ${asStr(ev.action)}: ${asStr(ev.detail ?? ev.reason)}`,
            time: asStr(ev.occurred_at ?? ev.created_at),
          }))
        );
      }
    });
  }, [accessToken, apiClient]);

  const handleCreateRule = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.upsertGuardRule({
          name,
          exchange,
          symbol,
          direction: "both",
          sl_mode: slMode,
          sl_value: slValue,
          breakeven_trigger_pct: breakevenPct,
          liq_alert_pct: liqAlertPct,
          liq_auto_reduce_pct: liqReducePct,
        });
        const created = res.data;
        setRules((prev) => [
          {
            id: asStr(created.id, `gr-${String(Date.now())}`),
            name,
            exchange,
            symbol,
            direction: "both",
            slMode,
            slValue,
            tpPct: "6.0",
            breakevenPct,
            liqAlertPct,
            liqReducePct,
          },
          ...prev,
        ]);
      } catch (err: unknown) {
        toast({
          title: "保存守护规则失败",
          description: errMsg(err, "请重试"),
          variant: "error",
        });
        return;
      }
    } else {
      const newItem: GuardRuleVm = {
        id: `gr-${String(Date.now())}`,
        name,
        exchange,
        symbol,
        direction: "both",
        slMode,
        slValue,
        tpPct: "6.0",
        breakevenPct,
        liqAlertPct,
        liqReducePct,
      };
      setRules((prev) => [newItem, ...prev]);
    }
    setEvents((prev) => [
      { id: `ev-${String(Date.now())}`, text: `已启用仓位守护规则「${name}」`, time: "刚刚" },
      ...prev,
    ]);
    toast({ title: "Lynx Guard 规则已生效", variant: "success" });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-bold text-slate-100">Lynx Guard · 仓位守护</h1>
          <p className="text-xs text-slate-400">
            通过私有 WebSocket 实时接管您在交易所 App 手动开立的仓位，自动补充止损、保本与强平减仓保护。
          </p>
        </div>
        <Badge variant="profit">Free 版免费开放基础止损守护</Badge>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-5">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <Shield className="h-4 w-4 text-[#00E5FF]" /> 新建守护规则
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="text-slate-400">规则名称</span>
              <input
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                }}
                className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
              />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-slate-400">交易所</span>
                <input
                  value={exchange}
                  onChange={(e) => {
                    setExchange(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">币种 (留空为全部)</span>
                <input
                  value={symbol}
                  onChange={(e) => {
                    setSymbol(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
                />
              </label>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-slate-400">自动止损模式</span>
                <select
                  value={slMode}
                  onChange={(e) => {
                    setSlMode(e.target.value as "fixed_pct" | "atr" | "max_loss_usdt");
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
                >
                  <option value="fixed_pct">固定百分比 (%)</option>
                  <option value="atr">ATR 倍数止损</option>
                  <option value="max_loss_usdt">最大亏损金额 (USDT)</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">止损参数值</span>
                <input
                  value={slValue}
                  onChange={(e) => {
                    setSlValue(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
                />
              </label>
            </div>
            <div className="grid grid-cols-3 gap-2">
              <label className="space-y-1">
                <span className="text-slate-400">保本触发浮盈%</span>
                <input
                  value={breakevenPct}
                  onChange={(e) => {
                    setBreakevenPct(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2 font-mono"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">强平预警距离%</span>
                <input
                  value={liqAlertPct}
                  onChange={(e) => {
                    setLiqAlertPct(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2 font-mono"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-400">自动减仓%</span>
                <input
                  value={liqReducePct}
                  onChange={(e) => {
                    setLiqReducePct(e.target.value);
                  }}
                  className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-2 py-2 font-mono"
                />
              </label>
            </div>
            <Button variant="primary" className="w-full" onClick={() => void handleCreateRule()}>
              保存并激活守护规则
            </Button>
          </CardContent>
        </Card>

        <div className="space-y-4 lg:col-span-7">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">生效中的守护规则 ({rules.length})</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              {rules.map((r) => (
                <div
                  key={r.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-white/10 bg-white/[0.02] p-3 text-xs"
                >
                  <div>
                    <div className="font-semibold text-slate-100">{r.name}</div>
                    <div className="text-slate-400">
                      {r.exchange} · {r.symbol} · 止损 {r.slMode} ({r.slValue}) · 保本 +{r.breakevenPct}%
                    </div>
                  </div>
                  <Badge variant="warning">
                    <ShieldAlert className="mr-1 h-3 w-3" /> 强平 &lt; {r.liqAlertPct}% 减仓 {r.liqReducePct}%
                  </Badge>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Zap className="h-4 w-4 text-[#16C784]" /> 实时守护接管日志
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-2 text-xs">
              {events.map((ev) => (
                <div key={ev.id} className="flex justify-between border-b border-white/5 pb-2 text-slate-300">
                  <span>{ev.text}</span>
                  <span className="text-slate-500">{ev.time}</span>
                </div>
              ))}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
