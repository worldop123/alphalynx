import type { UiLocale } from "@alphalynx/ui";

export const FORBIDDEN_MARKETING_TERMS = [
  "稳赚",
  "保本",
  "零风险",
  "必赚",
  "躺赚",
  "保证收益",
  "无风险",
] as const;

export const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL ?? "https://alphalynx.aigoogle.xyz";

export interface NavItem {
  href: string;
  label: Record<UiLocale, string>;
}

export const NAV_ITEMS: NavItem[] = [
  { href: "/#features", label: { "zh-CN": "功能", en: "Features", "zh-TW": "功能" } },
  { href: "/strategies", label: { "zh-CN": "策略", en: "Strategies", "zh-TW": "策略" } },
  { href: "/pricing", label: { "zh-CN": "定价", en: "Pricing", "zh-TW": "定價" } },
  { href: "/docs", label: { "zh-CN": "文档", en: "Docs", "zh-TW": "文檔" } },
];

export const MARKETING_COPY: Record<
  UiLocale,
  {
    navLogin: string;
    navCta: string;
    heroBadge: string;
    heroTitle: string;
    heroSubtitle: string;
    heroPrimaryCta: string;
    heroSecondaryCta: string;
    demoDataBadge: string;
    radarSectionTitle: string;
    radarSectionSub: string;
    radarUnlockCta: string;
    exchangesTitle: string;
    bentoTitle: string;
    bentoSub: string;
    councilTitle: string;
    councilSub: string;
    strategiesTitle: string;
    strategiesDisclaimer: string;
    modesTitle: string;
    modesSub: string;
    securityTitle: string;
    securitySub: string;
    pricingTitle: string;
    pricingSub: string;
    monthly: string;
    annual: string;
    annualSave: string;
    statsTitle: string;
    testimonialsTitle: string;
    faqTitle: string;
    riskTitle: string;
    riskBody: string;
  }
