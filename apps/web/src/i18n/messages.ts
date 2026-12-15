export type AppLocale = "zh-CN" | "en" | "zh-TW";

export interface LocaleMessages {
  brand: string;
  slogan: string;
  navTerminal: string;
  navVaults: string;
  navTemplates: string;
  navRiskLab: string;
  navDataHub: string;
  navRadar: string;
  navLab: string;
  navCouncil: string;
  navHub: string;
  navTrackRecords: string;
  navSettings: string;
  enterTerminal: string;
  login: string;
  register: string;
  nonCustodialNote: string;
  shieldVetoNote: string;
  xiaoLingTitle: string;
  askXiaoLingPlaceholder: string;
  send: string;
  vaultsTitle: string;
  vaultsSubtitle: string;
  quizTitle: string;
  lockboxTitle: string;
  templatesTitle: string;
  playbooksTitle: string;
  riskLabTitle: string;
  replayLabTitle: string;
  dataHubTitle: string;
  aiResearcherTitle: string;
  trackRecordTitle: string;
  riskDisclaimerShort: string;
}

export const MESSAGES: Record<AppLocale, LocaleMessages> = {
  "zh-CN": {
    brand: "AlphaLynx · 灵犀",
    slogan: "洞见先机，纪律执行 / See the Alpha. Trade with Discipline.",
    navTerminal: "交易终端 Lynx Terminal",
    navVaults: "资金仓与 8 大方案",
    navTemplates: "模板与情景剧本中心",
    navRiskLab: "组合风控与回放练兵场",
    navDataHub: "全景数据中心 2.0",
    navRadar: "机会雷达 Lynx Radar",
    navLab: "回测实验室 Lynx Lab",
    navCouncil: "AI 智囊团 & 研究员",
    navHub: "策略社区 Lynx Hub",
    navTrackRecords: "防篡改业绩见证",
    navSettings: "密钥与风控设置",
    enterTerminal: "进入交易终端",
    login: "登录",
    register: "注册",
    nonCustodialNote: "非托管架构：平台绝不托管资金，禁止绑定带提现权限 API Key",
    shieldVetoNote: "Lynx Shield 硬风控一票否决：日亏损与总回撤熔断不可关闭",
    xiaoLingTitle: "小灵 · AI 量化助手",
    askXiaoLingPlaceholder: "向小灵提问：解释稳健模式参数、雷达高分机会...",
    send: "发送",
    vaultsTitle: "资金仓隔离与 8 大赚U方案矩阵",
    vaultsSubtitle: "从 L0 零杠杆固收宝到 L4 亏损物理封顶火箭仓，本金隔离 + 利润保险箱全流程硬风控守护",
    quizTitle: "5 题资金人格测评与一键配置向导",
    lockboxTitle: "只进不出利润保险箱（Profit Lockbox）",
    templatesTitle: "260+ 多资金档策略模板与影子盘实证中心",
    playbooksTitle: "6 大市场情景剧本一键部署",
    riskLabTitle: "跨账户组合 VaR / CVaR 与黑天鹅压力测试",
    replayLabTitle: "1–100x 倍速行情回放练兵场",
    dataHubTitle: "数据仓 2.0：宏观、山寨季、25D Skew 与无幸存者偏差样本库",
    aiResearcherTitle: "AI 量化研究员（Elite 专属 · 禁止代码生成 · 多重检验惩罚）",
    trackRecordTitle: "HMAC-SHA256 防篡改系统核验业绩凭证",
    riskDisclaimerShort: "数字资产衍生品波动剧烈，历史回测与影子盘数据不代表未来结果；所有方案严格执行熔断且无固定回报承诺。",
  },
  en: {
    brand: "AlphaLynx",
    slogan: "See the Alpha. Trade with Discipline.",
    navTerminal: "Lynx Terminal",
    navVaults: "Vaults & 8 Earn Schemes",
    navTemplates: "Templates & Playbooks",
    navRiskLab: "Portfolio VaR & Replay Lab",
    navDataHub: "DataHub 2.0 Metrics",
    navRadar: "Lynx Radar",
    navLab: "Lynx Lab Backtest",
    navCouncil: "Lynx Council & Quant Researcher",
    navHub: "Lynx Hub Marketplace",
    navTrackRecords: "Verifiable Track Records",
    navSettings: "Keys & Risk Shield",
    enterTerminal: "Launch Terminal",
    login: "Sign In",
    register: "Sign Up",
    nonCustodialNote: "Non-Custodial: Withdrawal-enabled API keys are strictly rejected",
    shieldVetoNote: "Lynx Shield Hard Veto: Mandatory daily loss & drawdown circuit breakers",
    xiaoLingTitle: "XiaoLing · AI Quant Assistant",
    askXiaoLingPlaceholder: "Ask XiaoLing about risk modes, radar signals...",
    send: "Send",
    vaultsTitle: "Vault Isolation & 8 Earn Scheme Matrix",
    vaultsSubtitle: "From L0 zero-leverage yield to L4 loss-capped rocket vaults under mandatory Lynx Shield isolation",
    quizTitle: "5-Question Capital Personality Quiz",
    lockboxTitle: "One-Way Profit Lockbox",
    templatesTitle: "260+ Capital-Tiered Templates & Shadow Evidence",
    playbooksTitle: "6 Market Scenario Playbooks",
    riskLabTitle: "Cross-Account Portfolio VaR / CVaR & Black Swan Stress Tests",
    replayLabTitle: "1–100x Market Replay Lab",
    dataHubTitle: "DataHub 2.0: Macro, Altcoin Season, 25D Skew & Delisted-Aware Dataset",
    aiResearcherTitle: "AI Quant Researcher (Elite · No Code Gen · Multiple-Testing Guard)",
    trackRecordTitle: "HMAC-SHA256 Tamper-Proof Verifiable Track Records",
    riskDisclaimerShort: "Crypto markets carry high risk. Backtest and shadow metrics never guarantee future returns.",
  },
  "zh-TW": {
    brand: "AlphaLynx · 靈犀",
    slogan: "洞見先機，紀律執行 / See the Alpha. Trade with Discipline.",
    navTerminal: "交易終端 Lynx Terminal",
    navVaults: "資金倉與 8 大方案",
    navTemplates: "模板與情景劇本中心",
    navRiskLab: "組合風控與回放練兵場",
    navDataHub: "全景數據中心 2.0",
    navRadar: "機會雷達 Lynx Radar",
    navLab: "回測實驗室 Lynx Lab",
    navCouncil: "AI 智囊團 & 研究員",
    navHub: "策略社區 Lynx Hub",
    navTrackRecords: "防篡改業績見證",
    navSettings: "金鑰與風控設定",
    enterTerminal: "進入交易終端",
    login: "登入",
    register: "註冊",
    nonCustodialNote: "非託管架構：平台絕不託管資金，嚴禁綁定含提現權限 API Key",
    shieldVetoNote: "Lynx Shield 硬風控一票否決：日虧損與總回撤熔斷不可關閉",
    xiaoLingTitle: "小靈 · AI 量化助手",
    askXiaoLingPlaceholder: "向小靈提問：穩健模式參數、雷達高分機會...",
    send: "發送",
    vaultsTitle: "資金倉隔離與 8 大賺U方案矩陣",
    vaultsSubtitle: "從 L0 零槓桿固收寶到 L4 虧損封頂火箭倉，本金隔離 + 利潤保險箱全流程硬風控守護",
    quizTitle: "5 題資金人格測評與一鍵配置精靈",
    lockboxTitle: "只進不出利潤保險箱（Profit Lockbox）",
    templatesTitle: "260+ 多資金檔策略模板與影子盤實證中心",
    playbooksTitle: "6 大市場情景劇本一鍵部署",
    riskLabTitle: "跨帳戶組合 VaR / CVaR 與黑天鵝壓力測試",
    replayLabTitle: "1–100x 倍速行情回放練兵場",
    dataHubTitle: "數據倉 2.0：宏觀、山寨季、25D Skew 與含已下架樣本庫",
    aiResearcherTitle: "AI 量化研究員（Elite 專屬 · 嚴禁生成程式碼 · 多重檢驗懲罰）",
    trackRecordTitle: "HMAC-SHA256 防篡改系統核驗業績憑證",
    riskDisclaimerShort: "數位資產波動劇烈，歷史回測與影子盤實證不代表未來收益；系統執行強制熔斷但不保證獲利。",
  },
};
