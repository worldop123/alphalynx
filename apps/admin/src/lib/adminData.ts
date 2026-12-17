import { z } from "zod";

export const totpVerifySchema = z.object({
  code: z
    .string()
    .regex(/^\d{6}$/, "请输入 6 位数字 TOTP 验证码"),
});

export const tradingModeEditSchema = z.object({
  maxLeverage: z.coerce.number().min(1).max(20),
  perTradeRiskPct: z.coerce.number().min(0.1).max(10),
  dailyLossCircuitPct: z.coerce.number().min(0.5).max(30),
  maxDrawdownCircuitPct: z.coerce.number().min(1).max(50),
});

export const aiProviderConfigSchema = z.object({
  provider: z.enum([
    "deepseek",
    "qwen",
    "openai",
    "claude",
    "gemini",
    "glm",
    "kimi",
    "minimax",
    "siliconflow",
    "hunyuan",
    "baidu",
    "mimo",
    "agnes",
    "nvidia",
    "cohere",
    "together",
    "local",
  ]),
  baseUrl: z.string().optional(),
  chatModel: z.string().min(2),
  reasonerModel: z.string().min(2),
  apiKey: z.string(),
  timeoutSeconds: z.coerce.number().min(2).max(120),
});

export const radarFilterConfigSchema = z.object({
  minVolume24hUsd: z.coerce.number().min(10_000),
  maxSpreadBps: z.coerce.number().min(1).max(500),
  minDepth2PctUsd: z.coerce.number().min(1000),
  minListingDays: z.coerce.number().min(0).max(365),
});

export interface AdminUserItem {
  id: string;
  email: string;
  role: "super_admin" | "operator" | "support" | "agent" | "user";
  planTier: "free" | "pro" | "elite" | "team";
  status: "active" | "banned";
  totpEnabled: boolean;
  notes: string;
  accountsCount?: number;
  maskedAccounts: Array<{ exchange: string; env: string; maskedKey: string; balanceUsdt: number }>;
  botsCount: number;
  loginLogs: Array<{ time: string; ip: string; location: string; status: string }>;
  inviteTree: { invitedBy: string | null; children: string[] };
}

export interface AdminBotItem {
  id: string;
  name: string;
  userEmail: string;
  exchange: string;
  env: "live" | "demo";
  symbol: string;
  strategyCode: string;
  status: "running" | "paused" | "stopped" | "error" | "circuit_broken";
  anomalyReason: string | null;
  pnlUsdt: number;
  logs: string[];
}

export interface AdminStrategyConfig {
  code: string;
  name: string;
  enabled: boolean;
  sortOrder: number;
  minTier: "free" | "pro" | "elite" | "team";
  allowedModes: string[];
  defaultParamsSummary: string;
  copySummary: string;
  isCustom?: boolean;
}

export interface AdminTradingModeConfig {
  key: string;
  name: string;
  maxLeverage: number;
  perTradeRiskPct: number;
  dailyLossCircuitPct: number;
  maxDrawdownCircuitPct: number;
  allowedStrategies: string[];
}

export interface AdminAuditLogEntry {
  id: string;
  timestamp: string;
  actorEmail: string;
  actorRole: string;
  action: string;
  target: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  totpVerified: boolean;
}

export const INITIAL_ADMIN_USERS: AdminUserItem[] = [
  {
    id: "usr-1001",
    email: "trader.pro@alphalynx.ai",
    role: "user",
    planTier: "pro",
    status: "active",
    totpEnabled: true,
    notes: "高频趋势用户，已验证 IP 白名单",
    maskedAccounts: [
      { exchange: "okx", env: "live", maskedKey: "okx_9f3a****8b21", balanceUsdt: 28420.5 },
      { exchange: "binance", env: "testnet", maskedKey: "bnc_41d8****9c02", balanceUsdt: 10000.0 },
    ],
    botsCount: 4,
    loginLogs: [
      { time: "2026-12-14 01:45Z", ip: "198.51.100.24", location: "SG", status: "success" },
      { time: "2026-12-13 18:10Z", ip: "198.51.100.24", location: "SG", status: "success" },
    ],
    inviteTree: { invitedBy: "agent.vip@alphalynx.ai", children: ["sub.user1@gmail.com", "sub.user2@proton.me"] },
  },
  {
    id: "usr-1002",
    email: "agent.vip@alphalynx.ai",
    role: "agent",
    planTier: "elite",
    status: "active",
    totpEnabled: true,
    notes: "一级渠道代理商（L1 20% / L2 5%）",
    maskedAccounts: [
      { exchange: "okx", env: "demo", maskedKey: "okx_77c1****11ef", balanceUsdt: 50000.0 },
    ],
    botsCount: 2,
    loginLogs: [{ time: "2026-12-14 00:12Z", ip: "203.0.113.88", location: "HK", status: "success" }],
    inviteTree: { invitedBy: null, children: ["trader.pro@alphalynx.ai", "quant.studio@io.dev"] },
  },
  {
    id: "usr-1003",
    email: "risk.alert@demo.io",
    role: "user",
    planTier: "free",
    status: "active",
    totpEnabled: false,
    notes: "曾尝试绑定含提现权限 Key 并被系统阻断",
    maskedAccounts: [],
    botsCount: 1,
    loginLogs: [{ time: "2026-12-13 15:48Z", ip: "192.0.2.55", location: "US", status: "alert_ip" }],
    inviteTree: { invitedBy: null, children: [] },
  },
];