> = {
  "zh-CN": {
    navLogin: "登录",
    navCta: "免费开始",
    heroBadge: "非托管架构 · 拒绝提现权限 Key · 硬编码风控一票否决",
    heroTitle: "洞见先机，纪律执行",
    heroSubtitle: "AI 多专家智囊团 + 全市场机会雷达，7×24 全天候自动化纪律执行",
    heroPrimaryCta: "免费用模拟盘开始",
    heroSecondaryCta: "查看实时组件规范",
    demoDataBadge: "演示数据 · 非真实账户收益",
    radarSectionTitle: "Lynx Radar · 实时机会雷达预览",
    radarSectionSub: "当前接入公开 Free 级别延迟频道（延迟 5 分钟 · 展示前 10 个候选）；注册即可解锁 Pro/Elite 全量低延迟推送。",
    radarUnlockCta: "注册解锁全量实时雷达",
    exchangesTitle: "无缝接入主流加密资产交易所（原生 WebSocket + CCXT 统一适配）",
    bentoTitle: "八大核心引擎 · 全链路闭环架构",
    bentoSub: "从全市场机会发现、多专家推理到硬编码风控与毫秒级执行，每一笔交易皆有据可循。",
    councilTitle: "Lynx Council · AI 多专家协同决策流",
    councilSub: "4 位独立视角专家并发分析 → 首席决策官汇总结构化提案 → Lynx Shield 硬编码风控严格审核 → 幂等执行引擎落单",
    strategiesTitle: "策略矩阵 · 回测与实盘同构接口",
    strategiesDisclaimer: "历史回测不代表未来收益；数字资产交易具有高波动性与亏损风险，请谨慎配置风控参数。",
    modesTitle: "交易模式风控对比",
    modesSub: "所有模式下，日亏损熔断与总回撤熔断均由 Lynx Shield 强制开启且不可关闭。",
    securityTitle: "非托管安全底座 · 资产主权始终归您所有",
    securitySub: "平台不托管任何用户资金，仅通过受限 API 权限与多层加密机制调度交易指令。",
    pricingTitle: "透明订阅方案",
    pricingSub: "支持按月灵活订阅或按年享 8 折优惠，免费版永久开放官方模拟盘与基础雷达。",
    monthly: "按月付费",
    annual: "按年付费",
    annualSave: "立省 20%",
    statsTitle: "平台实时架构指标（后台可配置）",
    testimonialsTitle: "量化交易者反馈（示例占位数据 · 后台可配置）",
    faqTitle: "常见问题解答",
    riskTitle: "重要风险提示",
    riskBody:
      "数字货币及衍生品（永续、交割、期权）市场价格波动剧烈，杠杆交易会同步放大收益与亏损风险。历史回测数据、模拟盘表现及 AI 分析仅供参考，不构成任何投资建议或收益承诺。用户应根据自身风险承受能力审慎决策。",
  },
  en: {
    navLogin: "Sign In",
    navCta: "Start Free",
    heroBadge: "Non-Custodial · No Withdraw Permissions · Hard-Coded Risk Veto",
    heroTitle: "See the Alpha. Trade with Discipline.",
    heroSubtitle: "AI Multi-Expert Council + Full-Market Opportunity Radar with 24/7 Automated Execution",
    heroPrimaryCta: "Start Free with Paper Trading",
    heroSecondaryCta: "Explore Design System",
    demoDataBadge: "DEMO DATA · Simulated Showcase",
    radarSectionTitle: "Lynx Radar · Live Opportunity Preview",
    radarSectionSub:
      "Connected to public Free-tier delayed feed (5-min delay, top 10 pairs). Sign up to unlock full real-time Pro/Elite streams.",
    radarUnlockCta: "Register to Unlock Full Radar",
    exchangesTitle: "Unified Exchange Connectivity via Native WebSocket & CCXT Pro",
    bentoTitle: "Core Platform Architecture",
    bentoSub: "End-to-end pipeline from 5,000+ pair scanning to deterministic risk gating.",
    councilTitle: "Lynx Council · Multi-Expert AI Workflow",
    councilSub: "4 Specialist Agents → Chief Decision Officer → Lynx Shield Veto Gate → Idempotent OMS Execution",
    strategiesTitle: "Event-Driven Strategy Library",
    strategiesDisclaimer:
      "Past backtest performance does not guarantee future results. Crypto derivatives carry substantial risk of loss.",
    modesTitle: "Trading Mode Risk Profiles",
    modesSub: "Daily loss circuit breakers and max drawdown limits cannot be disabled in any mode.",
    securityTitle: "Non-Custodial Security Architecture",
    securitySub: "Your capital remains inside your own exchange accounts with strict API permission verification.",
    pricingTitle: "Simple, Transparent Pricing",
    pricingSub: "Start free with official exchange demo accounts. Upgrade for low-latency full radar and higher concurrency.",
    monthly: "Monthly",
    annual: "Annual",
    annualSave: "Save 20%",
    statsTitle: "Platform Metrics (Admin Configurable)",
    testimonialsTitle: "Trader Feedback (Configurable Showcase Data)",
    faqTitle: "Frequently Asked Questions",
    riskTitle: "Risk Disclosure",
    riskBody:
      "Digital asset spot and derivatives trading involves high market volatility and significant risk of capital loss. Backtests, paper trading results, and AI analyses do not guarantee future performance.",
  },
  "zh-TW": {
    navLogin: "登入",
    navCta: "免費開始",
    heroBadge: "非託管架構 · 拒絕提現權限 Key · 硬編碼風控一票否決",
    heroTitle: "洞見先機，紀律執行",
    heroSubtitle: "AI 多專家智囊團 + 全市場機會雷達，7×24 全天候自動化紀律執行",
    heroPrimaryCta: "免費使用模擬盤開始",
    heroSecondaryCta: "瀏覽設計規範",
    demoDataBadge: "演示數據 · 非真實帳戶收益",
    radarSectionTitle: "Lynx Radar · 即時機會雷達預覽",
    radarSectionSub: "當前接入公開 Free 級別延遲頻道（延遲 5 分鐘 · 展示前 10 個候選）；註冊即可解鎖 Pro/Elite 全量即時推播。",
    radarUnlockCta: "註冊解鎖全量即時雷達",
    exchangesTitle: "無縫接入主流加密資產交易所（原生 WebSocket + CCXT 統一適配）",
    bentoTitle: "八大核心引擎 · 全鏈路閉環架構",
    bentoSub: "從全市場機會發現、多專家推理到硬編碼風控與毫秒級執行，每筆交易皆有據可循。",
    councilTitle: "Lynx Council · AI 多專家協同決策流",
    councilSub: "4 位獨立視角專家並發分析 → 首席決策官彙總提案 → Lynx Shield 風控審核 → 冪等執行引擎落單",
    strategiesTitle: "策略矩陣 · 回測與實盤同構介面",
    strategiesDisclaimer: "歷史回測不代表未來收益；數位資產交易具高波動與虧損風險，請審慎設定風控參數。",
    modesTitle: "交易模式風控對比",
    modesSub: "所有模式下，日虧損熔斷與總回撤熔斷皆由 Lynx Shield 強制開啟且不可關閉。",
    securityTitle: "非託管安全底座 · 資產主權始終歸您所有",
    securitySub: "平台不託管任何用戶資金，僅透過受限 API 權限與多層加密機制調度交易指令。",
    pricingTitle: "透明訂閱方案",
    pricingSub: "支援按月靈活訂閱或按年享 8 折優惠，免費版永久開放官方模擬盤與基礎雷達。",
    monthly: "按月付費",
    annual: "按年付費",
    annualSave: "現省 20%",
    statsTitle: "平台架構指標（後台可配置）",
    testimonialsTitle: "量化交易者回饋（示例佔位數據 · 後台可配置）",
    faqTitle: "常見問題解答",
    riskTitle: "重要風險提示",
    riskBody:
      "數位貨幣及衍生品市場波動劇烈，槓桿交易將同步放大盈虧風險。歷史回測數據、模擬盤表現及 AI 分析僅供參考，不構成任何收益承諾或投資建議。",
  },
};

