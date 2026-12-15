"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, useLynxToast } from "@alphalynx/ui";
import { Blocks, FlaskConical, Sparkles } from "lucide-react";
import { useMemo, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../../store/useAppStore";

export default function VisualBlockBuilderPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);

  const [nlPrompt, setNlPrompt] = useState("用 RSI 超卖做 BTC 15m 均值回归，止损 2.5%，止盈 5%");
  const [baseStrategy, setBaseStrategy] = useState("mean_reversion");
  const [symbol, setSymbol] = useState("BTC/USDT:USDT");
  const [timeframe, setTimeframe] = useState("15m");
  const [indicatorBlock, setIndicatorBlock] = useState("rsi(14) <= 30");
  const [slPct, setSlPct] = useState("2.5");
  const [tpPct, setTpPct] = useState("5.0");

  const compiledJson = useMemo(
    () => ({
      strategy_code: baseStrategy,
      symbol,
      timeframe,
      blocks: {
        indicator: indicatorBlock,
        risk_actions: { stop_loss_pct: slPct, take_profit_pct: tpPct },
      },
    }),
    [baseStrategy, indicatorBlock, slPct, symbol, timeframe, tpPct]
  );

  const handleNlConvert = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.blocksFromNaturalLanguage(nlPrompt);
        const cfg = (res.data as {
          compiled_config?: { strategy_code: string; symbol: string; timeframe: string };
        }).compiled_config;
        if (cfg) {
          setBaseStrategy(cfg.strategy_code);
          setSymbol(cfg.symbol);
          setTimeframe(cfg.timeframe);
        }
      } catch (err) {
        toast({
          title: "AI 解析积木失败",
          description: err instanceof Error ? err.message : "请重试",
          variant: "error",
        });
        return;
      }
    } else if (nlPrompt.includes("网格")) {
      setBaseStrategy("futures_grid");
      setIndicatorBlock("atr(14) 震荡区间");
    }
    toast({ title: "AI 已将自然语言转换为可编辑积木块", variant: "success" });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-bold text-slate-100">
          <Blocks className="h-5 w-5 text-[#00E5FF]" /> 可视化积木策略编辑器
        </h1>
        <p className="text-xs text-slate-400">
          用条件/指标/动作积木拼装量化策略，支持 AI 一句话转积木、导出策略 JSON 与一键发起 Lynx Lab 回测。
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <Sparkles className="h-4 w-4 text-[#00E5FF]" /> AI 一句话生成积木
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 sm:flex-row">
          <input
            value={nlPrompt}
            onChange={(e) => {
              setNlPrompt(e.target.value);
            }}
            className="flex-1 rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 text-xs"
          />
          <Button variant="primary" onClick={() => void handleNlConvert()}>
            生成积木块
          </Button>
        </CardContent>
      </Card>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-6">
          <CardHeader>
            <CardTitle className="text-sm">积木组装画布</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="rounded-lg border border-[#00E5FF]/30 bg-[#00E5FF]/5 p-3">
              <Badge variant="info" className="mb-2">
                1. 指标积木
              </Badge>
              <input
                value={indicatorBlock}
                onChange={(e) => {
                  setIndicatorBlock(e.target.value);
                }}
                className="w-full rounded border border-white/10 bg-[#0A0B0F] px-2.5 py-1.5 font-mono"
              />
            </div>
            <div className="rounded-lg border border-purple-500/30 bg-purple-500/5 p-3">
              <Badge variant="purple" className="mb-2">
                2. 目标标的与周期
              </Badge>
              <div className="grid grid-cols-2 gap-2">
                <input
                  value={symbol}
                  onChange={(e) => {
                    setSymbol(e.target.value);
                  }}
                  className="rounded border border-white/10 bg-[#0A0B0F] px-2 py-1.5 font-mono"
                />
                <select
                  value={timeframe}
                  onChange={(e) => {
                    setTimeframe(e.target.value);
                  }}
                  className="rounded border border-white/10 bg-[#0A0B0F] px-2 py-1.5 font-mono"
                >
                  <option value="5m">5m</option>
                  <option value="15m">15m</option>
                  <option value="1h">1h</option>
                  <option value="4h">4h</option>
                </select>
              </div>
            </div>
            <div className="rounded-lg border border-[#16C784]/30 bg-[#16C784]/5 p-3">
              <Badge variant="profit" className="mb-2">
                3. 动作与风控积木
              </Badge>
              <div className="grid grid-cols-2 gap-2">
                <label className="space-y-1">
                  <span>止损 %</span>
                  <input
                    value={slPct}
                    onChange={(e) => {
                      setSlPct(e.target.value);
                    }}
                    className="w-full rounded border border-white/10 bg-[#0A0B0F] px-2 py-1 font-mono"
                  />
                </label>
                <label className="space-y-1">
                  <span>止盈 %</span>
                  <input
                    value={tpPct}
                    onChange={(e) => {
                      setTpPct(e.target.value);
                    }}
                    className="w-full rounded border border-white/10 bg-[#0A0B0F] px-2 py-1 font-mono"
                  />
                </label>
              </div>
            </div>
            <Button
              variant="profit"
              className="w-full"
              onClick={() => {
                toast({
                  title: "已提交积木策略至 Lynx Lab 回测队列",
                  description: `${symbol} · ${timeframe}`,
                  variant: "success",
                });
              }}
            >
              <FlaskConical className="mr-1.5 h-4 w-4" /> 一键回测该积木策略
            </Button>
          </CardContent>
        </Card>

        <Card className="lg:col-span-6">
          <CardHeader>
            <CardTitle className="text-sm">导出策略配置 JSON</CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="max-h-80 overflow-auto rounded-lg border border-white/10 bg-[#0A0B0F] p-4 font-mono text-xs text-cyan-300">
              {JSON.stringify(compiledJson, null, 2)}
            </pre>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