export const INITIAL_ADMIN_BOTS: AdminBotItem[] = [
  {
    id: "bot-001",
    name: "Trend-BTC-Pro",
    userEmail: "trader.pro@alphalynx.ai",
    exchange: "okx",
    env: "live",
    symbol: "BTC/USDT:USDT",
    strategyCode: "trend_following",
    status: "running",
    anomalyReason: null,
    pnlUsdt: 842.5,
    logs: [
      "[02:14:22Z] INFO  oms.fill filled 0.08 BTC @ 93850.0",
      "[02:14:21Z] INFO  risk.shield decision=ALLOW",
    ],
  },
  {
    id: "bot-009",
    name: "Grid-ETH-Breaker",
    userEmail: "quant.studio@io.dev",
    exchange: "binance",
    env: "live",
    symbol: "ETH/USDT:USDT",
    strategyCode: "futures_grid",
    status: "circuit_broken",
    anomalyReason: "触发 3% 日亏损熔断，Lynx Shield 已禁止新开仓并报警",
    pnlUsdt: -312.4,
    logs: [
      "[02:02:11Z] WARN  risk.shield DAILY_LOSS_CIRCUIT_BREAKER triggered (-3.12%)",
      "[02:02:11Z] INFO  oms.cancel_all canceled 8 open grid orders",
    ],
  },
  {
    id: "bot-014",
    name: "Arb-SOL-WsErr",
    userEmail: "agent.vip@alphalynx.ai",
    exchange: "bybit",
    env: "demo",
    symbol: "SOL/USDT:USDT",
    strategyCode: "funding_arbitrage",
    status: "error",
    anomalyReason: "交易所私有流重连超时 > 3 次，等待对账",
    pnlUsdt: 48.2,
    logs: [
      "[01:55:40Z] ERROR stream.ws reconnect attempts=4 backoff=16s",
    ],
  },
];

export const INITIAL_STRATEGIES: AdminStrategyConfig[] = [
  {
    code: "spot_grid",
    name: "现货智能网格",
    enabled: true,
    sortOrder: 1,
    minTier: "free",
    allowedModes: ["conservative", "steady", "balanced"],
    defaultParamsSummary: "grid_count=24, mode=geometric",
    copySummary: "低波动/宽幅震荡区间高抛低吸",
  },
  {
    code: "trend_following",
    name: "多指标趋势跟踪",
    enabled: true,
    sortOrder: 2,
    minTier: "free",
    allowedModes: ["steady", "balanced", "aggressive", "ai_managed"],
    defaultParamsSummary: "entry=supertrend, atr_mult=2.2",
    copySummary: "EMA/Supertrend/Donchian + ATR 移动止盈",
  },
  {
    code: "funding_arbitrage",
    name: "资金费率套利",
    enabled: true,
    sortOrder: 3,
    minTier: "pro",
    allowedModes: ["conservative", "steady", "balanced"],
    defaultParamsSummary: "min_apr_pct=18, close_neg=2",
    copySummary: "现货做多+永续做空 Delta 中性套利",
  },
  {
    code: "market_making",
    name: "Avellaneda-Stoikov 做市（专业版）",
    enabled: true,
    sortOrder: 16,
    minTier: "elite",
    allowedModes: ["aggressive", "custom"],
    defaultParamsSummary: "gamma=0.1, post_only=true",
    copySummary: "专业做市库存厌恶动态双边报价",
  },
];

export const INITIAL_TRADING_MODES: AdminTradingModeConfig[] = [
  { key: "conservative", name: "保守 Conservative", maxLeverage: 1, perTradeRiskPct: 1, dailyLossCircuitPct: 2, maxDrawdownCircuitPct: 8, allowedStrategies: ["spot_grid", "smart_dca", "funding_arbitrage"] },
  { key: "steady", name: "稳健 Steady（默认）", maxLeverage: 3, perTradeRiskPct: 1.5, dailyLossCircuitPct: 3, maxDrawdownCircuitPct: 12, allowedStrategies: ["spot_grid", "smart_dca", "trend_following", "funding_arbitrage"] },
  { key: "balanced", name: "均衡 Balanced", maxLeverage: 5, perTradeRiskPct: 2, dailyLossCircuitPct: 5, maxDrawdownCircuitPct: 18, allowedStrategies: ["futures_grid", "trend_following", "momentum_breakout"] },
  { key: "aggressive", name: "激进 Aggressive", maxLeverage: 10, perTradeRiskPct: 3, dailyLossCircuitPct: 8, maxDrawdownCircuitPct: 25, allowedStrategies: ["all"] },
  { key: "extreme", name: "极限 Extreme（≤200U）", maxLeverage: 20, perTradeRiskPct: 5, dailyLossCircuitPct: 15, maxDrawdownCircuitPct: 40, allowedStrategies: ["all"] },
];

export const INITIAL_AUDIT_LOGS: AdminAuditLogEntry[] = [
  {
    id: "aud-101",
    timestamp: "2026-12-14T01:22:00Z",
    actorEmail: "founder@alphalynx.io",
    actorRole: "super_admin",
    action: "ai.prompt.activate",
    target: "chief_decision_officer:v2.4",
    before: { is_active: false, rollout_pct: 20 },
    after: { is_active: true, rollout_pct: 100 },
    totpVerified: true,
  },
  {
    id: "aud-100",
    timestamp: "2026-12-13T21:10:00Z",
    actorEmail: "ops@alphalynx.io",
    actorRole: "operator",
    action: "radar.blacklist.add",
    target: "LUNA/USDT",
    before: { blacklisted: false },
    after: { blacklisted: true, reason: "流动性不足与下架风险" },
    totpVerified: true,
  },
];