export interface ExchangeLogoItem {
  id: string;
  name: string;
  tag: string;
  color: string;
}

export const EXCHANGES: ExchangeLogoItem[] = [
  { id: "okx", name: "OKX", tag: "Unified + Demo", color: "#00E5FF" },
  { id: "binance", name: "Binance", tag: "Spot / Futures / Testnet", color: "#F59E0B" },
  { id: "bybit", name: "Bybit", tag: "UTA + Demo", color: "#38BDF8" },
  { id: "bitget", name: "Bitget", tag: "Copy / Futures Demo", color: "#00E5FF" },
  { id: "gate", name: "Gate.io", tag: "5,000+ Pairs", color: "#16C784" },
  { id: "htx", name: "HTX", tag: "Spot & Swaps", color: "#7C3AED" },
  { id: "kucoin", name: "KuCoin", tag: "Altcoin Depth", color: "#16C784" },
  { id: "deribit", name: "Deribit", tag: "Options & Greeks", color: "#A855F7" },
  { id: "hyperliquid", name: "Hyperliquid", tag: "On-Chain DEX Perp", color: "#00E5FF" },
];

export interface BentoFeature {
  id: string;
  badge: string;
  title: string;
  description: string;
  highlight: string;
  span: "wide" | "normal";
}

export const BENTO_FEATURES: BentoFeature[] = [
  {
    id: "radar",
    badge: "Lynx Radar",
    title: "全市场机会雷达（L1 广扫 + L2 深扫）",
    description:
      "100% 覆盖 5,000+ 交易对 ticker、资金费率与强平流；对高分候选自动开启订单簿与逐笔深扫，实时发现上新、下架与异常波动。",
    highlight: "因子延迟 < 2s · 支持动态币池轮动",
    span: "wide",
  },
  {
    id: "council",
    badge: "Lynx Council",
    title: "AI 多专家委员会",
    description:
      "技术面、舆情面、资金流与市场状态 4 位专家并发研判，DeepSeek 首席决策官输出严格 JSON 提案，告别单一提示词幻觉。",
    highlight: "支持回放「AI 为什么这么做」",
    span: "normal",
  },
  {
    id: "strategies",
    badge: "17+ Strategies",
    title: "全场景策略库",
    description:
      "涵盖现货/合约网格、智能定投、趋势跟踪、资金费率套利、限层马丁、TradingView Webhook 与期权波动率策略，回测与实盘零修改同构。",
    highlight: "Pydantic 自动生成表单参数",
    span: "normal",
  },
  {
    id: "shield",
    badge: "Lynx Shield",
    title: "硬核多层风控引擎（一票否决权）",
    description:
      "订单级防胖手指、仓位级强制止损、账户级权益高水位日亏损与总回撤熔断、跨机器人同向合并与防自成交检测，AI 永远无法绕过。",
    highlight: "6 层责任链审核 · 日熔断不可关闭",
    span: "wide",
  },
  {
    id: "lab",
    badge: "Lynx Lab",
    title: "事件驱动回测与影子模拟盘",
    description:
      "基于 1m K 线精细撮合与历史资金费率结算，内置 Optuna 多目标寻优、Walk-Forward 样本外校验与蒙特卡洛防过拟合评估。",
    highlight: "官方模拟盘 + 实盘行情本地影子盘",
    span: "normal",
  },
  {
    id: "realtime",
    badge: "Zero Polling",
    title: "多交易所全链路实时同步",
    description:
      "为每个已绑定 API Key 建立独立私有 WebSocket，用户在交易所 App 的手动操作毫秒级同步；浏览器端基于 Centrifugo 断档自动恢复。",
    highlight: "交易所到浏览器目标 P95 < 500ms",
    span: "normal",
  },
  {
    id: "guard",
    badge: "Lynx Guard",
    title: "7×24 仓位守护与强平预警",
    description:
      "持续计算实时权益、保证金率与距强平价百分比，接近警戒线自动触发减仓保护，Worker 崩溃自动接管并对账防幽灵仓位。",
    highlight: "60 秒全量 REST 校对兜底",
    span: "normal",
  },
  {
    id: "alerts",
    badge: "Live Alerts",
    title: "实时风控与异动通知",
    description:
      "自定义条件树筛选器增量匹配，命中上新公告、资金费飙升、熔断触发或 AI 复盘日报立即多通道推送。",
    highlight: "全生命周期 Trace ID 可审计",
    span: "normal",
  },
];

