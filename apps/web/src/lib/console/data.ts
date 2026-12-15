import { z } from "zod";

export const bindCredentialSchema = z.object({
  exchange: z.enum(["okx", "binance", "bybit", "bitget", "gate"]),
  env: z.enum(["live", "demo", "testnet"]),
  label: z.string().min(2, "请输入至少 2 个字符的账户标签").max(40, "标签不能超过 40 个字符"),
  apiKey: z.string().min(12, "API Key 长度过短"),
  apiSecret: z.string().min(12, "API Secret 长度过短"),
  passphrase: z.string().optional(),
  confirmNoWithdraw: z.literal(true, {
    error: "请确认已关闭提现权限并仅授予读取+交易权限",
  }),
});

export const createBotSchema = z.object({
  accountId: z.string().min(1, "请选择交易所账户"),
  marketType: z.enum(["spot", "linear_perp", "inverse_perp", "delivery", "option"]),
  tradingMode: z.enum([
    "conservative",
    "steady",
    "balanced",
    "aggressive",
    "extreme",
    "ai_managed",
    "custom",
  ]),
  strategyCode: z.string().min(1, "请选择策略"),
  symbol: z.string().min(3, "请选择交易对"),
  allocatedCapitalUsdt: z.coerce
    .number()
    .min(20, "最低建议分配资金 20 USDT")
    .max(1_000_000, "单机器人上限 1,000,000 USDT"),
  acceptRiskAck: z.literal(true, {
    error: "请确认已阅读风险提示与熔断机制",
  }),
});

export const backtestSchema = z.object({
  exchange: z.enum(["okx", "binance", "bybit"]),
  symbol: z.string().min(3, "请输入交易对"),
  strategyCode: z.string().min(1, "请选择策略"),
  timeframe: z.enum(["1m", "5m", "15m", "1h", "4h", "1d"]),
  days: z.coerce.number().min(7, "至少回测 7 天").max(730, "最多支持 730 天历史回测"),
  initialCapitalUsdt: z.coerce.number().min(100, "初始资金至少 100 USDT"),
  feeRateBps: z.coerce.number().min(0).max(50),
  slippageBps: z.coerce.number().min(0).max(100),
});

export const alertRuleSchema = z.object({
  symbol: z.string().min(3),
  condition: z.enum(["score_gt", "price_above", "price_below", "funding_gt"]),
  threshold: z.coerce.number(),
  channel: z.enum(["web_push", "email", "telegram"]),
});

export const securityPasswordSchema = z
  .object({
    currentPassword: z.string().min(8, "当前密码至少 8 位"),
    newPassword: z.string().min(10, "新密码需至少 10 位并包含大小写与数字"),
    confirmPassword: z.string(),
  })
  .refine((val) => val.newPassword === val.confirmPassword, {
    error: "两次输入的新密码不一致",
    path: ["confirmPassword"],
  });

export const preferencesSchema = z.object({
  timezone: z.string().min(2),
  locale: z.enum(["zh-CN", "en", "zh-TW"]),
  notifyOrders: z.boolean(),
  notifyRisk: z.boolean(),
  notifyRadar: z.boolean(),
  notifyDigest: z.boolean(),
});

export interface StrategyParamField {
  key: string;
  label: string;
  type: "number" | "select";
  defaultValue: string | number;
  min?: number;
  max?: number;
  options?: string[];
  tooltip: string;
}

export interface StrategyCatalogItem {
  code: string;
  name: string;
  batch: "MVP" | "第二批" | "期权与进阶";
  category: string;
  riskLevel: "低" | "中" | "中高" | "高";
  markets: string[];
  minCapitalUsdt: number;
  regime: string;
  allowedModes: string[];
  description: string;
  principleSteps: string[];
  sampleBacktest: {
    returnPct: number;
    annualizedPct: number;
    maxDrawdownPct: number;
    sharpe: number;
    winRatePct: number;
  };
  paramSchema: StrategyParamField[];
}

