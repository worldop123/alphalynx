"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  EquityCurve,
  PnLText,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  asStr,
  useLynxToast,
} from "@alphalynx/ui";
import { BookOpen, Bot, CheckCircle2, Compass, FlaskConical, Send, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  includeChart?: boolean;
}

const QUICK_PROMPTS = [
  "分析我当前的全部持仓与今日盈亏归因",
  "BTC 目前处于什么市场状态？适合什么策略？",
  "检查所有机器人距离日亏损熔断还有多少安全缓冲",
] as const;

/**
 * 9. AI 助手“小灵”、Lynx Council、AI 量化研究员队列与交叉验证 / RAG 知识库工作台。
 */
export default function AiCouncilAssistantPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const locale = useAppStore((s) => s.locale);
  const accessToken = useAppStore((s) => s.accessToken);
  const { toast } = useLynxToast();

  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [liveCurvePoints, setLiveCurvePoints] = useState<Array<{ time: number; value: number }>>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: "init-1",
      role: "assistant",
      content:
        "你好！我是 AI 助手「小灵」。我可以读取你的账户持仓、机器人状态、雷达机会与 Lynx Shield 风控日志并生成分析结论。\n\n安全原则：小灵仅具备只读查询能力，禁止绕过 Lynx Shield 直接执行下单操作。",
      includeChart: true,
    },
  ]);

  useEffect(() => {
    if (!accessToken) {
      setLiveCurvePoints([]);
      return;
    }
    let cancelled = false;
    void apiClient
      .getAccountEquityCurve("7d", "demo")
      .then((res) => {
        if (!cancelled && Array.isArray(res.data.points)) {
          setLiveCurvePoints(res.data.points.map((p) => ({ time: p.time, value: p.value })));
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient]);

  // AI 量化研究员与人工审核队列
  const [hypTitle, setHypTitle] = useState("双均线趋势+动量共振");
  const [hypStrategyCode, setHypStrategyCode] = useState("trend_following");
  const [proposing, setProposing] = useState(false);
  const [researchQueue, setResearchQueue] = useState<Record<string, unknown>[]>([]);
  const [researchErr, setResearchErr] = useState<string | null>(null);

  // RAG + 多模型交叉验证
  const [ragQuery, setRagQuery] = useState("OKX 模拟盘和网格策略适用行情是什么？");
  const [ragAnswer, setRagAnswer] = useState<string | null>(null);
  const [ragCitations, setRagCitations] = useState<Record<string, unknown>[]>([]);
  const [cvEnabled, setCvEnabled] = useState(true);
  const [cvVerdict, setCvVerdict] = useState<Record<string, unknown> | null>(null);

  const loadResearchQueue = useCallback(async () => {
    if (!accessToken) {
      return;
    }
    try {
      const res = await apiClient.listAiResearchQueue();
      setResearchQueue(Array.isArray(res.data) ? res.data : []);
    } catch {
      // 未开通或未登录静默降级
    }
  }, [apiClient, accessToken]);

  useEffect(() => {
    void loadResearchQueue();
  }, [loadResearchQueue]);

  const handleSend = async (promptText?: string): Promise<void> => {
    const q = (promptText ?? input).trim();
    if (!q || sending) {
      return;
    }
    setInput("");
    setMessages((prev) => [...prev, { id: `u-${String(Date.now())}`, role: "user", content: q }]);
    setSending(true);
    let replyText = `**小灵分析摘要（未登录预览模式）**\n\n- 针对问题「${q}」：请登录后调用实时只读账户、持仓与 Lynx Shield 数据。`;
    try {
      if (accessToken) {
        const res = await apiClient.chatWithXiaoLing({ question: q, locale });
        if (res.data.answer) {
          replyText = res.data.answer;
        }
      }
    } catch (err) {
      replyText = `请求 AI 助手失败：${err instanceof Error ? err.message : "请检查网络或配额后重试"}`;
    } finally {
      setSending(false);
    }
    setMessages((prev) => [
      ...prev,
      {
        id: `a-${String(Date.now())}`,
        role: "assistant",
        content: replyText,
        includeChart: q.includes("持仓") || q.includes("盈亏"),
      },
    ]);
  };

  const handleProposeResearch = async (): Promise<void> => {
    if (!accessToken) {
      toast({ variant: "error", title: "请先使用 Elite/Team 账户登录" });
      return;
    }
    setProposing(true);
    setResearchErr(null);
    try {
      const res = await apiClient.proposeAiResearch({
        hypotheses: [
          {
            hypothesis_id: `hyp-${String(Date.now())}`,
            title: hypTitle,
            strategy_code: hypStrategyCode,
            symbol: "BTC/USDT:USDT",
            timeframe: "1h",
            strategy_params:
              hypStrategyCode === "trend_following"
                ? { entry_mode: "ema_cross", fast_period: 5, slow_period: 12 }
                : {},
          },
        ],
      });
      toast({
        variant: "success",
        title: `多重检验校正完成（总试验 ${asStr(res.data.multiple_testing_trials)} 次）`,
      });
      await loadResearchQueue();
    } catch (err) {
      setResearchErr(err instanceof Error ? err.message : "提交研究假设失败");
    } finally {
      setProposing(false);
    }
  };

  const handleReviewProposal = async (
    proposalId: string,
    decision: "approve_paper" | "reject"
  ): Promise<void> => {
    try {
      await apiClient.reviewAiResearchProposal(proposalId, {
        decision,
        note: decision === "approve_paper" ? "人工批准进入模拟盘观察" : "暂不通过",
      });
      toast({ variant: "success", title: "人工审批结果已保存（严禁直通实盘）" });
      await loadResearchQueue();
    } catch (err) {
      toast({
        variant: "error",
        title: "审核失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    }
  };

  const handleQueryRag = async (): Promise<void> => {
    if (!accessToken) {
      toast({ variant: "error", title: "请先登录调用引用级 RAG 知识库" });
      return;
    }
    try {
      const [ragRes, cvRes] = await Promise.all([
        apiClient.queryAiRagKnowledge({ query: ragQuery, top_k: 4 }),
        apiClient.crossValidateAiSignal({
          symbol: "BTC/USDT:USDT",
          enabled: cvEnabled,
          market_summary: { trend: "up", rsi: 58 },
        }),
      ]);
      setRagAnswer(asStr(ragRes.data.answer));
      const cits = ragRes.data.citations;
      setRagCitations(Array.isArray(cits) ? (cits as Record<string, unknown>[]) : []);
      setCvVerdict(cvRes.data);
    } catch (err) {
      toast({
        variant: "error",
        title: "RAG / 交叉验证失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    }
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Compass className="h-6 w-6 text-[#00E5FF]" />
            <span>Lynx Council · AI 助手「小灵」与量化研究员</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            基于结构化行情摘要、引用级 RAG 知识库与多模型交叉验证；禁止代码生成与直连下单
          </p>
        </div>
        <Badge variant="profit">
          <span className="inline-flex items-center gap-1">
            <ShieldCheck className="h-3.5 w-3.5" /> 只读安全沙箱
          </span>
        </Badge>
      </div>

      <Tabs defaultValue="assistant">
        <TabsList>
          <TabsTrigger value="assistant">AI 助手「小灵」</TabsTrigger>
          <TabsTrigger value="researcher">AI 量化研究员（Elite 审核队列）</TabsTrigger>
          <TabsTrigger value="rag-cv">多模型交叉验证 & RAG 知识库</TabsTrigger>
        </TabsList>

        <TabsContent value="assistant" className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {QUICK_PROMPTS.map((q) => (
              <button
                key={q}
                type="button"
                onClick={() => {
                  void handleSend(q);
                }}
                className="lynx-glass rounded-full px-3.5 py-1.5 text-xs text-[#00E5FF] hover:border-[#00E5FF]"
              >
                {q}
              </button>
            ))}
          </div>

          <div className="lynx-glass flex-1 space-y-4 rounded-2xl p-5">
            {messages.map((msg) => (
              <div
                key={msg.id}
                className={`flex flex-col ${msg.role === "user" ? "items-end" : "items-start"}`}
              >
                <div
                  className={`max-w-2xl rounded-2xl p-4 text-xs leading-6 ${
                    msg.role === "user"
                      ? "border border-[#00E5FF]/40 bg-gradient-to-r from-[#00E5FF]/20 to-[#7C3AED]/20"
                      : "border border-[var(--lynx-glass-border)] bg-black/30"
                  }`}
                >
                  <div className="mb-1.5 flex items-center gap-1.5 font-bold text-[#00E5FF]">
                    <Bot className="h-3.5 w-3.5" />
                    <span>{msg.role === "user" ? "我" : "小灵 AI（只读助手）"}</span>
                  </div>
                  <div className="space-y-1.5 whitespace-pre-wrap text-slate-200">
                    {msg.content.split("\n").map((line, i) => {
                      const trimmed = line.trim();
                      if (trimmed.startsWith("> ")) {
                        return (
                          <div
                            key={i}
                            className="border-l-2 border-[#00E5FF]/50 pl-2.5 text-[11px] text-[#00E5FF]/90"
                          >
                            {trimmed.slice(2).replace(/\*\*(.+?)\*\*/g, "$1")}
                          </div>
                        );
                      }
                      return <div key={i}>{line.replace(/\*\*(.+?)\*\*/g, "$1") || "\u00A0"}</div>;
                    })}
                  </div>

                  {msg.includeChart && liveCurvePoints.length >= 2 ? (
                    <div className="mt-3 rounded-xl border border-[var(--lynx-glass-border)] bg-black/40 p-3">
                      <div className="mb-2 flex items-center justify-between text-[11px]">
                        <span className="font-semibold">账户近 7 日实时权益走势卡片</span>
                        <PnLText
                          value={
                            (liveCurvePoints[liveCurvePoints.length - 1]?.value ?? 0) -
                            (liveCurvePoints[0]?.value ?? 0)
                          }
                          suffix="USDT"
                        />
                      </div>
                      <EquityCurve data={liveCurvePoints} height={140} />
                    </div>
                  ) : null}
                </div>
              </div>
            ))}

            <div className="flex gap-2 border-t border-[var(--lynx-glass-border)] pt-4">
              <input
                type="text"
                value={input}
                onChange={(e) => {
                  setInput(e.target.value);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    void handleSend();
                  }
                }}
                placeholder="向小灵提问持仓、风控或雷达解读..."
                className="flex-1 rounded-xl border border-[var(--lynx-glass-border)] bg-black/30 px-4 py-2.5 text-xs focus:border-[#00E5FF] focus:outline-none"
              />
              <Button
                variant="primary"
                size="md"
                loading={sending}
                onClick={() => {
                  void handleSend();
                }}
              >
                <Send className="h-3.5 w-3.5" />
                <span>发送</span>
              </Button>
            </div>
          </div>
        </TabsContent>

        <TabsContent value="researcher" className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-sm">
                <FlaskConical className="h-4 w-4 text-[#7C3AED]" />
                AI 量化研究员 · 结构化策略研究实验室（严禁代码执行，严禁自动实盘）
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="grid gap-3 sm:grid-cols-3">
                <input
                  type="text"
                  value={hypTitle}
                  onChange={(e) => {
                    setHypTitle(e.target.value);
                  }}
                  placeholder="结构化假设名称"
                  className="rounded-lg border border-white/10 bg-black/30 px-3 py-2"
                />
                <select
                  value={hypStrategyCode}
                  onChange={(e) => {
                    setHypStrategyCode(e.target.value);
                  }}
                  className="rounded-lg border border-white/10 bg-black/30 px-3 py-2"
                >
                  <option value="trend_following">trend_following (趋势跟踪)</option>
                  <option value="smart_dca">smart_dca (智能定投)</option>
                  <option value="mean_reversion">mean_reversion (均值回归)</option>
                </select>
                <Button variant="primary" size="sm" disabled={proposing} onClick={() => void handleProposeResearch()}>
                  {proposing ? "回测与 Walk-Forward 中..." : "运行多重检验与稳健性验证"}
                </Button>
              </div>
              {researchErr ? <p className="text-[#EA3943]">{researchErr}</p> : null}

              {researchQueue.length === 0 ? (
                <EmptyState
                  title="人工审核队列暂无候选方案"
                  description="AI 研究员通过样本外、蒙特卡洛与多重检验防过拟合门限后，提案将进入此处等待人工批准进入模拟盘"
                />
              ) : (
                <div className="space-y-2">
                  {researchQueue.map((prop) => {
                    const pid = asStr(prop.proposal_id);
                    return (
                      <div key={pid} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/10 bg-black/30 p-3">
                        <div>
                          <div className="font-bold">{asStr(prop.title)}</div>
                          <div className="text-[11px] text-[var(--lynx-text-muted)]">
                            原始夏普 {asStr(prop.raw_sharpe)} → 多重检验惩罚后 {asStr(prop.adjusted_sharpe)} ·
                            试验次数 {asStr(prop.multiple_testing_trials)} · 禁止自动实盘
                          </div>
                        </div>
                        <div className="flex items-center gap-2">
                          <Badge variant={asStr(prop.status) === "approved_paper" ? "profit" : "cyan"}>
                            {asStr(prop.status)}
                          </Badge>
                          <Button size="sm" variant="primary" onClick={() => void handleReviewProposal(pid, "approve_paper")}>
                            <CheckCircle2 className="mr-1 h-3 w-3" />
                            批准入模拟盘
                          </Button>
                          <Button size="sm" variant="outline" onClick={() => void handleReviewProposal(pid, "reject")}>
                            驳回
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="rag-cv" className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-sm">
                <BookOpen className="h-4 w-4 text-[#00E5FF]" />
                多模型交叉验证开关 & 引用级 RAG 知识库检索
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={cvEnabled}
                    onChange={(e) => {
                      setCvEnabled(e.target.checked);
                    }}
                  />
                  <span>启用 DeepSeek + 第二独立模型交叉验证（分歧自动缩减仓位或转观望）</span>
                </label>
              </div>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={ragQuery}
                  onChange={(e) => {
                    setRagQuery(e.target.value);
                  }}
                  placeholder="输入交易所文档、策略风控或复盘关键词..."
                  className="flex-1 rounded-lg border border-white/10 bg-black/30 px-3 py-2"
                />
                <Button variant="primary" size="sm" onClick={() => void handleQueryRag()}>
                  检索 RAG 并交叉复核
                </Button>
              </div>
              {ragAnswer ? (
                <div className="rounded-xl border border-white/10 bg-black/30 p-3 space-y-2">
                  <div className="whitespace-pre-wrap font-medium">{ragAnswer}</div>
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {ragCitations.map((c) => (
                      <Badge key={asStr(c.source_id)} variant="cyan">
                        [{asStr(c.source_id)}] {asStr(c.title)}
                      </Badge>
                    ))}
                  </div>
                </div>
              ) : null}
              {cvVerdict ? (
                <div className="rounded-xl border border-[#7C3AED]/40 bg-[#7C3AED]/10 p-3">
                  交叉验证裁决：{asStr(cvVerdict.consensus_status)} · 建议动作 {asStr(cvVerdict.recommended_action)} ·
                  仓位比例 {asStr(cvVerdict.recommended_size_scale)}（{asStr(cvVerdict.rationale_zh)}）
                </div>
              ) : null}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