export interface CouncilStage {
  id: string;
  role: string;
  badge: string;
  summary: string;
  metric: string;
  tone: "cyan" | "purple" | "profit" | "warning";
}

export const COUNCIL_STAGES: CouncilStage[] = [
  {
    id: "tech",
    role: "技术面专家",
    badge: "EMA / Supertrend / RSI",
    summary: "15m 与 4h 双周期均线多头排列，Supertrend 翻多且成交量放大 2.4x。",
    metric: "看多置信度 0.78",
    tone: "cyan",
  },
  {
    id: "sentiment",
    role: "舆情与新闻专家",
    badge: "CryptoPanic + Fear & Greed",
    summary: "主流机构净流入公告落地，恐慌贪婪指数处于 62（偏积极未过热）。",
    metric: "情绪中性偏多",
    tone: "purple",
  },
  {
    id: "flow",
    role: "资金流与衍生品专家",
    badge: "OI / Funding / Liq",
    summary: "未平仓合约 +8.2%，资金费率 +0.011% 健康，空头强平簇集中于上方阻力。",
    metric: "资金净流入",
    tone: "cyan",
  },
  {
    id: "regime",
    role: "市场状态识别器",
    badge: "Regime Classifier",
    summary: "识别当前处于 trend_up（温和上升趋势），波动率位于近 30 日 45% 分位。",
    metric: "状态: trend_up",
    tone: "purple",
  },
  {
    id: "cdo",
    role: "首席决策官（DeepSeek-Reasoner）",
    badge: "Strict JSON Output",
    summary: "综合 4 位专家结论，提案：BTC/USDT:USDT 顺势做多，仓位 12%，附 ATR 止损与分批止盈。",
    metric: "提案置信度 0.81",
    tone: "cyan",
  },
  {
    id: "shield",
    role: "Lynx Shield 硬核风控",
    badge: "Mandatory Risk Veto",
    summary: "校验账户日亏损余量（0.4% < 3%）、杠杆 3x ≤ 上限、防自成交通过，自动核定最大名义数量。",
    metric: "ALLOW · 放行",
    tone: "profit",
  },
  {
    id: "exec",
    role: "Execution OMS 执行引擎",
    badge: "Post-Only Chase + Algo SL/TP",
    summary: "生成幂等 client_order_id，优先 Post-Only 追单成交并下挂交易所原生条件止损单。",
    metric: "耗时 118ms 成交",
    tone: "profit",
  },
];