export const ALL_17_STRATEGIES: StrategyCatalogItem[] = [
  {
    code: "spot_grid",
    name: "spot_grid · 现货智能网格",
    batch: "MVP",
    category: "网格做市",
    riskLevel: "低",
    markets: ["现货"],
    minCapitalUsdt: 100,
    regime: "宽幅震荡行情",
    allowedModes: ["conservative", "steady", "balanced", "ai_managed"],
    description: "等差/等比价格区间挂单低吸高抛，支持区间外停止或上移及无限网格。",
    principleSteps: ["划分价格上下限网格", "低买高卖赚取区间价差", "突破区间按配置止损或平移"],
    sampleBacktest: { returnPct: 24.6, annualizedPct: 21.8, maxDrawdownPct: 6.2, sharpe: 1.92, winRatePct: 68.4 },
    paramSchema: [
      { key: "lower_price", label: "区间下限 (USDT)", type: "number", defaultValue: 82000, min: 1, tooltip: "网格最低买入挂单边界" },
      { key: "upper_price", label: "区间上限 (USDT)", type: "number", defaultValue: 104000, min: 1, tooltip: "网格最高卖出止盈边界" },
      { key: "grid_count", label: "网格数量", type: "number", defaultValue: 24, min: 3, max: 150, tooltip: "推荐 15-40 格平衡手续费" },
      { key: "grid_mode", label: "间距模式", type: "select", defaultValue: "geometric", options: ["arithmetic", "geometric"], tooltip: "大波动币种推荐等比 geometric" },
    ],
  },
  {
    code: "futures_grid",
    name: "futures_grid · 合约双向网格",
    batch: "MVP",
    category: "衍生品网格",
    riskLevel: "中高",
    markets: ["U本位永续", "币本位合约"],
    minCapitalUsdt: 150,
    regime: "趋势震荡",
    allowedModes: ["balanced", "aggressive", "custom"],
    description: "支持做多/做空/中性三种方向，强制配置区间外止损以防单边爆仓。",
    principleSteps: ["选定做多/做空/中性方向", "挂出双向限价网格", "触及区间外止损线立即平仓"],
    sampleBacktest: { returnPct: 58.1, annualizedPct: 48.2, maxDrawdownPct: 15.7, sharpe: 1.59, winRatePct: 61.2 },
    paramSchema: [
      { key: "direction", label: "合约方向", type: "select", defaultValue: "neutral", options: ["long", "short", "neutral"], tooltip: "震荡市选 neutral" },
      { key: "grid_count", label: "网格数量", type: "number", defaultValue: 20, min: 4, max: 120, tooltip: "总格数" },
      { key: "stop_loss_pct", label: "区间外强制止损(%)", type: "number", defaultValue: 8, min: 1, max: 35, tooltip: "必填风控止损线" },
    ],
  },
  {
    code: "smart_dca",
    name: "smart_dca · 智能定投",
    batch: "MVP",
    category: "定投配置",
    riskLevel: "低",
    markets: ["现货"],
    minCapitalUsdt: 50,
    regime: "分批建仓/回调",
    allowedModes: ["conservative", "steady", "balanced"],
    description: "结合时间周期、跌幅与 RSI 超卖信号加码，达到止盈目标自动开启下一循环。",
    principleSteps: ["按周期定额买入底仓", "RSI<30 或回调达阈值加速加码", "总体盈利达标自动止盈循环"],
    sampleBacktest: { returnPct: 31.2, annualizedPct: 27.4, maxDrawdownPct: 9.8, sharpe: 1.65, winRatePct: 71.0 },
    paramSchema: [
      { key: "base_order_usdt", label: "基础单金额", type: "number", defaultValue: 50, min: 10, tooltip: "每次触发定投基础金额" },
      { key: "rsi_threshold", label: "RSI 加码阈值", type: "number", defaultValue: 32, min: 15, max: 45, tooltip: "低于该值触发加倍定投" },
      { key: "take_profit_pct", label: "周期止盈(%)", type: "number", defaultValue: 12, min: 2, max: 80, tooltip: "达到后平仓重启新周期" },
    ],
  },
  {
    code: "trend_following",
    name: "trend_following · 趋势跟踪",
    batch: "MVP",
    category: "动量趋势",
    riskLevel: "中",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 100,
    regime: "单边趋势行情",
    allowedModes: ["steady", "balanced", "aggressive", "ai_managed"],
    description: "支持 EMA 交叉 / Supertrend / 唐奇安突破三种入场，内置 ATR 止损与移动止盈。",
    principleSteps: ["检测多周期趋势突破", "结合 ATR 计算止损与仓位", "价格推进后动态上移追踪止盈"],
    sampleBacktest: { returnPct: 46.3, annualizedPct: 39.5, maxDrawdownPct: 11.4, sharpe: 1.78, winRatePct: 48.5 },
    paramSchema: [
      { key: "entry_mode", label: "入场信号类型", type: "select", defaultValue: "supertrend", options: ["ema_cross", "supertrend", "donchian"], tooltip: "推荐 supertrend 抗毛刺" },
      { key: "atr_multiplier", label: "ATR 止损倍数", type: "number", defaultValue: 2.2, min: 1, max: 5, tooltip: "用于 Lynx Shield 强制止损定位" },
    ],
  },
  {
    code: "funding_arbitrage",
    name: "funding_arbitrage · 资金费率套利",
    batch: "MVP",
    category: "Delta中性套利",
    riskLevel: "低",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 500,
    regime: "正资金费率飙升期",
    allowedModes: ["conservative", "steady", "balanced"],
    description: "多币种资金费扫描，现货做多+永续做空保持 Delta 中性，费率转负或基差异常平仓。",
    principleSteps: ["扫描净年化费率最高币种", "同步建立等名义现货多头与永续空头", "动态监控保证金率与基差平仓保护"],
    sampleBacktest: { returnPct: 18.9, annualizedPct: 18.9, maxDrawdownPct: 2.1, sharpe: 2.64, winRatePct: 86.2 },
    paramSchema: [
      { key: "min_apr_pct", label: "最低开仓年化(%)", type: "number", defaultValue: 18, min: 5, max: 200, tooltip: "扣除双边手续费后阈值" },
      { key: "close_negative_periods", label: "连续转负平仓次数", type: "number", defaultValue: 2, min: 1, max: 6, tooltip: "费率连续转负自动撤退" },
    ],
  },
  {
    code: "mean_reversion",
    name: "mean_reversion · 均值回归",
    batch: "第二批",
    category: "统计套利",
    riskLevel: "中",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 100,
    regime: "震荡回归",
    allowedModes: ["steady", "balanced"],
    description: "布林带超买超卖 + RSI 共振，使用 ADX 自动过滤单边趋势行情避免逆势抗单。",
    principleSteps: ["ADX < 25 确认为震荡环境", "价格触及布林下轨且 RSI 超卖入场", "回归中轨分批止盈"],
    sampleBacktest: { returnPct: 22.8, annualizedPct: 19.4, maxDrawdownPct: 7.4, sharpe: 1.54, winRatePct: 65.1 },
    paramSchema: [
      { key: "adx_max", label: "ADX 趋势过滤上限", type: "number", defaultValue: 25, min: 15, max: 40, tooltip: "超过该值暂停开新仓" },
    ],
  },
  {
    code: "momentum_breakout",
    name: "momentum_breakout · 动量突破",
    batch: "第二批",
    category: "动量趋势",
    riskLevel: "中高",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 120,
    regime: "放量突破",
    allowedModes: ["balanced", "aggressive"],
    description: "检测成交量倍数突增叠加前高突破信号，快速跟进主升波段。",
    principleSteps: ["成交量 > 2.2x 均量且突破N日高点", "限价追单+滑点保护入场", "跌破止损线快速离场"],
    sampleBacktest: { returnPct: 52.0, annualizedPct: 44.1, maxDrawdownPct: 14.9, sharpe: 1.62, winRatePct: 46.8 },
    paramSchema: [
      { key: "volume_spike", label: "量能放大倍数", type: "number", defaultValue: 2.2, min: 1.2, max: 6, tooltip: "过滤假突破关键因子" },
    ],
  },
  {
    code: "martingale_capped",
    name: "martingale_capped · 限层马丁",
    batch: "第二批",
    category: "网格做市",
    riskLevel: "高",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 300,
    regime: "可控震荡",
    allowedModes: ["balanced", "aggressive", "extreme"],
    description: "强制限制最大加仓层数与最大总投入上限，击穿最后保护层立即止损。",
    principleSteps: ["按回调间隔加仓拉低均价", "达到全仓止盈比例立即清仓", "超过最大层数强行执行风控止损"],
    sampleBacktest: { returnPct: 41.5, annualizedPct: 35.0, maxDrawdownPct: 19.2, sharpe: 1.38, winRatePct: 76.5 },
    paramSchema: [
      { key: "max_layers", label: "最大加仓层数", type: "number", defaultValue: 5, min: 2, max: 8, tooltip: "硬编码上限防止无限抗单" },
    ],
  },
  {
    code: "rebalance",
    name: "rebalance · 多币种组合再平衡",
    batch: "第二批",
    category: "资产配置",
    riskLevel: "低",
    markets: ["现货"],
    minCapitalUsdt: 200,
    regime: "轮动行情",
    allowedModes: ["conservative", "steady", "balanced"],
    description: "按目标权重定期或按偏离阈值自动高抛低吸再平衡。",
    principleSteps: ["配置各币种目标百分比", "偏离超过阈值卖出超配买入低配", "持续降低组合波动"],
    sampleBacktest: { returnPct: 27.4, annualizedPct: 24.0, maxDrawdownPct: 8.9, sharpe: 1.71, winRatePct: 60.0 },
    paramSchema: [
      { key: "threshold_pct", label: "偏离触发阈值(%)", type: "number", defaultValue: 5, min: 1, max: 20, tooltip: "单一资产偏离权重超过此值触发" },
    ],
  },
  {
    code: "tv_signal",
    name: "tv_signal · TradingView Webhook",
    batch: "第二批",
    category: "信号执行",
    riskLevel: "中",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 100,
    regime: "自定义外部信号",
    allowedModes: ["steady", "balanced", "aggressive", "custom"],
    description: "为每个机器人生成独立签名 Webhook URL，外部报警经 Lynx Shield 审批后自动执行。",
    principleSteps: ["验证 HMAC 请求签名与幂等号", "可选 AI 二次过滤信号", "通过 Lynx Shield 风控下发执行"],
    sampleBacktest: { returnPct: 33.0, annualizedPct: 28.5, maxDrawdownPct: 10.6, sharpe: 1.61, winRatePct: 54.0 },
    paramSchema: [
      { key: "order_size_pct", label: "单信号仓位占比(%)", type: "number", defaultValue: 10, min: 1, max: 30, tooltip: "每次触发信号分配比例" },
    ],
  },
  {
    code: "covered_call",
    name: "covered_call · 备兑看涨期权",
    batch: "期权与进阶",
    category: "期权收益增强",
    riskLevel: "低",
    markets: ["现货", "期权"],
    minCapitalUsdt: 1000,
    regime: "温和上涨/横盘",
    allowedModes: ["conservative", "steady"],
    description: "持有现货同时按 Delta 与到期日卖出虚值看涨期权收取权利金，到期自动展期。",
    principleSteps: ["筛选目标 Delta(0.2-0.3) 看涨合约", "卖出看涨收权利金", "临近交割自动展期至下周期"],
    sampleBacktest: { returnPct: 19.8, annualizedPct: 19.8, maxDrawdownPct: 5.5, sharpe: 2.05, winRatePct: 79.0 },
    paramSchema: [
      { key: "target_delta", label: "目标 Delta", type: "number", defaultValue: 0.25, min: 0.1, max: 0.45, tooltip: "越低被行权概率越小" },
    ],
  },
  {
    code: "cash_secured_put",
    name: "cash_secured_put · 现金担保卖看跌",
    batch: "期权与进阶",
    category: "期权收益增强",
    riskLevel: "低",
    markets: ["期权"],
    minCapitalUsdt: 1000,
    regime: "震荡/温和看涨",
    allowedModes: ["conservative", "steady"],
    description: "预留足额稳定币保证金卖出看跌期权，赚取权利金或按折价接货。",
    principleSteps: ["锁定 USDT 保证金", "卖出目标行权价看跌期权", "到期行权接货或继续收取权利金"],
    sampleBacktest: { returnPct: 17.6, annualizedPct: 17.6, maxDrawdownPct: 6.8, sharpe: 1.94, winRatePct: 81.5 },
    paramSchema: [
      { key: "target_delta", label: "目标 Delta 绝对值", type: "number", defaultValue: 0.22, min: 0.1, max: 0.4, tooltip: "对应安全边际" },
    ],
  },
  {
    code: "short_strangle_hedged",
    name: "short_strangle_hedged · 卖宽跨 + Delta 对冲",
    batch: "期权与进阶",
    category: "期权波动率",
    riskLevel: "中高",
    markets: ["期权", "U本位永续"],
    minCapitalUsdt: 2000,
    regime: "隐含波动率偏高",
    allowedModes: ["balanced", "aggressive"],
    description: "同时卖出虚值看涨与看跌期权收取 Theta，并利用永续合约动态对冲净 Delta 敞口。",
    principleSteps: ["卖出双边虚值期权", "实时计算组合 Greeks", "超过 Delta 阈值由永续自动对冲，设最大亏损线"],
    sampleBacktest: { returnPct: 36.4, annualizedPct: 31.2, maxDrawdownPct: 13.8, sharpe: 1.82, winRatePct: 72.3 },
    paramSchema: [
      { key: "hedge_delta_band", label: "对冲触发 Delta 阈值", type: "number", defaultValue: 0.15, min: 0.05, max: 0.4, tooltip: "超过后下达永续对冲单" },
    ],
  },
  {
    code: "basis_arbitrage",
    name: "basis_arbitrage · 期现基差套利",
    batch: "期权与进阶",
    category: "Delta中性套利",
    riskLevel: "低",
    markets: ["现货", "交割合约"],
    minCapitalUsdt: 1000,
    regime: "交割合约高升水",
    allowedModes: ["conservative", "steady"],
    description: "买入现货同时做空当季/次季交割合约，锁定到期收敛年化基差。",
    principleSteps: ["计算远期交割合约年化溢价", "同步成交现货多头+交割空头", "基差提前收敛或临近交割平仓"],
    sampleBacktest: { returnPct: 16.4, annualizedPct: 16.4, maxDrawdownPct: 1.8, sharpe: 2.89, winRatePct: 91.0 },
    paramSchema: [
      { key: "min_basis_apr", label: "最低年化基差(%)", type: "number", defaultValue: 14, min: 4, max: 100, tooltip: "低于阈值不建仓" },
    ],
  },
  {
    code: "cross_exchange_arbitrage",
    name: "cross_exchange_arbitrage · 跨所价差套利",
    batch: "期权与进阶",
    category: "Delta中性套利",
    riskLevel: "中",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 1000,
    regime: "跨交易所突发价差",
    allowedModes: ["steady", "balanced"],
    description: "监控已绑定两个交易所间的盘口实时价差，低买高卖捕捉瞬时套利窗口。",
    principleSteps: ["实时比对两所最优买一卖一", "扣除双边 taker 手续费后触发并发下单", "监控单腿失败自动对冲回补"],
    sampleBacktest: { returnPct: 21.3, annualizedPct: 21.3, maxDrawdownPct: 3.2, sharpe: 2.34, winRatePct: 83.0 },
    paramSchema: [
      { key: "min_spread_bps", label: "最小净价差(bps)", type: "number", defaultValue: 18, min: 6, max: 200, tooltip: "1 bps = 0.01%" },
    ],
  },
  {
    code: "market_making",
    name: "market_making · Avellaneda-Stoikov 做市（专业版）",
    batch: "期权与进阶",
    category: "专业做市",
    riskLevel: "高",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 2500,
    regime: "高流动双边盘口",
    allowedModes: ["aggressive", "custom"],
    description: "基于库存风险厌恶与盘口到达率计算最优保留价与双边报价价差（专业版）。",
    principleSteps: ["实时估算波动率与库存偏度", "高频挂撤 Post-Only 双边限价单", "严格执行单边库存上限熔断"],
    sampleBacktest: { returnPct: 44.0, annualizedPct: 38.2, maxDrawdownPct: 12.1, sharpe: 2.12, winRatePct: 69.5 },
    paramSchema: [
      { key: "gamma", label: "库存风险系数 γ", type: "number", defaultValue: 0.1, min: 0.01, max: 1, tooltip: "越大则库存偏离时报价越快偏移" },
    ],
  },
  {
    code: "ai_regime_switcher",
    name: "ai_regime_switcher · AI 市场状态切换",
    batch: "期权与进阶",
    category: "AI 复合策略",
    riskLevel: "中",
    markets: ["现货", "U本位永续"],
    minCapitalUsdt: 200,
    regime: "全天候自适应",
    allowedModes: ["steady", "balanced", "ai_managed"],
    description: "结合 Lynx Council 市场状态识别器（趋势/震荡/高波/低波），动态路由至子策略执行。",
    principleSteps: ["实时采集多周期指标摘要", "AI 分类器判断市场状态", "平滑切换 Trend / Grid / Hold 并全程过风控"],
    sampleBacktest: { returnPct: 39.4, annualizedPct: 34.1, maxDrawdownPct: 10.5, sharpe: 1.88, winRatePct: 59.8 },
    paramSchema: [
      { key: "min_confidence", label: "AI 最小置信度阈值", type: "number", defaultValue: 0.65, min: 0.4, max: 0.95, tooltip: "低于此阈值自动忽略 AI 提案" },
    ],
  },
];

