"use client";

import { Badge, Button, Dialog, PnLText } from "@alphalynx/ui";
import { Compass, Plus, Trash2 } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useAdminContext } from "../../lib/adminContext";
import { aiProviderConfigSchema } from "../../lib/adminData";

const AI_PROVIDER_OPTIONS = [
  { value: "deepseek", label: "DeepSeek（默认）", baseUrl: "https://api.deepseek.com/v1", chat: "deepseek-chat", reasoner: "deepseek-reasoner" },
  { value: "qwen", label: "阿里云百炼 / Qwen", baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1", chat: "qwen-plus", reasoner: "qwq-plus" },
  { value: "glm", label: "智谱 GLM", baseUrl: "https://open.bigmodel.cn/api/paas/v4", chat: "glm-4-plus", reasoner: "glm-z1-air" },
  { value: "kimi", label: "Kimi / Moonshot", baseUrl: "https://api.moonshot.cn/v1", chat: "moonshot-v1-32k", reasoner: "kimi-k2-0711-preview" },
  { value: "minimax", label: "MiniMax", baseUrl: "https://api.minimax.chat/v1", chat: "MiniMax-Text-01", reasoner: "MiniMax-M1" },
  { value: "siliconflow", label: "SiliconFlow", baseUrl: "https://api.siliconflow.cn/v1", chat: "Qwen/Qwen2.5-72B-Instruct", reasoner: "deepseek-ai/DeepSeek-R1" },
  { value: "hunyuan", label: "腾讯混元 Hunyuan", baseUrl: "https://api.hunyuan.cloud.tencent.com/v1", chat: "hunyuan-turbo", reasoner: "hunyuan-t1" },
  { value: "baidu", label: "百度千帆", baseUrl: "https://qianfan.baidubce.com/v2", chat: "ernie-4.0-turbo-8k", reasoner: "deepseek-r1" },
  { value: "mimo", label: "小米 Mimo", baseUrl: "https://token-plan-cn.xiaomimimo.com/v1", chat: "mimo-v2-flash", reasoner: "mimo-v2-flash" },
  { value: "agnes", label: "Agnes AI", baseUrl: "https://api.agnes.ai/v1", chat: "agnes-chat", reasoner: "agnes-reasoner" },
  { value: "nvidia", label: "NVIDIA NIM", baseUrl: "https://integrate.api.nvidia.com/v1", chat: "meta/llama-3.3-70b-instruct", reasoner: "deepseek-ai/deepseek-r1" },
  { value: "openai", label: "OpenAI GPT", baseUrl: "https://api.openai.com/v1", chat: "gpt-4o-mini", reasoner: "o3-mini" },
  { value: "claude", label: "Anthropic Claude", baseUrl: "https://api.anthropic.com/v1", chat: "claude-3-7-sonnet-latest", reasoner: "claude-3-7-sonnet-latest" },
  { value: "gemini", label: "Google Gemini", baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai", chat: "gemini-2.5-flash", reasoner: "gemini-2.5-pro" },
  { value: "cohere", label: "Cohere", baseUrl: "https://api.cohere.ai/compatibility/v1", chat: "command-a-03-2025", reasoner: "command-a-reasoning-08-2025" },
  { value: "together", label: "Together AI", baseUrl: "https://api.together.xyz/v1", chat: "meta-llama/Llama-3.3-70B-Instruct-Turbo", reasoner: "deepseek-ai/DeepSeek-R1" },
  { value: "local", label: "本地 Ollama / vLLM", baseUrl: "http://localhost:11434/v1", chat: "qwen3.5", reasoner: "qwen3.5" },
] as const;

type ProviderId = (typeof AI_PROVIDER_OPTIONS)[number]["value"];

interface PromptVersionRow {
  id: string;
  role: string;
  version: string;
  systemPrompt: string;
  description: string;
  rolloutPct: number;
  isActive: boolean;
  winRatePct: number;
  avgPnlUsd: number;
  callsCount: number;
}

/**
 * 6. AI 管理页：17 家模型提供商与 Base URL / Key 配置、Prompt 模板新增/编辑/删除与灰度发布、配额持久化管理。
 */
export default function AdminAiManagementPage(): ReactElement {
  const { executeAuditedAction, apiClient, isAuthenticated } = useAdminContext();

  const [provider, setProvider] = useState<ProviderId>("deepseek");
  const [baseUrl, setBaseUrl] = useState("https://api.deepseek.com/v1");
  const [chatModel, setChatModel] = useState("deepseek-chat");
  const [reasonerModel, setReasonerModel] = useState("deepseek-reasoner");
  const [apiKey, setApiKey] = useState("");
  const [apiKeyMasked, setApiKeyMasked] = useState("");
  const [timeoutSec, setTimeoutSec] = useState("20");
  const [providerErr, setProviderErr] = useState<string | null>(null);
  const [usageStats, setUsageStats] = useState({ totalCalls: 0, totalCostUsd: "0.00", cacheRatePct: "0.0" });

  const [prompts, setPrompts] = useState<PromptVersionRow[]>([]);
  const [promptModalOpen, setPromptModalOpen] = useState(false);
  const [pRole, setPRole] = useState("chief_decision_officer");
  const [pVersion, setPVersion] = useState("v2.6");
  const [pDesc, setPDesc] = useState("");
  const [pContent, setPContent] = useState("");
  const [pActivate, setPActivate] = useState(true);

  const [quotas, setQuotas] = useState({ free: 5, pro: 120, elite: 600, team: 5000 });
  const [providerMatrix, setProviderMatrix] = useState<
    Array<{
      provider: string;
      base_url: string;
      chat_model: string;
      reasoner_model: string;
      api_key_configured: boolean;
      api_key_masked: string;
      is_active: boolean;
    }>
  >([]);

  useEffect(() => {
    if (!isAuthenticated) {
      return;
    }
    void Promise.all([
      apiClient.adminGetAiConfig(),
      apiClient.adminListAiPrompts(),
      apiClient.adminGetAiUsage(),
      apiClient.adminGetAiQuotas(),
      apiClient.adminListAiProviders().catch(() => ({ data: [] })),
    ]).then(([cfgRes, pRes, uRes, qRes, mRes]) => {
      if (Array.isArray(mRes.data)) {
        setProviderMatrix(mRes.data as typeof providerMatrix);
      }
      const cfg = cfgRes.data as {
        provider?: ProviderId;
        base_url?: string;
        chat_model?: string;
        reasoner_model?: string;
        timeout_seconds?: number;
        api_key_masked?: string;
      };
      if (cfg.provider) setProvider(cfg.provider);
      if (cfg.base_url) setBaseUrl(cfg.base_url);
      if (cfg.chat_model) setChatModel(cfg.chat_model);
      if (cfg.reasoner_model) setReasonerModel(cfg.reasoner_model);
      if (cfg.timeout_seconds) setTimeoutSec(String(cfg.timeout_seconds));
      if (cfg.api_key_masked) setApiKeyMasked(cfg.api_key_masked);

      const u = uRes.data as { total_calls?: number; cache_hits?: number; total_cost_usd?: string };
      const calls = u.total_calls ?? 0;
      const hits = u.cache_hits ?? 0;
      const rawCost = Number(u.total_cost_usd ?? 0);
      const formattedCost = Number.isFinite(rawCost)
        ? rawCost > 0 && rawCost < 0.01
          ? rawCost.toFixed(4)
          : rawCost.toFixed(2)
        : "0.00";
      setUsageStats({
        totalCalls: calls,
        totalCostUsd: formattedCost,
        cacheRatePct: calls > 0 ? ((hits / calls) * 100).toFixed(1) : "0.0",
      });

      setQuotas({
        free: qRes.data.free ?? 5,
        pro: qRes.data.pro ?? 120,
        elite: qRes.data.elite ?? 600,
        team: qRes.data.team ?? 5000,
      });

      const tpls = (pRes.data.templates ?? []) as Array<{
        id: string;
        agent_role: string;
        version: string;
        system_prompt?: string;
        description?: string;
        is_active: boolean;
      }>;
      setPrompts(
        tpls.map((t) => ({
          id: t.id,
          role: t.agent_role,
          version: t.version,
          systemPrompt: t.system_prompt ?? "",
          description: t.description ?? "",
          rolloutPct: t.is_active ? 100 : 0,
          isActive: t.is_active,
          winRatePct: 0,
          avgPnlUsd: 0,
          callsCount: 0,
        }))
      );
    }).catch(() => undefined);
  }, [apiClient, isAuthenticated]);

  const handleProviderChange = (nextProv: ProviderId): void => {
    setProvider(nextProv);
    const preset = AI_PROVIDER_OPTIONS.find((x) => x.value === nextProv);
    if (preset) {
      setBaseUrl(preset.baseUrl);
      setChatModel(preset.chat);
      setReasonerModel(preset.reasoner);
    }
  };

  const saveProvider = (): void => {
    const parsed = aiProviderConfigSchema.safeParse({
      provider,
      baseUrl,
      chatModel,
      reasonerModel,
      apiKey,
      timeoutSeconds: timeoutSec,
    });
    if (!parsed.success) {
      setProviderErr(parsed.error.issues[0]?.message ?? "参数校验失败");
      return;
    }
    setProviderErr(null);
    executeAuditedAction({
      action: "ai.provider.update",
      target: parsed.data.provider,
      before: { provider },
      after: {
        provider: parsed.data.provider,
        baseUrl: parsed.data.baseUrl,
        chatModel: parsed.data.chatModel,
        reasonerModel: parsed.data.reasonerModel,
      },
      onExecute: () => {
        if (parsed.data.apiKey.trim()) {
          setApiKeyMasked(`****${parsed.data.apiKey.trim().slice(-4)}`);
        }
        setApiKey("");
      },
      onExecuteAsync: async (totpCode) => {
        await apiClient.adminSwitchAiProvider(
          {
            provider: parsed.data.provider,
            base_url: parsed.data.baseUrl || undefined,
            chat_model: parsed.data.chatModel,
            reasoner_model: parsed.data.reasonerModel,
            api_key: parsed.data.apiKey,
            timeout_seconds: parsed.data.timeoutSeconds,
          },
          totpCode
        );
      },
    });
  };

  const openPromptModal = (existing?: PromptVersionRow): void => {
    if (existing) {
      setPRole(existing.role);
      setPVersion(existing.version);
      setPDesc(existing.description);
      setPContent(existing.systemPrompt);
      setPActivate(existing.isActive);
    } else {
      setPRole("chief_decision_officer");
      setPVersion(`v${String(Date.now()).slice(-4)}`);
      setPDesc("");
      setPContent("You are AlphaLynx Chief Decision Officer.");
      setPActivate(true);
    }
    setPromptModalOpen(true);
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <Compass className="h-6 w-6 text-[#00E5FF]" />
          <span>AI 模型、Prompt 版本与成本管理</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          支持国内外主流与本地 Ollama/vLLM 模型热切换、Prompt 全文编辑与套餐配额持久化
        </p>
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        {/* 提供商与加密 Key */}
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">LLM 模型提供商与密钥配置（写入即加密）</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">主提供商</label>
              <select
                value={provider}
                onChange={(e) => {
                  handleProviderChange(e.target.value as ProviderId);
                }}
                className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              >
                {AI_PROVIDER_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">超时 (秒)</label>
              <input
                type="number"
                value={timeoutSec}
                onChange={(e) => {
                  setTimeoutSec(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div className="sm:col-span-2">
              <label className="mb-1 block text-[var(--lynx-text-muted)]">OpenAI 兼容 Base URL</label>
              <input
                type="text"
                value={baseUrl}
                onChange={(e) => {
                  setBaseUrl(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">对话/专家模型</label>
              <input
                type="text"
                value={chatModel}
                onChange={(e) => {
                  setChatModel(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">首席决策官推理模型</label>
              <input
                type="text"
                value={reasonerModel}
                onChange={(e) => {
                  setReasonerModel(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">
              提供商 API Key（留空保留当前 Key：{apiKeyMasked || "未配置"}）
            </label>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => {
                setApiKey(e.target.value);
              }}
              placeholder="sk-...（不修改可留空）"
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
            />
          </div>
          {providerErr ? <p className="text-[#EA3943]">{providerErr}</p> : null}
          <Button variant="primary" size="sm" onClick={saveProvider}>
            加密保存提供商配置
          </Button>
        </div>

        {/* 调用量、成本与用户配额 */}
        <div className="lynx-glass space-y-4 rounded-2xl p-5 text-xs">
          <h2 className="text-sm font-bold">调用成本报表与各套餐每日配额</h2>
          <div className="grid grid-cols-3 gap-3">
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">近 30 日调用</div>
              <div className="lynx-mono-num mt-1 text-base font-bold text-[#00E5FF]">{usageStats.totalCalls.toLocaleString()}</div>
            </div>
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">累计费用</div>
              <div className="lynx-mono-num mt-1 text-base font-bold text-[#16C784]">${usageStats.totalCostUsd}</div>
            </div>
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">摘要缓存节省</div>
              <div className="lynx-mono-num mt-1 text-base font-bold text-[#7C3AED]">{usageStats.cacheRatePct}%</div>
            </div>
          </div>

          <div className="grid grid-cols-4 gap-2">
            {(["free", "pro", "elite", "team"] as const).map((tier) => (
              <div key={tier}>
                <label className="mb-1 block uppercase text-[var(--lynx-text-muted)]">
                  {tier} 每日限额
                </label>
                <input
                  type="number"
                  value={quotas[tier]}
                  onChange={(e) => {
                    const n = Number(e.target.value);
                    setQuotas((prev) => ({ ...prev, [tier]: n }));
                  }}
                  className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-2.5 py-1.5"
                />
              </div>
            ))}
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              executeAuditedAction({
                action: "ai.quotas.update",
                target: "plan_daily_ai_quotas",
                before: {},
                after: quotas,
                onExecute: () => undefined,
                onExecuteAsync: async (totpCode) => {
                  await apiClient.adminUpdateAiQuotas(quotas, totpCode);
                },
              });
            }}
          >
            保存每日 AI 配额
          </Button>
        </div>
      </div>

      {/* 17 家 AI 模型提供商密钥状态矩阵 */}
      {providerMatrix.length > 0 ? (
        <div className="lynx-glass space-y-3 rounded-2xl p-5 text-xs">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold">全部 17 家模型提供商配置矩阵（点击可快速切换与添加 Key）</h2>
            <Badge variant="cyan">
              已配置 {providerMatrix.filter((x) => x.api_key_configured).length} / {providerMatrix.length}
            </Badge>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
            {providerMatrix.map((item) => (
              <div
                key={item.provider}
                className="flex items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 font-bold">
                    <span className="uppercase">{item.provider}</span>
                    {item.is_active ? <Badge variant="cyan">主用</Badge> : null}
                  </div>
                  <div className="lynx-mono-num truncate text-[10px] text-[var(--lynx-text-muted)]">
                    {item.api_key_configured ? item.api_key_masked || "已配置" : "未配置 Key"}
                  </div>
                </div>
                <Button
                  variant={item.api_key_configured ? "outline" : "primary"}
                  size="sm"
                  onClick={() => {
                    setProvider(item.provider as ProviderId);
                    setBaseUrl(item.base_url);
                    setChatModel(item.chat_model);
                    setReasonerModel(item.reasoner_model);
                    setApiKeyMasked(item.api_key_masked);
                    window.scrollTo({ top: 0, behavior: "smooth" });
                  }}
                >
                  {item.api_key_configured ? "编辑" : "添加 Key"}
                </Button>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {/* Prompt 版本管理与灰度发布 + 效果统计 */}
      <div className="lynx-glass overflow-x-auto rounded-2xl p-5 text-xs">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-bold">Prompt 模板版本管理与灰度激活</h2>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              openPromptModal();
            }}
          >
            <Plus className="h-3.5 w-3.5" />
            <span>新建 Prompt 模板</span>
          </Button>
        </div>
        <table className="w-full text-left">
          <thead>
            <tr className="border-b border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]">
              <th className="py-2">专家角色</th>
              <th className="py-2">版本</th>
              <th className="py-2">状态</th>
              <th className="py-2 text-right">调用次数</th>
              <th className="py-2 text-right">事后胜率</th>
              <th className="py-2 text-right">均笔盈亏</th>
              <th className="py-2 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--lynx-glass-border)]">
            {prompts.map((p) => (
              <tr key={p.id}>
                <td className="lynx-mono-num py-2.5 font-bold">{p.role}</td>
                <td className="py-2.5">
                  <Badge variant="cyan">{p.version}</Badge>
                </td>
                <td className="py-2.5">
                  <Badge variant={p.isActive ? "profit" : "default"}>
                    {p.isActive ? "激活中" : "未激活"}
                  </Badge>
                </td>
                <td className="lynx-mono-num py-2.5 text-right">{p.callsCount}</td>
                <td className="lynx-mono-num py-2.5 text-right text-[#16C784]">{p.winRatePct}%</td>
                <td className="py-2.5 text-right">
                  <PnLText value={p.avgPnlUsd} suffix="U" />
                </td>
                <td className="py-2.5 text-right">
                  <div className="flex justify-end gap-1.5">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        openPromptModal(p);
                      }}
                    >
                      编辑
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={() => {
                        executeAuditedAction({
                          action: "ai.prompt.delete",
                          target: `${p.role}:${p.version}`,
                          before: { id: p.id },
                          after: { deleted: true },
                          onExecute: () => {
                            setPrompts((prev) => prev.filter((x) => x.id !== p.id));
                          },
                          onExecuteAsync: async (totpCode) => {
                            await apiClient.adminDeleteAiPrompt(p.id, totpCode);
                          },
                        });
                      }}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Dialog
        open={promptModalOpen}
        onClose={() => {
          setPromptModalOpen(false);
        }}
        title="新建 / 编辑专家 Prompt 模板"
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">专家角色</label>
              <input
                type="text"
                value={pRole}
                onChange={(e) => {
                  setPRole(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">版本号</label>
              <input
                type="text"
                value={pVersion}
                onChange={(e) => {
                  setPVersion(e.target.value);
                }}
                className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
              />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">说明描述</label>
            <input
              type="text"
              value={pDesc}
              onChange={(e) => {
                setPDesc(e.target.value);
              }}
              className="w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5"
            />
          </div>
          <div>
            <label className="mb-1 block text-[var(--lynx-text-muted)]">System Prompt 全文</label>
            <textarea
              rows={6}
              value={pContent}
              onChange={(e) => {
                setPContent(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 p-2.5"
            />
          </div>
          <label className="inline-flex items-center gap-2">
            <input
              type="checkbox"
              checked={pActivate}
              onChange={(e) => {
                setPActivate(e.target.checked);
              }}
            />
            <span>保存后立即设为当前角色激活版本</span>
          </label>
          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setPromptModalOpen(false);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                if (pContent.trim().length < 5) {
                  return;
                }
                executeAuditedAction({
                  action: "ai.prompt.upsert",
                  target: `${pRole}:${pVersion}`,
                  before: {},
                  after: { role: pRole, version: pVersion, activate: pActivate },
                  onExecute: () => {
                    setPromptModalOpen(false);
                  },
                  onExecuteAsync: async (totpCode) => {
                    await apiClient.adminUpsertAiPrompt(
                      {
                        agent_role: pRole.trim(),
                        version: pVersion.trim(),
                        description: pDesc.trim(),
                        system_prompt: pContent,
                        activate: pActivate,
                      },
                      totpCode
                    );
                  },
                });
              }}
            >
              保存 Prompt 模板
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