export interface StrategyShowcaseItem {
  code: string;
  name: string;
  category: string;
  regime: string;
  riskLevel: "低" | "中" | "中高" | "高";
  principle: string;
  sampleReturnPct: string;
  sampleMaxDdPct: string;
  sampleSharpe: string;
  recommendedModes: string[];
}

export const STRATEGY_CAROUSEL_ITEMS: StrategyShowcaseItem[] = [
  {
    code: "spot_grid",
    name: "现货智能网格 · Spot Grid",
    category: "震荡做市",
    regime: "宽幅震荡 / 区间整理",
    riskLevel: "低",
    principle: "在预设价格区间内按等差或等比划分网格，低吸高抛赚取波动价差，支持突破上移或无限网格模式。",
    sampleReturnPct: "+24.6%",
    sampleMaxDdPct: "-6.2%",
    sampleSharpe: "1.92",
    recommendedModes: ["保守", "稳健"],
  },
  {
    code: "funding_arbitrage",
    name: "资金费率套利 · Funding Arb",
    category: "Delta 中性",
    regime: "牛市高正费率 / 费率飙升期",
    riskLevel: "低",
    principle: "现货做多与永续合约等市值做空构建 Delta 中性组合，扣除双边手续费后获取净资金费率收益。",
    sampleReturnPct: "+18.9%",
    sampleMaxDdPct: "-2.1%",
    sampleSharpe: "2.64",
    recommendedModes: ["保守", "稳健", "均衡"],
  },
  {
    code: "trend_following",
    name: "多指标趋势跟踪 · Trend Following",
    category: "动量趋势",
    regime: "单边上升 / 放量突破",
    riskLevel: "中",
    principle: "支持 EMA 交叉、Supertrend 与唐奇安通道三种入场信号，配合 ATR 动态止损与移动止盈锁住波段利润。",
    sampleReturnPct: "+46.3%",
    sampleMaxDdPct: "-11.4%",
    sampleSharpe: "1.78",
    recommendedModes: ["稳健", "均衡", "激进"],
  },
  {
    code: "smart_dca",
    name: "智能定投循环 · Smart DCA",
    category: "配置定投",
    regime: "分批建仓 / 回调吸筹",
    riskLevel: "低",
    principle: "结合时间周期、回调跌幅与 RSI 超卖信号动态加码，达到目标止盈率后自动重置进入下一轮周期。",
    sampleReturnPct: "+31.2%",
    sampleMaxDdPct: "-9.8%",
    sampleSharpe: "1.65",
    recommendedModes: ["保守", "稳健"],
  },
  {
    code: "futures_grid",
    name: "合约双向网格 · Futures Grid",
    category: "衍生品网格",
    regime: "结构性震荡 / 趋势偏多或偏空",
    riskLevel: "中高",
    principle: "支持做多、做空与中性三种方向，强制要求配置区间外硬止损与模式杠杆上限保护。",
    sampleReturnPct: "+58.1%",
    sampleMaxDdPct: "-15.7%",
    sampleSharpe: "1.59",
    recommendedModes: ["均衡", "激进"],
  },
  {
    code: "ai_regime_switcher",
    name: "AI 状态切换 · AI Regime Switcher",
    category: "AI 复合策略",
    regime: "全市场状态自适应切换",
    riskLevel: "中",
    principle: "由 Lynx Council 识别当前市场处于趋势、震荡或高波动状态，动态路由到对应子策略执行并严格过风控。",
    sampleReturnPct: "+39.4%",
    sampleMaxDdPct: "-10.5%",
    sampleSharpe: "1.88",
    recommendedModes: ["稳健", "均衡", "AI 托管"],
  },
];

export interface TradingModeSpecRow {
  key: string;
  name: string;
  maxLeverage: string;
  perTradeRisk: string;
  dailyCircuit: string;
  totalDrawdownCircuit: string;
  allowedStrategies: string;
  recommended?: boolean;
}