export const MODE_CARDS = [
  { key: "conservative", label: "保守", lev: "1x", risk: "1%", daily: "2%", dd: "8%", note: "适合现货网格/定投/套利" },
  { key: "steady", label: "稳健（默认）", lev: "3x", risk: "1.5%", daily: "3%", dd: "12%", note: "推荐大多数纪律交易者" },
  { key: "balanced", label: "均衡", lev: "5x", risk: "2%", daily: "5%", dd: "18%", note: "开放合约网格与动量策略" },
  { key: "aggressive", label: "激进", lev: "10x", risk: "3%", daily: "8%", dd: "25%", note: "高波动高杠杆严格止损" },
  { key: "extreme", label: "极限（≤200U）", lev: "20x", risk: "5%", daily: "15%", dd: "40%", note: "限小资金试错且需签署告知" },
  { key: "ai_managed", label: "AI 托管", lev: "3x", risk: "1.5%", daily: "3%", dd: "12%", note: "上限内动态选策与调参" },
  { key: "custom", label: "自定义", lev: "5x", risk: "2%", daily: "5%", dd: "18%", note: "熔断底线仍强制开启" },
] as const;

export const FULL_MARKET_QUOTE_ROWS = [
  { symbol: "BTC/USDT:USDT", exchange: "okx", sector: "Layer1", price: 95420.5, change24h: 4.18, volumeUsdt: 920_000_000, fundingPct: 0.0112, score: 88.6, okxPrice: 95420.5, binancePrice: 95412.0, bybitPrice: 95426.5, gatePrice: 95408.0 },
  { symbol: "ETH/USDT:USDT", exchange: "binance", sector: "Layer1", price: 3425.1, change24h: 5.42, volumeUsdt: 780_000_000, fundingPct: 0.0285, score: 84.2, okxPrice: 3426.2, binancePrice: 3425.1, bybitPrice: 3424.8, gatePrice: 3427.0 },
  { symbol: "SOL/USDT:USDT", exchange: "okx", sector: "Layer1", price: 218.4, change24h: -1.94, volumeUsdt: 520_000_000, fundingPct: 0.0085, score: 81.5, okxPrice: 218.4, binancePrice: 218.55, bybitPrice: 218.35, gatePrice: 218.6 },
  { symbol: "ARB/USDT:USDT", exchange: "bybit", sector: "Layer2", price: 1.184, change24h: 2.35, volumeUsdt: 360_000_000, fundingPct: 0.0061, score: 77.9, okxPrice: 1.185, binancePrice: 1.183, bybitPrice: 1.184, gatePrice: 1.186 },
  { symbol: "AVAX/USDT:USDT", exchange: "binance", sector: "Layer1", price: 46.82, change24h: -3.12, volumeUsdt: 320_000_000, fundingPct: -0.0042, score: 75.4, okxPrice: 46.85, binancePrice: 46.82, bybitPrice: 46.8, gatePrice: 46.88 },
  { symbol: "LINK/USDT:USDT", exchange: "okx", sector: "DeFi", price: 24.65, change24h: 3.64, volumeUsdt: 280_000_000, fundingPct: 0.0154, score: 74.0, okxPrice: 24.65, binancePrice: 24.62, bybitPrice: 24.66, gatePrice: 24.64 },
  { symbol: "DOGE/USDT:USDT", exchange: "binance", sector: "Meme", price: 0.412, change24h: 1.82, volumeUsdt: 440_000_000, fundingPct: 0.031, score: 72.1, okxPrice: 0.4124, binancePrice: 0.412, bybitPrice: 0.4121, gatePrice: 0.4126 },
  { symbol: "OP/USDT:USDT", exchange: "okx", sector: "Layer2", price: 2.54, change24h: -1.21, volumeUsdt: 210_000_000, fundingPct: 0.0045, score: 69.8, okxPrice: 2.54, binancePrice: 2.542, bybitPrice: 2.538, gatePrice: 2.545 },
  { symbol: "SUI/USDT:USDT", exchange: "bybit", sector: "Layer1", price: 4.38, change24h: 7.25, volumeUsdt: 390_000_000, fundingPct: 0.0241, score: 85.1, okxPrice: 4.384, binancePrice: 4.379, bybitPrice: 4.38, gatePrice: 4.386 },
  { symbol: "AAVE/USDT:USDT", exchange: "binance", sector: "DeFi", price: 318.2, change24h: 4.88, volumeUsdt: 195_000_000, fundingPct: 0.0132, score: 79.3, okxPrice: 318.5, binancePrice: 318.2, bybitPrice: 318.1, gatePrice: 318.9 },
];

