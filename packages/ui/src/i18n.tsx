"use client";

import { useLocale, useTranslations } from "next-intl";
import { createContext, useContext, type ReactElement, type ReactNode } from "react";

export type UiLocale = "zh-CN" | "en" | "zh-TW";

export const UI_MESSAGES = {
  "zh-CN": {
    LynxUI: {
      live: "实时",
      connecting: "连接中",
      reconnecting: "重连中",
      disconnected: "已断开",
      staleWarning: "数据超过 {seconds} 秒未更新，请检查实时通道",
      simulatedRibbon: "模拟盘 · 非实盘资金",
      simulatedDemo: "交易所官方模拟盘 · 真实 API 下单",
      simulatedTestnet: "交易所测试网 · 真实 API 下单",
      simulatedShadow: "本地影子盘（无 API 虚拟撮合）",
      emptyTitle: "暂无数据",
      emptyDesc: "当前筛选条件下未发现匹配记录",
      confirmDangerPlaceholder: "请输入 {phrase} 确认执行此危险操作",
      confirmDangerBtn: "确认执行",
      cancel: "取消",
      columns: "列设置",
      searchPlaceholder: "搜索...",
      pageInfo: "第 {page} / {total} 页",
      prevPage: "上一页",
      nextPage: "下一页",
      price: "价格",
      amount: "数量",
      total: "累计",
      time: "时间",
      fundingCountdown: "距下期资金费率结算",
      bid: "买盘",
      ask: "卖盘",
      equity: "账户权益",
      drawdown: "回撤",
      monthReturn: "月度收益热力图",
      allocation: "资产配置占比",
      treemap: "全市场涨跌热力图",
      orderbook: "实时盘口深度",
      tradesTape: "实时逐笔成交",
    },
  },
  en: {
    LynxUI: {
      live: "LIVE",
      connecting: "Connecting",
      reconnecting: "Reconnecting",
      disconnected: "Offline",
      staleWarning: "Data stale for over {seconds}s — verify stream",
      simulatedRibbon: "SIMULATED · Non-Live Funds",
      simulatedDemo: "Exchange Official Demo · Real API",
      simulatedTestnet: "Exchange Testnet · Real API",
      simulatedShadow: "Local Shadow (Virtual Matching)",
      emptyTitle: "No Data Available",
      emptyDesc: "No matching records found for the current filters",
      confirmDangerPlaceholder: "Type {phrase} to confirm",
      confirmDangerBtn: "Confirm Action",
      cancel: "Cancel",
      columns: "Columns",
      searchPlaceholder: "Filter...",
      pageInfo: "Page {page} of {total}",
      prevPage: "Prev",
      nextPage: "Next",
      price: "Price",
      amount: "Size",
      total: "Total",
      time: "Time",
      fundingCountdown: "Next Funding Settlement",
      bid: "Bid",
      ask: "Ask",
      equity: "Equity",
      drawdown: "Drawdown",
      monthReturn: "Monthly Return Heatmap",
      allocation: "Portfolio Allocation",
      treemap: "Market Treemap",
      orderbook: "Order Book",
      tradesTape: "Trades Tape",
    },
  },
  "zh-TW": {
    LynxUI: {
      live: "即時",
      connecting: "連線中",
      reconnecting: "重連中",
      disconnected: "已中斷",
      staleWarning: "資料超過 {seconds} 秒未更新，請檢查即時通道",
      simulatedRibbon: "模擬盤 · 非實盤資金",
      simulatedDemo: "交易所官方模擬盤 · 真實 API 下單",
      simulatedTestnet: "交易所測試網 · 真實 API 下單",
      simulatedShadow: "本地影子盤（無 API 虛擬撮合）",
      emptyTitle: "暫無資料",
      emptyDesc: "目前篩選條件下未找到符合項目",
      confirmDangerPlaceholder: "請輸入 {phrase} 確認執行高危操作",
      confirmDangerBtn: "確認執行",
      cancel: "取消",
      columns: "欄位設定",
      searchPlaceholder: "搜尋...",
      pageInfo: "第 {page} / {total} 頁",
      prevPage: "上一頁",
      nextPage: "下一頁",
      price: "價格",
      amount: "數量",
      total: "累計",
      time: "時間",
      fundingCountdown: "距下期資金費率結算",
      bid: "買盤",
      ask: "賣盤",
      equity: "帳戶權益",
      drawdown: "回撤",
      monthReturn: "月度收益熱力圖",
      allocation: "資產配置佔比",
      treemap: "全市場漲跌熱力圖",
      orderbook: "即時盤口深度",
      tradesTape: "即時逐筆成交",
    },
  },
} as const;

export type UiMessageKey = keyof (typeof UI_MESSAGES)["zh-CN"]["LynxUI"];

const FallbackLocaleContext = createContext<UiLocale>("zh-CN");

/**
 * 供独立测试或未包裹 NextIntlClientProvider 时注入本地语言。
 */
export function LynxLocaleFallbackProvider({
  locale,
  children,
}: {
  locale: UiLocale;
  children: ReactNode;
}): ReactElement {
  return <FallbackLocaleContext.Provider value={locale}>{children}</FallbackLocaleContext.Provider>;
}

/**
 * 统一国际化翻译 Hook：优先使用 next-intl（NextIntlClientProvider），缺失时自动降级为内置字典。
 */
export function useLynxUiTranslation(): {
  locale: UiLocale;
  t: (key: UiMessageKey, vars?: Record<string, string | number>) => string;
} {
  const fallbackLocale = useContext(FallbackLocaleContext);

  let activeLocale: UiLocale = fallbackLocale;
  let intlT: ((key: string, values?: Record<string, string | number>) => string) | null = null;

  try {
    const loc = useLocale();
    if (loc === "en" || loc === "zh-TW" || loc === "zh-CN") {
      activeLocale = loc;
    }
    const translator = useTranslations("LynxUI");
    intlT = (key: string, values?: Record<string, string | number>): string =>
      translator(key, values);
  } catch {
    // 非 next-intl 上下文（如单测或无 Provider）时使用安全兜底翻译函数
  }

  const t = (key: UiMessageKey, vars?: Record<string, string | number>): string => {
    if (intlT !== null) {
      try {
        return intlT(key, vars);
      } catch {
        // 缺失键回退至组件库默认多语言词典
      }
    }
    let template: string = UI_MESSAGES[activeLocale].LynxUI[key];
    if (vars) {
      for (const [k, v] of Object.entries(vars)) {
        template = template.replaceAll(`{${k}}`, String(v));
      }
    }
    return template;
  };

  return { locale: activeLocale, t };
}