export const TRADING_MODES_COMPARISON: TradingModeSpecRow[] = [
  {
    key: "conservative",
    name: "保守 Conservative",
    maxLeverage: "1x",
    perTradeRisk: "1%",
    dailyCircuit: "2%（不可关闭）",
    totalDrawdownCircuit: "8%（不可关闭）",
    allowedStrategies: "现货网格、智能定投、资金费率套利、组合再平衡",
  },
  {
    key: "steady",
    name: "稳健 Steady（默认推荐）",
    maxLeverage: "3x",
    perTradeRisk: "1.5%",
    dailyCircuit: "3%（不可关闭）",
    totalDrawdownCircuit: "12%（不可关闭）",
    allowedStrategies: "含保守全部 + 趋势跟踪、均值回归、AI 状态切换、备兑期权",
    recommended: true,
  },
  {
    key: "balanced",
    name: "均衡 Balanced",
    maxLeverage: "5x",
    perTradeRisk: "2%",
    dailyCircuit: "5%（不可关闭）",
    totalDrawdownCircuit: "18%（不可关闭）",
    allowedStrategies: "含稳健全部 + 合约网格、动量突破、期现基差套利",
  },
  {
    key: "aggressive",
    name: "激进 Aggressive",
    maxLeverage: "10x",
    perTradeRisk: "3%",
    dailyCircuit: "8%（不可关闭）",
    totalDrawdownCircuit: "25%（不可关闭）",
    allowedStrategies: "全部多空衍生品与限层马丁策略（高波动场景）",
  },
];

export interface SecurityPillar {
  id: string;
  title: string;
  desc: string;
  spec: string;
}

export const SECURITY_PILLARS: SecurityPillar[] = [
  {
    id: "no-withdraw",
    title: "API 禁止提现权限",
    desc: "绑定凭证时实时调用交易所权限检测接口，一旦检测到提现或划转出金权限立即拒绝绑定，仅允许只读与交易权限。",
    spec: "check_api_permissions().withdraw === false",
  },
  {
    id: "envelope",
    title: "AES-256-GCM 银行级信封加密",
    desc: "每条凭证生成独立随机数据加密密钥（DEK），再由 Vault/KMS 主密钥封装；API 层仅展示前 4 后 4 位脱敏指纹，永不打印明文日志。",
    spec: "仅 Engine 服务内存可解密",
  },
  {
    id: "non-custodial",
    title: "资金始终留在您自己的交易所账户",
    desc: "AlphaLynx 绝不触碰、不托管、不归集任何用户资金；您可随时在交易所后台一键吊销或修改 API Key 权限。",
    spec: "100% 非托管架构",
  },
  {
    id: "ip-whitelist",
    title: "平台固定出口 IP 白名单",
    desc: "系统自动展示平台交易引擎专属出口 IP 列表，引导您在 OKX / Binance 后台开启 API IP 白名单，杜绝 Key 泄露越权。",
    spec: "Egress IP Whitelisting",
  },
  {
    id: "totp-rls",
    title: "TOTP 2FA + PostgreSQL RLS 多租户隔离",
    desc: "支持 Google Authenticator 动态验证码、登录设备管理与异地提醒；数据库层强制行级安全策略确保跨租户零越权。",
    spec: "Argon2 + JWT 轮换 + RLS",
  },
];

export interface PricingTier {
  id: "free" | "pro" | "elite" | "team";
  name: string;
  tagline: string;
  monthlyPriceUsd: number;
  annualMonthlyUsd: number;
  recommended?: boolean;
  ctaLabel: string;
  features: string[];
}