export const SAMPLE_BOTS = [
  {
    id: "bot-001",
    name: "Trend-BTC-Alpha",
    exchange: "okx",
    env: "demo" as const,
    symbol: "BTC/USDT:USDT",
    strategyCode: "trend_following",
    mode: "steady",
    status: "running" as const,
    allocatedUsdt: 3500,
    pnlUsdt: 412.6,
    roiPct: 11.79,
    runtimeHours: 148,
    sparkline: [3500, 3540, 3520, 3610, 3705, 3690, 3840, 3912],
  },
  {
    id: "bot-002",
    name: "FundingArb-ETH",
    exchange: "binance",
    env: "demo" as const,
    symbol: "ETH/USDT:USDT",
    strategyCode: "funding_arbitrage",
    mode: "conservative",
    status: "running" as const,
    allocatedUsdt: 5000,
    pnlUsdt: 196.4,
    roiPct: 3.93,
    runtimeHours: 312,
    sparkline: [5000, 5020, 5045, 5080, 5112, 5140, 5170, 5196],
  },
  {
    id: "bot-003",
    name: "Grid-SOL-Neutral",
    exchange: "okx",
    env: "demo" as const,
    symbol: "SOL/USDT:USDT",
    strategyCode: "futures_grid",
    mode: "balanced",
    status: "paused" as const,
    allocatedUsdt: 1800,
    pnlUsdt: -38.5,
    roiPct: -2.14,
    runtimeHours: 64,
    sparkline: [1800, 1820, 1815, 1790, 1775, 1768, 1761],
  },
];

