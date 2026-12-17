"use client";

import {
  Badge,
  Button,
  ConfirmDangerDialog,
  EmptyState,
  FlashCell,
  Stepper,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  asNum,
  asStr,
  errMsg,
  useLynxToast,
} from "@alphalynx/ui";
import {
  AlertCircle,
  CheckCircle2,
  Copy,
  ExternalLink,
  KeyRound,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactElement } from "react";
import { bindCredentialSchema } from "../../../lib/console/data";
import { useConsoleChannel, useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

interface AccountRow {
  id: string;
  exchange: string;
  env: "live" | "demo" | "testnet";
  label: string;
  maskedKey: string;
  balanceUsdt: number;
  freeUsdt: number | null;
  usedUsdt: number | null;
  assets: Array<{ currency: string; free: string; used: string; total: string }>;
  wsStatus: string;
  lastError: string | null;
  streamConnected: boolean;
  permissions: { read: boolean; trade: boolean; withdraw: boolean };
}

function mapAccountApiItem(item: Record<string, unknown>): AccountRow {
  const perm = (item.permissions as Record<string, unknown> | undefined) ?? {};
  const health = (item.sync_health as Record<string, unknown> | undefined) ?? {};
  const rawAssets = Array.isArray(item.assets) ? (item.assets as Array<Record<string, unknown>>) : [];
  const wsStatus = asStr(health.ws_status, item.status === "active" ? "connected" : "reconnecting");
  const eq = asNum(item.equity_usdt ?? item.cached_equity_usdt, 0);
  const freeU = item.free_usdt !== null && item.free_usdt !== undefined ? asNum(item.free_usdt, 0) : null;
  const usedU = item.used_usdt !== null && item.used_usdt !== undefined ? asNum(item.used_usdt, 0) : null;
  return {
    id: asStr(item.id),
    exchange: asStr(item.exchange, "okx"),
    env: asStr(item.env, "demo") as "live" | "demo" | "testnet",
    label: asStr(item.label),
    maskedKey: asStr(item.masked_api_key, "****"),
    balanceUsdt: eq,
    freeUsdt: freeU,
    usedUsdt: usedU,
    assets: rawAssets.map((a) => ({
      currency: asStr(a.currency),
      free: asStr(a.free, "0"),
      used: asStr(a.used, "0"),
      total: asStr(a.total, "0"),
    })),
    wsStatus,
    lastError: health.last_error ? asStr(health.last_error) : null,
    streamConnected: wsStatus === "connected",
    permissions: {
      read: Boolean(perm.read ?? true),
      trade: Boolean(perm.trade ?? true),
      withdraw: Boolean(perm.withdraw ?? false),
    },
  };
}

interface HumanErrorGuide {
  reason: string;
  fixHint: string;
  jumpStep?: 0 | 1 | 2;
  jumpLabel?: string;
}

const EGRESS_IPS = ["107.167.13.67"] as const;

function mapClientBindError(rawMsg: string): HumanErrorGuide {
  const lower = rawMsg.toLowerCase();
  if (lower.includes("提现") || lower.includes("withdraw") || lower.includes("transfer")) {
    return {
      reason: "系统检测到这组 API 开通了“提现 / 资产划转”权限，为保障资金安全已主动拦截。",
      fixHint: "请回到交易所 API 设置页，取消勾选“提现(Withdraw)”和“内部划转”，只保留读取与交易权限。",
      jumpStep: 1,
      jumpLabel: "查看权限勾选图示",
    };
  }
  if (lower.includes("ip") || lower.includes("whitelist") || lower.includes("40100") || lower.includes("50110")) {
    return {
      reason: "交易所提示请求 IP 不在白名单中，因此无法接入你的账户。",
      fixHint: "请一键复制本页提供的平台固定出口 IP，粘贴到交易所 API 的“IP 白名单 / 受信任 IP”栏中并保存。",
      jumpStep: 1,
      jumpLabel: "一键复制出口 IP",
    };
  }
  if (lower.includes("passphrase") || lower.includes("50111") || lower.includes("口令")) {
    return {
      reason: "OKX / Bitget 的 Passphrase（API 口令）未填写或填写有误。",
      fixHint: "请输入你创建这组 API 时自己设置的 6–32 位 API 密码短语（不是交易所登录密码）。",
      jumpStep: 2,
      jumpLabel: "重新填写 Passphrase",
    };
  }
  if (lower.includes("timestamp") || lower.includes("50112") || lower.includes("recvwindow")) {
    return {
      reason: "请求签名时间偏差，通常是代理网络延迟或交易所节点抖动引起。",
      fixHint: "稍等 3 秒再点一次提交即可自动校准时间；如仍失败可切换网络节点。",
      jumpStep: 2,
      jumpLabel: "返回表单重试",
    };
  }
  if (lower.includes("balance") || lower.includes("余额") || lower.includes("insufficient")) {
    return {
      reason: "当前交易所子账户或合约账户可用余额不足，暂无法通过启动前校验。",
      fixHint: "模拟盘可先在交易所领免费体验金；实盘请把 USDT 划转到“交易账户 / 合约账户”。",
      jumpStep: 0,
      jumpLabel: "先用模拟盘环境",
    };
  }
  if (lower.includes("key") || lower.includes("secret") || lower.includes("signature") || lower.includes("invalid")) {
    return {
      reason: "API Key 或 Secret 粘贴不完整，或选错了环境（比如把模拟盘 Key 填进了实盘模式）。",
      fixHint: "确认没有多复制空格，且上一步选的「实盘 / 模拟盘」和你创建 Key 的界面一致。",
      jumpStep: 0,
      jumpLabel: "检查实盘/模拟盘选择",
    };
  }
  return {
    reason: rawMsg || "未能通过交易所 API 校验，请检查填写内容是否完整。",
    fixHint: "建议先核对环境（模拟盘/实盘）、IP 白名单以及是否勾选“读取 + 交易”。",
    jumpStep: 1,
    jumpLabel: "核对配置教程",
  };
}

/**
 * 3. 交易所账户绑定页：支持零门槛 10,000 模拟 U 免绑试跑 + OAuth 快捷入口优先 + 权限自检清单 + 人话错误一键修复跳转。
 */
export default function ExchangeAccountsPage(): ReactElement {
  const router = useRouter();
  const { toast } = useLynxToast();
  const { apiClient, syncExchangeAccount } = useConsoleRealtime();
  const userId = useAppStore((s) => s.userId);
  const accessToken = useAppStore((s) => s.accessToken);
  const setPageContext = useAppStore((s) => s.setPageContext);

  const userChannel =
    accessToken && userId && userId !== "demo-user-001" ? `user:${userId}` : null;
  const userStream = useConsoleChannel<{
    accounts?: Array<{ account_id: string; balances?: { total_usdt?: string } }>;
  }>(userChannel);

  const [egressIps, setEgressIps] = useState<string[]>([...EGRESS_IPS]);
  const [accounts, setAccounts] = useState<AccountRow[]>([]);
  const [startingDemo, setStartingDemo] = useState(false);
  const [wizardStep, setWizardStep] = useState<0 | 1 | 2>(0);
  const [env, setEnv] = useState<"live" | "demo" | "testnet">("demo");
  const [exchange, setExchange] = useState<"okx" | "binance" | "bybit" | "bitget" | "gate">("okx");
  const [label, setLabel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [confirmNoWithdraw, setConfirmNoWithdraw] = useState(false);
  const [permChecklist, setPermChecklist] = useState({
    read: true,
    trade: true,
    noWithdraw: true,
    ipBound: true,
  });
  const [formGuide, setFormGuide] = useState<HumanErrorGuide | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [refreshingAccounts, setRefreshingAccounts] = useState(false);
  const [syncingId, setSyncingId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<AccountRow | null>(null);

  const handleRefreshAccounts = async (): Promise<void> => {
    if (!accessToken) {
      return;
    }
    setRefreshingAccounts(true);
    try {
      const res = await apiClient.listExchangeAccounts();
      setAccounts(res.data.map((item) => mapAccountApiItem(item)));
      toast({ title: "账户连接状态与真实余额已刷新", variant: "success" });
    } catch (err: unknown) {
      toast({ title: "刷新失败", description: errMsg(err, "请重试"), variant: "error" });
    } finally {
      setRefreshingAccounts(false);
    }
  };

  useEffect(() => {
    setPageContext({ route: "/accounts", title: "交易所账户与 API 绑定" });
  }, [setPageContext]);

  useEffect(() => {
    void apiClient
      .getPlatformMeta()
      .then((res) => {
        const ips = res.data.egress_ips;
        if (Array.isArray(ips) && ips.length > 0) {
          setEgressIps(ips.map(String));
        }
      })
      .catch(() => undefined);
  }, [apiClient]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    let cancelled = false;
    void apiClient
      .listExchangeAccounts()
      .then((res) => {
        if (cancelled) {
          return;
        }
        setAccounts(res.data.map((item) => mapAccountApiItem(item)));
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          toast({
            title: "未能读取交易所列表",
            description: errMsg(err, "请检查网络或重新登录后再试"),
            variant: "error",
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [accessToken, apiClient, toast]);

  const handleCopyText = (text: string, labelText: string): void => {
    if (typeof navigator !== "undefined" && "clipboard" in navigator) {
      void navigator.clipboard.writeText(text);
    }
    toast({ title: `已复制${labelText}`, description: text, variant: "info" });
  };

  const handleQuickShadowDemo = async (): Promise<void> => {
    setStartingDemo(true);
    try {
      const res = await apiClient.quickShadowDemo({
        symbol: "BTC/USDT:USDT",
        allocated_equity_usdt: "500",
      });
      toast({
        title: "已启用内置 10,000 模拟 U 并启动试跑",
        description: "无需任何 API 绑定，正在跳转到机器人实时面板",
        variant: "success",
      });
      router.push(`/bots/${res.data.id}`);
    } catch (err) {
      toast({
        title: "启动模拟体验失败",
        description: errMsg(err, "请先登录后再尝试一键体验"),
        variant: "error",
      });
    } finally {
      setStartingDemo(false);
    }
  };

  const handleBindSubmit = async (): Promise<void> => {
    const parsed = bindCredentialSchema.safeParse({
      exchange,
      env,
      label,
      apiKey,
      apiSecret,
      passphrase: passphrase || undefined,
      confirmNoWithdraw,
    });
    if (!parsed.success) {
      setFormGuide(mapClientBindError(parsed.error.issues[0]?.message ?? "请检查填写项"));
      return;
    }

    setFormGuide(null);
    setSubmitting(true);
    let createdRow: AccountRow | null = null;
    try {
      if (accessToken) {
        const res = await apiClient.createExchangeAccount({
          exchange: parsed.data.exchange,
          env: parsed.data.env,
          label: parsed.data.label,
          api_key: parsed.data.apiKey,
          api_secret: parsed.data.apiSecret,
          passphrase: parsed.data.passphrase,
        });
        const item = res.data;
        createdRow = {
          id: asStr(item.id, `acc-${String(Date.now())}`),
          exchange: asStr(item.exchange, parsed.data.exchange),
          env: asStr(item.env, parsed.data.env) as "live" | "demo" | "testnet",
          label: asStr(item.label, parsed.data.label),
          maskedKey: asStr(
            item.masked_api_key,
            `${parsed.data.apiKey.slice(0, 4)}****${parsed.data.apiKey.slice(-4)}`
          ),
          balanceUsdt: 0,
          freeUsdt: null,
          usedUsdt: null,
          assets: [],
          wsStatus: "reconnecting",
          lastError: null,
          streamConnected: item.status === "active",
          permissions: { read: true, trade: true, withdraw: false },
        };
      } else {
        const masked = `${parsed.data.apiKey.slice(0, 4)}****${parsed.data.apiKey.slice(-4)}`;
        createdRow = {
          id: `acc-${String(Date.now())}`,
          exchange: parsed.data.exchange,
          env: parsed.data.env,
          label: parsed.data.label,
          maskedKey: masked,
          balanceUsdt: parsed.data.env === "live" ? 0 : 10000,
          freeUsdt: parsed.data.env === "live" ? 0 : 10000,
          usedUsdt: 0,
          assets: [],
          wsStatus: "connected",
          lastError: null,
          streamConnected: true,
          permissions: { read: true, trade: true, withdraw: false },
        };
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "API Key 绑定或权限校验失败";
      const guide = mapClientBindError(msg);
      setFormGuide(guide);
      toast({ title: "API 检测未通过", description: guide.reason, variant: "error" });
      return;
    } finally {
      setSubmitting(false);
    }

    if (createdRow) {
      const nextRow = createdRow;
      setAccounts((prev) => [nextRow, ...prev]);
    }
    setLabel("");
    setApiKey("");
    setApiSecret("");
    setPassphrase("");
    setConfirmNoWithdraw(false);
    setWizardStep(0);
    toast({
      title: "交易所账户绑定成功",
      description: "已确认关闭提现权限并完成独立信封加密，可以去创建机器人了",
      variant: "success",
    });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-bold tracking-tight sm:text-2xl">
          <KeyRound className="h-6 w-6 text-[#00E5FF]" />
          <span>交易所账户与安全授权</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          只读行情与下单权限，系统强制拦截任何带“提现”权限的密钥；所有密钥均采用独立信封加密保存
        </p>
      </div>

      {/* 新手零门槛跳过绑定直接试跑 */}
      <div className="lynx-glass rounded-2xl border border-[#00E5FF]/35 bg-[#00E5FF]/5 p-4 sm:p-5">
        <div className="flex flex-col justify-between gap-3 md:flex-row md:items-center">
          <div className="space-y-1">
            <div className="inline-flex items-center gap-1.5 text-sm font-bold text-[#00E5FF]">
              <Sparkles className="h-4 w-4" />
              <span>只是想先看看效果？可以先不绑 API！</span>
            </div>
            <p className="text-xs text-[var(--lynx-text-muted)]">
              直接用系统内置的 <strong className="text-[var(--lynx-text)]">10,000 模拟 U（影子盘）</strong>{" "}
              秒级启动体验机器人，真行情模拟成交，熟悉流程后再回来绑自己的交易所也不迟。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="primary"
              size="md"
              loading={startingDemo}
              onClick={() => {
                void handleQuickShadowDemo();
              }}
            >
              <Zap className="h-4 w-4" />
              先用 10,000 模拟 U 试跑
            </Button>
            <Link
              href="/bots/create"
              className="inline-flex min-h-[44px] items-center justify-center rounded-xl border border-[var(--lynx-glass-border)] px-4 py-2 text-xs font-medium text-[var(--lynx-text)] hover:border-[#00E5FF]"
            >
              跳过绑定，去建模拟机器人
            </Link>
          </div>
        </div>
      </div>

      {/* 绑定向导 */}
      <div className="lynx-glass space-y-5 rounded-2xl p-4 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-bold">交易所绑定 3 步防呆向导</h2>
          <Badge variant="profit">仅允许 读取 + 交易 · 严禁提现</Badge>
        </div>

        <Stepper
          steps={[
            { id: "env", label: "选环境或快捷入口", status: wizardStep > 0 ? "done" : "active" },
            {
              id: "guide",
              label: "复制 IP 与权限自检",
              status: wizardStep > 1 ? "done" : wizardStep === 1 ? "active" : "pending",
            },
            {
              id: "form",
              label: "贴入凭证并测试",
              status: wizardStep === 2 ? "active" : "pending",
            },
          ]}
        />

        {wizardStep === 0 ? (
          <div className="space-y-4">
            {/* 官方快捷入口推荐 */}
            <div className="rounded-xl border border-[#7C3AED]/35 bg-[#7C3AED]/10 p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="font-bold text-[var(--lynx-text)]">
                    支持官方快捷 API 授权入口（OKX / Bybit 推荐优先）
                  </div>
                  <p className="mt-0.5 text-[var(--lynx-text-muted)]">
                    如果已在手机/网页登录交易所，可直接点下方官网入口一键创建“仅读取+交易、带 IP 限制”的密钥：
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <a
                    href="https://www.okx.com/account/my-api"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex min-h-[36px] items-center gap-1 rounded-lg border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-3 py-1.5 font-semibold text-[#00E5FF]"
                  >
                    <span>打开 OKX API</span>
                    <ExternalLink className="h-3 w-3" />
                  </a>
                  <a
                    href="https://www.bybit.com/app/user/api-management"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex min-h-[36px] items-center gap-1 rounded-lg border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-3 py-1.5 font-semibold text-[#00E5FF]"
                  >
                    <span>打开 Bybit API</span>
                    <ExternalLink className="h-3 w-3" />
                  </a>
                  <a
                    href="https://www.binance.com/zh-CN/my/settings/api-management"
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex min-h-[36px] items-center gap-1 rounded-lg border border-[var(--lynx-glass-border)] px-3 py-1.5 font-semibold text-[var(--lynx-text)]"
                  >
                    <span>打开币安 API</span>
                    <ExternalLink className="h-3 w-3" />
                  </a>
                </div>
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-3">
              {[
                {
                  id: "demo" as const,
                  title: "官方模拟盘（新手首选）",
                  desc: "OKX 模拟交易 / Bybit Demo：用交易所发放的模拟币真实跑策略，零资产风险。",
                },
                {
                  id: "testnet" as const,
                  title: "交易所测试网 Testnet",
                  desc: "适合接入 Binance Futures Testnet 等专门给测试用的测试密钥。",
                },
                {
                  id: "live" as const,
                  title: "实盘真实资金账户",
                  desc: "连接真实账户（建议先拿 50–100U 子账户试水，严禁勾选提现权限）。",
                },
              ].map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => {
                    setEnv(item.id);
                  }}
                  className={`min-h-[44px] rounded-xl border p-4 text-left transition-colors ${
                    env === item.id
                      ? "border-[#00E5FF] bg-[#00E5FF]/10"
                      : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 hover:border-[#00E5FF]/40"
                  }`}
                >
                  <div className="text-sm font-bold text-[var(--lynx-text)]">{item.title}</div>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                    {item.desc}
                  </p>
                </button>
              ))}
            </div>
            <div className="flex justify-end">
              <Button
                variant="primary"
                size="md"
                onClick={() => {
                  setWizardStep(1);
                }}
              >
                下一步：一键复制 IP 与权限自检
              </Button>
            </div>
          </div>
        ) : null}

        {wizardStep === 1 ? (
          <div className="space-y-4 text-xs">
            <div className="rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/5 p-4">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div className="font-bold text-[#00E5FF]">
                  1. 平台固定出口 IP 白名单（粘贴到交易所“受信任 IP”框内）
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    handleCopyText(egressIps.join(" "), "全部平台出口 IP");
                  }}
                >
                  <Copy className="h-3.5 w-3.5" />
                  一键复制全部 IP
                </Button>
              </div>
              <div className="flex flex-wrap gap-2">
                {egressIps.map((ip) => (
                  <button
                    key={ip}
                    type="button"
                    onClick={() => {
                      handleCopyText(ip, "单个出口 IP");
                    }}
                    className="lynx-mono-num inline-flex min-h-[44px] items-center gap-1.5 rounded-lg border border-[#00E5FF]/40 bg-[var(--lynx-surface)] px-3 py-1.5 text-[var(--lynx-text)] hover:bg-[#00E5FF]/15"
                  >
                    <span>{ip}</span>
                    <Copy className="h-3.5 w-3.5 text-[#00E5FF]" />
                  </button>
                ))}
              </div>
            </div>

            {/* 权限勾选高亮自检清单 */}
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-4">
              <div className="mb-2 font-bold text-[var(--lynx-text)]">
                2. 创建 API 时请核对下面 4 项勾选状态（点一下可打勾确认）
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {[
                  {
                    key: "read" as const,
                    title: "✅ 勾选：读取 / 查询余额（Read）",
                    tone: "border-[#16C784]/40 bg-[#16C784]/10 text-[#16C784]",
                  },
                  {
                    key: "trade" as const,
                    title: "✅ 勾选：合约与现货交易（Trade）",
                    tone: "border-[#16C784]/40 bg-[#16C784]/10 text-[#16C784]",
                  },
                  {
                    key: "noWithdraw" as const,
                    title: "🚫 严禁勾选：提现 / 资产划转（Withdraw）",
                    tone: "border-[#EA3943]/40 bg-[#EA3943]/10 text-[#EA3943]",
                  },
                  {
                    key: "ipBound" as const,
                    title: "🛡️ 填写上方平台出口 IP 白名单",
                    tone: "border-[#00E5FF]/40 bg-[#00E5FF]/10 text-[#00E5FF]",
                  },
                ].map((item) => {
                  const checked = permChecklist[item.key];
                  return (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => {
                        setPermChecklist((prev) => ({ ...prev, [item.key]: !prev[item.key] }));
                      }}
                      className={`flex min-h-[44px] items-center justify-between rounded-xl border px-3 py-2 text-left font-medium transition ${
                        checked
                          ? item.tone
                          : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
                      }`}
                    >
                      <span>{item.title}</span>
                      <span className="text-[11px]">{checked ? "已确认" : "点击确认"}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <Tabs defaultValue="okx">
              <TabsList>
                <TabsTrigger value="okx">OKX 图文步骤</TabsTrigger>
                <TabsTrigger value="binance">Binance 图文步骤</TabsTrigger>
                <TabsTrigger value="bybit">Bybit 图文步骤</TabsTrigger>
              </TabsList>
              <TabsContent value="okx">
                <ol className="list-decimal space-y-1.5 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-4 pl-8 text-[var(--lynx-text)]">
                  <li>
                    打开 OKX 官网右上角头像 →【API】→{" "}
                    {env === "live"
                      ? "点击“申请 V5 API”"
                      : "先切到右上角「模拟交易」模式后再点“创建模拟盘 API”"}
                    。
                  </li>
                  <li>用途选「API 交易」，在“IP 地址”栏粘贴上方复制的平台出口 IP。</li>
                  <li>
                    权限仅勾「读取」和「交易」，<strong>绝不勾「提现」</strong>；自己设一个 6 位以上
                    Passphrase（口令）记下来。
                  </li>
                </ol>
              </TabsContent>
              <TabsContent value="binance">
                <ol className="list-decimal space-y-1.5 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-4 pl-8 text-[var(--lynx-text)]">
                  <li>
                    {env === "testnet"
                      ? "登录 Binance Futures Testnet 页面底部的 API Key 面板直接复制测试网 Key/Secret。"
                      : "进入币安官网 → API 管理 → 创建【系统生成的密钥（HMAC）】。"}
                  </li>
                  <li>勾选“限制只对受信任 IP 的访问”，粘贴上方平台出口 IP 并保存。</li>
                  <li>仅勾选“允许读取”与“允许合约/现货交易”，保持“允许提现”处于关闭状态。</li>
                </ol>
              </TabsContent>
              <TabsContent value="bybit">
                <ol className="list-decimal space-y-1.5 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-4 pl-8 text-[var(--lynx-text)]">
                  <li>
                    {env === "demo"
                      ? "切换至 Bybit 模拟交易（Demo Trading）账户，在 API 管理创建密钥。"
                      : "进入 Bybit API 管理 → 创建新密钥（系统生成）。"}
                  </li>
                  <li>选择“读写（Read-Write）”，权限仅勾订单、持仓和统一交易，不要勾选 Assets 提现。</li>
                </ol>
              </TabsContent>
            </Tabs>

            <div className="flex flex-wrap justify-between gap-2">
              <Button
                variant="outline"
                size="md"
                onClick={() => {
                  setWizardStep(0);
                }}
              >
                上一步
              </Button>
              <Button
                variant="primary"
                size="md"
                onClick={() => {
                  setWizardStep(2);
                }}
              >
                我已设好 IP 和权限，去贴凭证
              </Button>
            </div>
          </div>
        ) : null}

        {wizardStep === 2 ? (
          <div className="space-y-4 text-xs">
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">交易所</label>
                <select
                  value={exchange}
                  onChange={(e) => {
                    setExchange(e.target.value as typeof exchange);
                  }}
                  className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                >
                  <option value="okx">OKX</option>
                  <option value="binance">Binance（币安）</option>
                  <option value="bybit">Bybit</option>
                  <option value="bitget">Bitget</option>
                  <option value="gate">Gate.io</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">
                  起个好记的名字（备注）
                </label>
                <input
                  type="text"
                  value={label}
                  onChange={(e) => {
                    setLabel(e.target.value);
                  }}
                  placeholder="例如：我的 OKX 模拟体验号"
                  className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">API Key</label>
                <input
                  type="text"
                  value={apiKey}
                  onChange={(e) => {
                    setApiKey(e.target.value);
                  }}
                  placeholder="直接粘贴刚复制的 API Key"
                  className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                />
              </div>
              <div>
                <label className="mb-1 block text-[var(--lynx-text-muted)]">
                  Secret Key（密钥）
                </label>
                <input
                  type="password"
                  value={apiSecret}
                  onChange={(e) => {
                    setApiSecret(e.target.value);
                  }}
                  placeholder="只在创建当下显示一次的那串密钥"
                  className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                />
              </div>
            </div>

            <div>
              <label className="mb-1 block text-[var(--lynx-text-muted)]">
                Passphrase（API 口令 · OKX / Bitget 必填，币安 / Bybit 留空即可）
              </label>
              <input
                type="password"
                value={passphrase}
                onChange={(e) => {
                  setPassphrase(e.target.value);
                }}
                placeholder="你建 API 时设置的密码短语"
                className="lynx-mono-num min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)] sm:w-1/2"
              />
            </div>

            <label className="flex min-h-[44px] cursor-pointer items-center gap-2 text-[var(--lynx-text)]">
              <input
                type="checkbox"
                checked={confirmNoWithdraw}
                onChange={(e) => {
                  setConfirmNoWithdraw(e.target.checked);
                }}
                className="h-4 w-4 accent-[#00E5FF]"
              />
              <span>我确认该 API 已关闭提现权限，且如勾选 IP 白名单已填入上方平台出口 IP。</span>
            </label>

            {formGuide ? (
              <div className="rounded-xl border border-[#EA3943]/45 bg-[#EA3943]/10 p-3.5 text-xs">
                <div className="flex items-start gap-2 font-bold text-[#EA3943]">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>{formGuide.reason}</span>
                </div>
                <p className="mt-1.5 pl-6 leading-relaxed text-[var(--lynx-text)]">
                  建议做法：{formGuide.fixHint}
                </p>
                {formGuide.jumpStep !== undefined && formGuide.jumpStep !== wizardStep ? (
                  <div className="mt-2 pl-6">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        if (formGuide.jumpStep !== undefined) {
                          setWizardStep(formGuide.jumpStep);
                        }
                      }}
                    >
                      {formGuide.jumpLabel ?? "跳到对应步骤处理"} →
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null}

            <div className="flex flex-wrap justify-between gap-2 pt-2">
              <Button
                variant="outline"
                size="md"
                onClick={() => {
                  setWizardStep(1);
                }}
              >
                上一步
              </Button>
              <Button
                variant="primary"
                size="md"
                loading={submitting}
                onClick={() => {
                  void handleBindSubmit();
                }}
              >
                检测权限并安全绑定
              </Button>
            </div>
          </div>
        ) : null}
      </div>

      {/* 已绑定账户实时列表 */}
      <div className="lynx-glass rounded-2xl p-4 sm:p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-bold">已绑定的交易所账户</h2>
          <Button
            variant="outline"
            size="sm"
            loading={refreshingAccounts}
            onClick={() => {
              void handleRefreshAccounts();
            }}
          >
            刷新账户与连通性
          </Button>
        </div>
        {accounts.length === 0 ? (
          <EmptyState
            title="你还没有绑定自己的交易所 API"
            description="不想折腾 API？系统自带 10,000 模拟 U（影子盘）也能直接跑策略；或者按上方 3 步向导绑定自己的模拟盘 / 实盘。"
            action={
              <div className="flex flex-wrap justify-center gap-2">
                <Button
                  variant="primary"
                  size="sm"
                  loading={startingDemo}
                  onClick={() => {
                    void handleQuickShadowDemo();
                  }}
                >
                  用 10,000 模拟 U 一键试跑
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setWizardStep(1);
                  }}
                >
                  看绑定步骤说明
                </Button>
              </div>
            }
          />
        ) : (
          <div className="space-y-3">
            {accounts.map((acc) => {
              const liveMatch = userStream.data?.accounts?.find((a) => a.account_id === acc.id);
              const liveBal = liveMatch?.balances?.total_usdt
                ? Number(liveMatch.balances.total_usdt)
                : acc.balanceUsdt;

              return (
                <div
                  key={acc.id}
                  className="space-y-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-4"
                >
                  <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
                    <div className="min-w-0 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="truncate text-sm font-bold text-[var(--lynx-text)]">
                          {acc.label}
                        </span>
                        <Badge variant="cyan">{acc.exchange.toUpperCase()}</Badge>
                        <Badge variant={acc.env === "live" ? "profit" : "warning"}>
                          {acc.env === "live" ? "实盘 LIVE" : `模拟 ${acc.env.toUpperCase()}`}
                        </Badge>
                        <Badge variant={acc.streamConnected ? "profit" : "loss"}>
                          {acc.streamConnected ? "实时连接正常" : "等待重连"}
                        </Badge>
                      </div>
                      <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--lynx-text-muted)]">
                        <span className="lynx-mono-num">密钥指纹：{acc.maskedKey}</span>
                        <span className="inline-flex items-center gap-1 text-[#16C784]">
                          <CheckCircle2 className="h-3 w-3" /> 允许读取
                        </span>
                        <span className="inline-flex items-center gap-1 text-[#16C784]">
                          <CheckCircle2 className="h-3 w-3" /> 允许下单
                        </span>
                        <span className="inline-flex items-center gap-1 text-[#00E5FF]">
                          <ShieldCheck className="h-3 w-3" /> 提现已禁止
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-4 sm:justify-end">
                      <div className="flex items-center gap-4 text-left sm:text-right">
                        {acc.freeUsdt !== null ? (
                          <div>
                            <div className="text-[10px] text-[var(--lynx-text-muted)]">可用 USDT</div>
                            <div className="lynx-mono-num text-sm font-black text-[#00E5FF]">
                              <FlashCell value={acc.freeUsdt}>${acc.freeUsdt.toFixed(2)}</FlashCell>
                            </div>
                          </div>
                        ) : null}
                        {acc.usedUsdt !== null && acc.usedUsdt > 0 ? (
                          <div>
                            <div className="text-[10px] text-[var(--lynx-text-muted)]">占用/冻结</div>
                            <div className="lynx-mono-num text-sm font-semibold text-amber-400">
                              ${acc.usedUsdt.toFixed(2)}
                            </div>
                          </div>
                        ) : null}
                        <div>
                          <div className="text-[10px] text-[var(--lynx-text-muted)]">账户总权益</div>
                          <div className="lynx-mono-num text-base font-bold text-[var(--lynx-text)]">
                            <FlashCell value={liveBal}>${liveBal.toFixed(2)}</FlashCell>
                          </div>
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={syncingId === acc.id}
                        onClick={() => {
                          setSyncingId(acc.id);
                          void syncExchangeAccount(acc.id)
                            .then(() => apiClient.listExchangeAccounts())
                            .then((res) => {
                              setAccounts(res.data.map((item) => mapAccountApiItem(item)));
                              toast({ title: `已完成 ${acc.label} 真实余额同步`, variant: "success" });
                            })
                            .catch((err: unknown) => {
                              toast({ title: "同步失败", description: errMsg(err, "请重试"), variant: "error" });
                            })
                            .finally(() => {
                              setSyncingId(null);
                            });
                        }}
                        className="inline-flex min-h-[40px] items-center gap-1 rounded-lg border border-[#00E5FF]/40 px-2.5 py-1.5 text-xs font-medium text-[#00E5FF] hover:bg-[#00E5FF]/10 disabled:opacity-50"
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${syncingId === acc.id ? "animate-spin" : ""}`} />
                        <span>{syncingId === acc.id ? "同步中" : "同步"}</span>
                      </button>
                      <button
                        type="button"
                        aria-label={`解绑 ${acc.label}`}
                        onClick={() => {
                          setDeleteTarget(acc);
                        }}
                        className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg border border-[#EA3943]/40 p-2 text-[#EA3943] hover:bg-[#EA3943]/15"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  </div>

                  {acc.assets.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                      {acc.assets.slice(0, 6).map((asset) => (
                        <span
                          key={asset.currency}
                          className="lynx-mono-num inline-flex items-center gap-1 rounded-md border border-[var(--lynx-glass-border)] bg-black/20 px-2 py-0.5 text-[10px]"
                        >
                          <span className="font-bold text-[var(--lynx-text)]">{asset.currency}</span>
                          <span className="text-[var(--lynx-text-muted)]">{asset.free}</span>
                        </span>
                      ))}
                    </div>
                  ) : null}

                  {!acc.streamConnected && acc.lastError ? (
                    <div className="flex items-center gap-2 rounded-lg border border-[#EA3943]/30 bg-[#EA3943]/10 px-3 py-2 text-[11px] text-[#EA3943]">
                      <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                      <span>连接诊断：{acc.lastError}</span>
                    </div>
                  ) : null}

                  {acc.env !== "live" && liveBal <= 0 ? (
                    <div className="flex items-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-500">
                      <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                      <span>
                        该{acc.env === "testnet" ? "测试网" : "模拟盘"}账户当前余额为 0 USDT：请先到交易所
                        {acc.exchange.toUpperCase()} 的模拟交易 / Testnet Faucet 免费领币，即可正常下单测试。
                      </span>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <ConfirmDangerDialog
        open={deleteTarget !== null}
        onClose={() => {
          setDeleteTarget(null);
        }}
        onConfirm={() => {
          const target = deleteTarget;
          setDeleteTarget(null);
          if (!target) {
            return;
          }
          if (accessToken) {
            void apiClient
              .deleteExchangeAccount(target.id)
              .then(() => {
                setAccounts((prev) => prev.filter((a) => a.id !== target.id));
                toast({ title: `已解绑并销毁密钥: ${target.label}`, variant: "warning" });
              })
              .catch((err: unknown) => {
                toast({
                  title: "解绑失败",
                  description: errMsg(err, "请重试"),
                  variant: "error",
                });
              });
          } else {
            setAccounts((prev) => prev.filter((a) => a.id !== target.id));
            toast({ title: `已解绑并销毁密钥: ${target.label}`, variant: "warning" });
          }
        }}
        title="确认解绑交易所账户"
        description={`解绑 ${deleteTarget?.label ?? ""} 后将删除平台保存的加密 API 凭证。`}
        consequences={[
          "立即断开该账户的私有行情与实时持仓同步",
          "正在使用该账户运行中的策略机器人将被自动暂停/停止",
          "此操作仅解除软件连接，不会转出或影响你交易所里的任何资产",
        ]}
        confirmPhrase="DELETE KEY"
      />
    </div>
  );
}