export const PRICING_TIERS: PricingTier[] = [
  {
    id: "free",
    name: "Free 体验版",
    tagline: "零门槛体验全流程模拟盘与基础雷达",
    monthlyPriceUsd: 0,
    annualMonthlyUsd: 0,
    ctaLabel: "免费注册体验",
    features: [
      "官方模拟盘 & 本地影子盘不限时体验",
      "最多运行 2 个活跃机器人",
      "Lynx Radar 延迟 5 分钟前 10 机会预览",
      "基础回测（近 90 天历史数据）",
      "Lynx Shield 全套硬编码风控保护",
    ],
  },
  {
    id: "pro",
    name: "Pro 专业版",
    tagline: "适合高频实盘纪律交易者的核心主力方案",
    monthlyPriceUsd: 49,
    annualMonthlyUsd: 39,
    recommended: true,
    ctaLabel: "选择 Pro 方案",
    features: [
      "解锁 Lynx Radar 全量无延迟实时机会流",
      "最多同时运行 15 个实盘/模拟盘机器人",
      "DeepSeek 多专家委员会每日 120 次会诊",
      "完整 2 年历史回测 + Optuna 参数寻优",
      "多交易所私有 WebSocket 秒级账户同步",
    ],
  },
  {
    id: "elite",
    name: "Elite 旗舰版",
    tagline: "面向高阶量化与自动化动态轮动玩家",
    monthlyPriceUsd: 149,
    annualMonthlyUsd: 119,
    ctaLabel: "升级 Elite",
    features: [
      "最多 50 个并发机器人 + 期权/套利策略全开",
      "自定义条件树筛选器 + RadarUniverse 动态币池轮动",
      "DeepSeek 每日 600 次调用 + AI 托管模式",
      "Walk-Forward 与蒙特卡洛稳健性深度检验",
      "OpenAPI / Webhook 专属低延迟通道",
    ],
  },
  {
    id: "team",
    name: "Team 机构协作版",
    tagline: "投研团队、资管工作室与多子账户协作",
    monthlyPriceUsd: 399,
    annualMonthlyUsd: 319,
    ctaLabel: "联系企业顾问",
    features: [
      "无限机器人配额 + 独立多租户与 RBAC 角色权限",
      "支持自定义私有 LLM（Qwen/GPT/本地部署）",
      "全量审计日志导出、Prometheus 监控对接",
      "定制风控策略与专属技术支持群",
      "SLA 99.95% 高可用保障",
    ],
  },
];

export interface ConfigurableStatItem {
  id: string;
  label: string;
  value: string;
  note: string;
}

/** 后台可配置的平台统计数据默认值 */
export const DEFAULT_PLATFORM_STATS: ConfigurableStatItem[] = [
  { id: "pairs", label: "实时监控交易对", value: "5,000+", note: "覆盖现货 / 永续 / 交割 / 期权" },
  { id: "latency", label: "事件推送 P95 目标延迟", value: "< 500ms", note: "交易所 WebSocket → 浏览器" },
  { id: "strategies", label: "内置同构策略数", value: "17+", note: "回测与实盘零修改共用接口" },
  { id: "risk-layers", label: "风控责任链层级", value: "6 层", note: "硬编码一票否决不可绕过" },
];

export interface ConfigurableTestimonial {
  id: string;
  author: string;
  role: string;
  quote: string;
  tag: string;
}

/** 后台可配置的用户评价占位示例数据 */
export const DEFAULT_TESTIMONIALS: ConfigurableTestimonial[] = [
  {
    id: "t-1",
    author: "陈明宇（示例用户）",
    role: "全职加密衍生品交易员 · 使用稳健模式",
    quote:
      "最看重 Lynx Shield 的日亏损熔断不可关闭机制，帮我在极端插针行情中守住了回撤底线；而且雷达与交易终端完全无需刷新。",
    tag: "风控纪律",
  },
  {
    id: "t-2",
    author: "Alex Wang（示例用户）",
    role: "量化策略开发者 · Elite 订阅",
    quote:
      "以前自己写 CCXT 脚本最怕私有流断线和精度问题。AlphaLynx 把回测、影子盘和交易所官方模拟盘做在同一套接口上，验证效率提升非常明显。",
    tag: "同构架构",
  },
  {
    id: "t-3",
    author: "林若溪（示例用户）",
    role: "多账户套利玩家 · Pro 订阅",
    quote:
      "绑定 API 时系统强制检测并拦截了提现权限，加上固定 IP 白名单，安全感远超传统托管跟单平台。",
    tag: "非托管安全",
  },
];

export interface FaqItem {
  id: string;
  question: string;
  answer: string;
}