export const SAMPLE_POSITIONS = [
  {
    id: "pos-1",
    symbol: "BTC/USDT:USDT",
    exchange: "okx",
    side: "LONG",
    size: 0.08,
    entryPrice: 93850,
    markPrice: 95420.5,
    unrealizedPnl: 125.64,
    leverage: 3,
    liqDistancePct: 28.4,
    source: "机器人 Trend-BTC-Alpha",
    isManualAppOrder: false,
  },
  {
    id: "pos-2",
    symbol: "ETH/USDT:USDT",
    exchange: "binance",
    side: "SHORT",
    size: 1.4,
    entryPrice: 3440.0,
    markPrice: 3425.1,
    unrealizedPnl: 20.86,
    leverage: 2,
    liqDistancePct: 44.2,
    source: "交易所 App 手动仓位（已同步）",
    isManualAppOrder: true,
  },
];

export const SAMPLE_REVIEWS = [
  {
    id: "rep-2026-12-13",
    period: "daily" as const,
    date: "2026-12-13 (UTC)",
    title: "AI 每日复盘：趋势策略捕获主升波段，风控零违约",
    botName: "Trend-BTC-Alpha",
    netPnlUsdt: 162.4,
    winRatePct: 62.5,
    summary:
      "过去 24 小时 BTC 处于 trend_up 状态，技术面与资金流专家两次共振放行；一笔回调加仓请求因距离 ATR 止损缓冲不足被 Lynx Shield 缩减数量 30%，有效控制单笔回撤。",
    suggestions: [
      "当前波动率小幅回升，建议维持 atr_multiplier=2.2 不变，暂不上调杠杆。",
      "资金费率套利账户 ETH 腿基差收窄至 +0.028%，可继续持仓收取下期费率。",
    ],
  },
  {
    id: "rep-w50",
    period: "weekly" as const,
    date: "2026-W50",
    title: "AI 每周复盘：多策略组合夏普回升至 1.94",
    botName: "全组合统计",
    netPnlUsdt: 570.5,
    winRatePct: 64.1,
    summary:
      "本周策略组合在稳健模式下运行稳定，未触发日亏损或总回撤熔断。手续费与滑点合计占比总毛利 8.4%，Post-Only 限价追单节省约 19.2 USDT Taker 成本。",
    suggestions: [
      "SOL 网格机器人建议将区间上限从 230 上调至 242 并保留 8% 区间外止损。",
    ],
  },
];

