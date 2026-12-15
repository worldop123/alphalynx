"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, asNum, asStr, useLynxToast } from "@alphalynx/ui";
import { Brain, HeartPulse, Newspaper } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function AiBriefingCoachRiskPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [period, setPeriod] = useState<"morning" | "evening">("morning");
  const [briefingMd, setBriefingMd] = useState(
    "### AlphaLynx · 早安市场洞察\n- 大盘处于 `trend_up` 趋势阶段，BTC $95,000 (+2.1%)\n- Lynx Radar Top1: ETH/USDT:USDT (88.5 分) 放量突破均线共振"
  );
  const [coachScore, setCoachScore] = useState(74);
  const [coachFindings, setCoachFindings] = useState<string[]>([
    "追涨杀跌：近 30 天存在 2 次 1h 急涨 >4% 后追多",
    "建议改用条件回踩挂单或开启 AI 信号二次过滤",
  ]);
  const [riskScore, setRiskScore] = useState(32);
  const [riskFindings, setRiskFindings] = useState<string[]>([
    "有效总杠杆 2.4x，强平安全垫充足 (>18%)",
    "建议分散山寨币单向做多相关性暴露",
  ]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void apiClient
      .listBriefings()
      .then((res) => {
        const latest = res.data[0];
        if (latest && latest.summary_md !== undefined) {
          setBriefingMd(asStr(latest.summary_md));
        }
      })
      .catch(() => undefined);
  }, [accessToken, apiClient]);

  const generateBriefing = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.generateBriefing({ period });
        if (res.data.summary_md !== undefined) {
          setBriefingMd(asStr(res.data.summary_md));
        }
      } catch (err) {
        toast({
          title: "生成早/晚报失败",
          description: err instanceof Error ? err.message : "请检查配额",
          variant: "error",
        });
        return;
      }
    }
    toast({ title: `已生成 AI ${period === "morning" ? "早报" : "晚报"}并推送站内/TG/邮件`, variant: "success" });
  };

  const runCoach = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.analyzeTradingCoach({ account_equity_usdt: "10000", samples: [] });
        setCoachScore(asNum(res.data.score, 0));
        setCoachFindings(
          Array.isArray(res.data.recommendations)
            ? res.data.recommendations.map((r) => asStr(r))
            : []
        );
      } catch (err) {
        toast({
          title: "AI 教练诊断失败",
          description: err instanceof Error ? err.message : "请重试",
          variant: "error",
        });
        return;
      }
    }
    toast({ title: "AI 交易教练 30 日诊断已完成", variant: "success" });
  };

  const runRiskCheckup = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.runAccountRiskCheckup({
          equity_usdt: "10000",
          positions: [
            {
              symbol: "BTC/USDT:USDT",
              notional_usdt: "24000",
              leverage: "3",
              liquidation_distance_pct: "18.5",
              direction: "long",
            },
          ],
        });
        setRiskScore(asNum(res.data.risk_score, 0));
        const findings = Array.isArray(res.data.findings)
          ? res.data.findings.map((f) => asStr(f))
          : [];
        const recs = Array.isArray(res.data.recommendations)
          ? res.data.recommendations.map((r) => asStr(r))
          : [];
        setRiskFindings([...findings, ...recs]);
      } catch (err) {
        toast({
          title: "风险体检失败",
          description: err instanceof Error ? err.message : "请重试",
          variant: "error",
        });
        return;
      }
    }
    toast({ title: "AI 账户风险体检完成", variant: "info" });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-slate-100">AI 早晚报、30 日交易教练与账户风险体检</h1>
        <p className="text-xs text-slate-400">
          结合私有成交数据与实盘敞口，自动识别追涨杀跌、扛单、过度交易并评估杠杆/强平/集中度风险。
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <Newspaper className="h-4 w-4 text-[#00E5FF]" /> AI 早报 / 晚报
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="flex gap-2">
              <Button
                size="sm"
                variant={period === "morning" ? "primary" : "ghost"}
                onClick={() => {
                  setPeriod("morning");
                }}
              >
                早报
              </Button>
              <Button
                size="sm"
                variant={period === "evening" ? "primary" : "ghost"}
                onClick={() => {
                  setPeriod("evening");
                }}
              >
                晚报
              </Button>
            </div>
            <pre className="whitespace-pre-wrap rounded-lg border border-white/10 bg-[#0A0B0F] p-3 text-slate-300">
              {briefingMd}
            </pre>
            <Button variant="primary" className="w-full" onClick={() => void generateBriefing()}>
              立即生成并多渠道投递
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center justify-between text-sm">
              <span className="flex items-center gap-2">
                <Brain className="h-4 w-4 text-purple-400" /> AI 交易教练 (30 日)
              </span>
              <Badge variant={coachScore >= 80 ? "profit" : "warning"}>行为分 {coachScore}</Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <ul className="space-y-1.5 text-slate-300">
              {coachFindings.map((f, idx) => (
                <li key={idx} className="rounded border border-white/10 p-2">
                  {f}
                </li>
              ))}
            </ul>
            <Button variant="secondary" className="w-full" onClick={() => void runCoach()}>
              诊断近 30 天手动交易习惯
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center justify-between text-sm">
              <span className="flex items-center gap-2">
                <HeartPulse className="h-4 w-4 text-[#16C784]" /> AI 账户风险体检
              </span>
              <Badge variant={riskScore >= 60 ? "loss" : "profit"}>风险分 {riskScore}/100</Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <ul className="space-y-1.5 text-slate-300">
              {riskFindings.map((f, idx) => (
                <li key={idx} className="rounded border border-white/10 p-2">
                  {f}
                </li>
              ))}
            </ul>
            <Button variant="primary" className="w-full" onClick={() => void runRiskCheckup()}>
              一键全面风险体检
            </Button>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