export const FAQ_ITEMS: FaqItem[] = [
  {
    id: "custody",
    question: "AlphaLynx 会托管我的资金吗？",
    answer:
      "绝对不会。您的所有资金始终保存在您本人的 OKX、Binance 等交易所账户内。绑定 API Key 时系统会强制校验权限，任何包含提现（Withdraw）权限的 Key 都会被拒绝绑定。",
  },
  {
    id: "ai-direct-order",
    question: "AI（DeepSeek）会直接替我绕过风控下单吗？",
    answer:
      "不会。AI 多专家委员会仅作为决策辅助与信号过滤层输出结构化提案，所有开平仓请求必须依次通过 Lynx Shield 的 6 层硬编码风控审核，风控引擎拥有一票否决权。",
  },
  {
    id: "paper-trading",
    question: "什么是官方模拟盘和本地影子盘，两者有什么区别？",
    answer:
      "官方模拟盘直连交易所官方 Demo / Testnet 接口并走真实私有 WebSocket；本地影子盘则接入实盘真实行情并在本地按盘口与手续费规则撮合，适合在测试网流动性与实盘不一致时做更贴近真实滑点的策略验证。",
  },
  {
    id: "no-guarantee",
    question: "使用量化机器人和 AI 策略会有收益保障吗？",
    answer:
      "任何数字资产及量化交易均不存在收益保障或本金保全承诺。市场行情随时可能发生黑天鹅事件或结构变化，历史回测表现不代表未来收益。AlphaLynx 的核心价值在于严格执行预设交易纪律、自动化风控止损与高效研究工具。",
  },
  {
    id: "manual-sync",
    question: "我在交易所 App 手动平仓或下单，平台能同步吗？",
    answer:
      "可以。平台为每个已绑定账户维持独立的私有 WebSocket 长连接并每 60 秒执行一次 REST 全量校对，您在交易所 App 中的手动委托、成交与持仓变化都会实时同步至终端界面。",
  },
];

export const DELAYED_RADAR_FALLBACK_OPPORTUNITIES = [
  {
    id: "demo-1",
    exchange: "okx",
    symbol: "BTC/USDT:USDT",
    opportunity_type: "trend_breakout",
    score: 88.6,
    change24hPct: 4.18,
    fundingRatePct: 0.0112,
    ai_summary: "【延迟预览】放量突破关键阻力，多周期均线保持向上发散",
  },
  {
    id: "demo-2",
    exchange: "binance",
    symbol: "ETH/USDT:USDT",
    opportunity_type: "funding_arb",
    score: 84.2,
    change24hPct: 5.42,
    fundingRatePct: 0.0285,
    ai_summary: "【延迟预览】永续正资金费率维持高位，Delta 中性套利空间显著",
  },
  {
    id: "demo-3",
    exchange: "okx",
    symbol: "SOL/USDT:USDT",
    opportunity_type: "trend_breakout",
    score: 81.5,
    change24hPct: -1.94,
    fundingRatePct: 0.0085,
    ai_summary: "【延迟预览】回踩前高支撑区间，波动率收敛等待方向选择",
  },
  {
    id: "demo-4",
    exchange: "bybit",
    symbol: "ARB/USDT:USDT",
    opportunity_type: "range_grid",
    score: 77.9,
    change24hPct: 2.35,
    fundingRatePct: 0.0061,
    ai_summary: "【延迟预览】24h 振幅稳定且盘口深度充足，匹配震荡网格区间",
  },
  {
    id: "demo-5",
    exchange: "binance",
    symbol: "AVAX/USDT:USDT",
    opportunity_type: "oversold_bounce",
    score: 75.4,
    change24hPct: -3.12,
    fundingRatePct: -0.0042,
    ai_summary: "【延迟预览】RSI 触及超卖阈值并出现买盘深度回补信号",
  },
] as const;

export const DELAYED_TREEMAP_NODES = [
  { symbol: "BTC/USDT", volumeUsdt: 920_000_000, changePct: 4.18 },
  { symbol: "ETH/USDT", volumeUsdt: 780_000_000, changePct: 5.42 },
  { symbol: "SOL/USDT", volumeUsdt: 520_000_000, changePct: -1.94 },
  { symbol: "ARB/USDT", volumeUsdt: 360_000_000, changePct: 2.35 },
  { symbol: "AVAX/USDT", volumeUsdt: 320_000_000, changePct: -3.12 },
  { symbol: "LINK/USDT", volumeUsdt: 280_000_000, changePct: 3.64 },
  { symbol: "DOGE/USDT", volumeUsdt: 240_000_000, changePct: 1.82 },
  { symbol: "OP/USDT", volumeUsdt: 210_000_000, changePct: -1.21 },
];