export const SAMPLE_NOTIFICATIONS = [
  {
    id: "notif-1",
    category: "risk" as const,
    title: "Lynx Shield 缩减委托数量提醒",
    body: "Trend-BTC-Alpha 拟开仓名义价值略高于单笔 1.5% 风险预算，风控引擎已自动缩减数量 20% 后放行。",
    time: "12 分钟前",
    read: false,
  },
  {
    id: "notif-2",
    category: "radar" as const,
    title: "雷达条件树命中：SUI/USDT:USDT 突破评分 85.1",
    body: "24h 放量 2.7x 突破阻力并伴随正资金费率稳步上升，点击查看详情或发起回测。",
    time: "38 分钟前",
    read: false,
  },
  {
    id: "notif-3",
    category: "order" as const,
    title: "交易所 App 手动仓位已同步",
    body: "检测到您的 Binance 模拟盘账户通过外部 App 新开 ETH/USDT:USDT 空单 1.4 ETH，Lynx Guard 已接管强平预警。",
    time: "2 小时前",
    read: false,
  },
  {
    id: "notif-4",
    category: "system" as const,
    title: "每日 AI 复盘报告已生成",
    body: "2026-12-13 机器人综合胜率与风险归因报告已生成，请前往复盘中心查阅。",
    time: "6 小时前",
    read: true,
  },
];
