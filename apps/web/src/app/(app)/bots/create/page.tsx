"use client";

import {
  Badge,
  Button,
  KlineChart,
  PriceText,
  TermTooltip,
  asStr,
  errMsg,
  useLynxToast,
  type KlineBar,
} from "@alphalynx/ui";
import {
  AlertTriangle,
  Bot,
  ChevronDown,
  ChevronUp,
  Coins,
  History,
  Info,
  ShieldCheck,
  Sparkles,
  Wand2,
} from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { AmountUnitInput } from "../../../../components/AmountUnitInput";
import {
  DEFAULT_DYNAMIC_HARVEST_CONFIG,
  DynamicHarvestCard,
} from "../../../../components/DynamicHarvestCard";
import { OptionsLadderPicker } from "../../../../components/OptionsLadderPicker";
import type { DynamicPositionConfigDto } from "@alphalynx/sdk";
import { SymbolSelector, type MarketCatalogItem } from "../../../../components/SymbolSelector";
import {
  ALL_17_STRATEGIES,
  MODE_CARDS,
  createBotSchema,
} from "../../../../lib/console/data";
import { useConsoleChannel, useConsoleRealtime } from "../../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../../store/useAppStore";

interface BackendStrategyMeta {
  key: string;
  name: string;
  category: string;
  supported_markets: string[];
  risk_level: string;
  min_capital_usdt: string;
  guide_zh?: {
    principle?: string;
    applicable_market?: string;
    risk?: string;
    capital_advice?: string;
  };
  default_params?: Record<string, unknown>;
  params_schema?: {
    properties?: Record<string, { title?: string; description?: string; default?: unknown; type?: string }>;
  };
}

const SHADOW_ACCOUNT_ID = "00000000-0000-0000-0000-000000000000";
const DRAFT_STORAGE_KEY = "alphalynx_bot_wizard_draft_v1";

type SmartPresetId = "best_range_grid" | "high_funding_arb" | "momentum_breakout" | "low_vol_mainstream";

interface UniversePresetMeta {
  id: SmartPresetId;
  name: string;
  badge: string;
  desc: string;
  default_max_symbols: number;
  min_score: number;
  exclude_meme: boolean;
  exclude_new_listings: boolean;
}

const DEFAULT_UNIVERSE_PRESETS: UniversePresetMeta[] = [
  {
    id: "best_range_grid",
    name: "全市场震荡网格最佳池",
    badge: "适合网格赚差价",
    desc: "自动筛选流动性好、处于震荡区间、避免极端单边暴涨暴跌的交易对",
    default_max_symbols: 3,
    min_score: 75,
    exclude_meme: true,
    exclude_new_listings: true,
  },
  {
    id: "high_funding_arb",
    name: "高资金费率套利精选",
    badge: "稳健吃费率",
    desc: "挑选永续合约正向费率年化排名靠前且深度充足的币种",
    default_max_symbols: 2,
    min_score: 70,
    exclude_meme: true,
    exclude_new_listings: true,
  },
  {
    id: "momentum_breakout",
    name: "放量趋势突破 Top N",
    badge: "顺势抓波段",
    desc: "聚焦 24h 成交放量明显、趋势结构清晰的热门机会币",
    default_max_symbols: 3,
    min_score: 80,
    exclude_meme: false,
    exclude_new_listings: true,
  },
  {
    id: "low_vol_mainstream",
    name: "低波动主流安全池",
    badge: "新手安心选",
    desc: "仅限 BTC/ETH/SOL 等顶级大盘主流币，抗插针、门槛清晰",
    default_max_symbols: 2,
    min_score: 65,
    exclude_meme: true,
    exclude_new_listings: true,
  },
];

interface WizardDraftPayload {
  accountId: string;
  shadowExchange: string;
  selectionMode: "auto" | "manual";
  universePreset: SmartPresetId;
  maxSymbols: number;
  rotationMinutes: number;
  cooldownMinutes: number;
  onRemoveAction: "keep_until_tp" | "smooth_rotate";
  whitelistText: string;
  blacklistText: string;
  excludeMeme: boolean;
  excludeNew: boolean;
  symbol: string;
  selectedSymbols: string[];
  allocatedUsdt: string;
  templateId: string;
  marketType: "spot" | "linear_perp" | "inverse_perp" | "delivery" | "option";
  strategyCode: string;
  tradingMode: "conservative" | "steady" | "balanced" | "aggressive" | "extreme" | "ai_managed" | "custom";
  gridRangePct: number;
  gridCount: number;
  stopLossPct: number;
  takeProfitPct: number;
  updatedAt?: string;
}

interface AccountOption {
  id: string;
  label: string;
  desc: string;
  exchange: string;
  env: "shadow" | "demo" | "testnet" | "live";
}

interface ExpressTemplate {
  id: string;
  title: string;
  tag: string;
  plainDesc: string;
  strategyCode: string;
  marketType: "spot" | "linear_perp";
  tradingMode: "conservative" | "steady" | "balanced" | "ai_managed";
  minCapitalUsdt: number;
  minPerGridUsdt: number;
  defaultRangePct: number;
  defaultGridCount: number;
  defaultStopLossPct: number;
  defaultTakeProfitPct: number;
}

const EXPRESS_TEMPLATES: ExpressTemplate[] = [
  {
    id: "grid_steady",
    title: "震荡低吸高抛（智能网格）",
    tag: "新手最常用",
    plainDesc: "适合价格上下波动时自动低买高卖赚差价，越震荡越容易成交。",
    strategyCode: "spot_grid",
    marketType: "spot",
    tradingMode: "steady",
    minCapitalUsdt: 60,
    minPerGridUsdt: 10,
    defaultRangePct: 8,
    defaultGridCount: 8,
    defaultStopLossPct: 6,
    defaultTakeProfitPct: 10,
  },
  {
    id: "dca_save",
    title: "分批抄底定投（AI 定投）",
    tag: "适合 20U–50U 小资金",
    plainDesc: "按节奏小额分批买入，跌得越多买得越勤快，达到盈利目标自动止盈。",
    strategyCode: "smart_dca",
    marketType: "spot",
    tradingMode: "conservative",
    minCapitalUsdt: 20,
    minPerGridUsdt: 5,
    defaultRangePct: 10,
    defaultGridCount: 5,
    defaultStopLossPct: 5,
    defaultTakeProfitPct: 12,
  },
  {
    id: "trend_wave",
    title: "顺势自动抓波段（趋势追踪）",
    tag: "中大波动",
    plainDesc: "识别上涨或下跌大方向后再顺势跟进，同时随价格上涨自动上移止损锁利。",
    strategyCode: "trend_following",
    marketType: "linear_perp",
    tradingMode: "balanced",
    minCapitalUsdt: 50,
    minPerGridUsdt: 15,
    defaultRangePct: 12,
    defaultGridCount: 4,
    defaultStopLossPct: 3.5,
    defaultTakeProfitPct: 9,
  },
  {
    id: "funding_carry",
    title: "稳吃资金费率（Delta 中性）",
    tag: "低波动优选",
    plainDesc: "同时买现货 + 开空单对冲涨跌风险，主要赚取合约资金费率收益。",
    strategyCode: "funding_arbitrage",
    marketType: "linear_perp",
    tradingMode: "conservative",
    minCapitalUsdt: 200,
    minPerGridUsdt: 100,
    defaultRangePct: 6,
    defaultGridCount: 4,
    defaultStopLossPct: 3,
    defaultTakeProfitPct: 6,
  },
];

const QUICK_AMOUNTS = ["20", "50", "200", "1000"] as const;

const MARKET_TYPE_TABS: Array<{ id: "spot" | "linear_perp" | "inverse_perp" | "delivery" | "option"; label: string }> = [
  { id: "spot", label: "现货" },
  { id: "linear_perp", label: "U 本位永续" },
  { id: "inverse_perp", label: "币本位" },
  { id: "delivery", label: "交割" },
  { id: "option", label: "期权" },
];

function CreateBotWizardInner(): ReactElement {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const setPageContext = useAppStore((s) => s.setPageContext);

  const initialSymbol = searchParams.get("symbol") ?? "BTC/USDT:USDT";
  const initialStrategy = searchParams.get("strategy") ?? "spot_grid";
  const initialExchange = searchParams.get("exchange") ?? "okx";
  const initialMarketTypeRaw = searchParams.get("market_type");
  const initialMarketType: "spot" | "linear_perp" | "inverse_perp" | "delivery" | "option" =
    initialMarketTypeRaw === "linear_perp" ||
    initialMarketTypeRaw === "inverse_perp" ||
    initialMarketTypeRaw === "delivery" ||
    initialMarketTypeRaw === "option"
      ? initialMarketTypeRaw
      : initialSymbol.includes(":USDT")
        ? "linear_perp"
        : "spot";

  const [accountsList, setAccountsList] = useState<AccountOption[]>([
    {
      id: SHADOW_ACCOUNT_ID,
      label: "系统自带 10,000 模拟 U（影子盘）",
      desc: "免绑定任何交易所 API，用实时真行情零成本试跑",
      exchange: initialExchange,
      env: "shadow",
    },
  ]);

  const [accountId, setAccountId] = useState<string>(SHADOW_ACCOUNT_ID);
  const [shadowExchange, setShadowExchange] = useState<string>(initialExchange);
  const [selectionMode, setSelectionMode] = useState<"auto" | "manual">(
    searchParams.get("symbol") ? "manual" : "auto"
  );
  const [symbol, setSymbol] = useState<string>(initialSymbol);
  const [selectedSymbols, setSelectedSymbols] = useState<string[]>([initialSymbol]);
  const [activeCatalogItem, setActiveCatalogItem] = useState<MarketCatalogItem | null>(null);
  const [allocatedUsdt, setAllocatedUsdt] = useState<string>("50");
  const [templateId, setTemplateId] = useState<string>(
    EXPRESS_TEMPLATES.find((t) => t.strategyCode === initialStrategy)?.id ?? "grid_steady"
  );

  // 模式 A · 系统智能选币池配置
  const [presets, setPresets] = useState<UniversePresetMeta[]>(DEFAULT_UNIVERSE_PRESETS);
  const [universePreset, setUniversePreset] = useState<SmartPresetId>("best_range_grid");
  const [maxSymbols, setMaxSymbols] = useState<number>(3);
  const [rotationMinutes, setRotationMinutes] = useState<number>(240);
  const [cooldownMinutes, setCooldownMinutes] = useState<number>(60);
  const [onRemoveAction, setOnRemoveAction] = useState<"keep_until_tp" | "smooth_rotate">("keep_until_tp");
  const [whitelistText, setWhitelistText] = useState<string>("");
  const [blacklistText, setBlacklistText] = useState<string>("");
  const [excludeMeme, setExcludeMeme] = useState<boolean>(true);
  const [excludeNew, setExcludeNew] = useState<boolean>(true);
  const [smartPreview, setSmartPreview] = useState<{
    matched_count: number;
    summary_text: string;
    selected: Array<{
      symbol: string;
      base: string;
      score: number;
      price: number;
      change24h_pct: number;
      funding_pct: number;
      reason: string;
      locked_whitelist: boolean;
    }>;
  } | null>(null);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);

  // 核心交互参数（实时联动左侧 K 线预演图）
  const [gridRangePct, setGridRangePct] = useState<number>(8);
  const [gridCount, setGridCount] = useState<number>(6);
  const [stopLossPct, setStopLossPct] = useState<number>(5);
  const [takeProfitPct, setTakeProfitPct] = useState<number>(10);

  // 自动配好但允许展开的高级专家参数
  const [showExpert, setShowExpert] = useState<boolean>(false);
  const [marketType, setMarketType] = useState<
    "spot" | "linear_perp" | "inverse_perp" | "delivery" | "option"
  >(initialMarketType);
  const [tradingMode, setTradingMode] = useState<
    "conservative" | "steady" | "balanced" | "aggressive" | "extreme" | "ai_managed" | "custom"
  >("steady");
  const [strategyCode, setStrategyCode] = useState<string>(initialStrategy);
  const [marginMode, setMarginMode] = useState<"isolated" | "cross">("isolated");
  const [postOnly, setPostOnly] = useState<boolean>(true);
  const [atrMult, setAtrMult] = useState<string>("2.2");
  const [timeframe, setTimeframe] = useState<string>("smart");
  const [dynamicHarvest, setDynamicHarvest] = useState<DynamicPositionConfigDto>(
    DEFAULT_DYNAMIC_HARVEST_CONFIG
  );
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [nlPrompt, setNlPrompt] = useState<string>("");
  const [acceptRiskAck, setAcceptRiskAck] = useState<boolean>(true);

  const [klines, setKlines] = useState<KlineBar[]>([]);
  const [liveSpotPrice, setLiveSpotPrice] = useState<number>(0);
  const [klineLoading, setKlineLoading] = useState<boolean>(true);
  const [formError, setFormError] = useState<string | null>(null);
  const [launching, setLaunching] = useState<boolean>(false);
  const [pendingDraft, setPendingDraft] = useState<WizardDraftPayload | null>(null);
  const draftInitializedRef = useRef<boolean>(false);
  const [strategyCatalog, setStrategyCatalog] = useState<BackendStrategyMeta[]>(() =>
    ALL_17_STRATEGIES.map((s) => ({
      key: s.code,
      name: s.name,
      category: s.category,
      supported_markets: ["spot", "linear_perp", "inverse_perp"],
      risk_level: "medium",
      min_capital_usdt: String(s.minCapitalUsdt),
      guide_zh: { principle: s.description },
      default_params: {},
    }))
  );
  const [strategySearch, setStrategySearch] = useState<string>("");
  const [fundingDiag, setFundingDiag] = useState<{
    sufficient: boolean;
    active_available_usdt: number;
    suggested_max_usdt: number;
    human_message: string;
    other_sources: Array<{ type: string; id: string; label: string; available_usdt: number; hint: string }>;
  } | null>(null);

  const selectedTemplate = useMemo(
    () => EXPRESS_TEMPLATES.find((t) => t.id === templateId) ?? EXPRESS_TEMPLATES[0],
    [templateId]
  );

  const selectedStrategyMeta = useMemo(
    () => strategyCatalog.find((s) => s.key === strategyCode) ?? strategyCatalog[0],
    [strategyCatalog, strategyCode]
  );
  const selectedStrategy = useMemo(() => {
    const f17 = ALL_17_STRATEGIES.find((s) => s.code === strategyCode);
    if (f17) return f17;
    const props = selectedStrategyMeta?.params_schema?.properties ?? {};
    const derivedSchema = Object.entries(props).slice(0, 4).map(([k, v]) => ({
      key: k,
      label: v.title ?? k,
      type: "number" as const,
      defaultValue: v.default !== undefined ? asStr(v.default, "") : "",
      tooltip: v.description ?? "",
    }));
    const fallbackItem = ALL_17_STRATEGIES[0];
    return {
      code: selectedStrategyMeta?.key ?? strategyCode,
      name: selectedStrategyMeta?.name ?? strategyCode,
      batch: fallbackItem?.batch ?? "MVP",
      category: selectedStrategyMeta?.category ?? "quant",
      riskLevel: fallbackItem?.riskLevel ?? "中",
      markets: selectedStrategyMeta?.supported_markets ?? ["spot", "linear_perp"],
      minCapitalUsdt: Number(selectedStrategyMeta?.min_capital_usdt ?? 50),
      regime: fallbackItem?.regime ?? "全天候",
      allowedModes: fallbackItem?.allowedModes ?? ["steady", "balanced", "aggressive"],
      description: selectedStrategyMeta?.guide_zh?.principle ?? "后端全自动量化策略引擎实时托管执行",
      principleSteps: fallbackItem?.principleSteps ?? [],
      sampleBacktest: fallbackItem?.sampleBacktest ?? {
        returnPct: 0,
        annualizedPct: 0,
        maxDrawdownPct: 0,
        sharpe: 0,
        winRatePct: 0,
      },
      paramSchema: derivedSchema,
    };
  }, [selectedStrategyMeta, strategyCode]);

  const compatibleStrategies = useMemo(() => {
    const q = strategySearch.trim().toLowerCase();
    return strategyCatalog.filter((s) => {
      const mOk =
        !Array.isArray(s.supported_markets) ||
        s.supported_markets.length === 0 ||
        s.supported_markets.includes(marketType);
      if (!mOk) return false;
      if (!q) return true;
      return (
        s.name.toLowerCase().includes(q) ||
        s.key.toLowerCase().includes(q) ||
        s.category.toLowerCase().includes(q)
      );
    });
  }, [marketType, strategyCatalog, strategySearch]);

  const handleMarketTypeSwitch = useCallback(
    (nextMt: "spot" | "linear_perp" | "inverse_perp" | "delivery" | "option") => {
      setMarketType(nextMt);
      const baseCoin = (symbol.split("/")[0]?.split("-")[0] ?? "BTC").toUpperCase();
      if (nextMt === "spot") setSymbol(`${baseCoin}/USDT`);
      else if (nextMt === "linear_perp") setSymbol(`${baseCoin}/USDT:USDT`);
      else if (nextMt === "inverse_perp") setSymbol(`${baseCoin}/USD:${baseCoin}`);
      else if (nextMt === "delivery") setSymbol(`${baseCoin}/USDT:261226`);
      else setSymbol(`${baseCoin}-261225-95000-C`);

      const cur = strategyCatalog.find((s) => s.key === strategyCode);
      const supports =
        cur && Array.isArray(cur.supported_markets) && cur.supported_markets.includes(nextMt);
      if (!supports) {
        const preferredOrder: Record<string, string[]> = {
          option: ["covered_call", "cash_secured_put", "option_iron_condor", "option_volatility_arb"],
          delivery: ["basis_arbitrage", "basis_rollover"],
          inverse_perp: ["ai_autopilot_trader", "futures_grid", "trend_following"],
          linear_perp: ["ai_autopilot_trader", "futures_grid", "funding_arbitrage", "trend_following"],
          spot: ["spot_grid", "smart_dca", "ai_autopilot_trader"],
        };
        const candidates = preferredOrder[nextMt] ?? [];
        const match =
          candidates.find((k) => strategyCatalog.some((s) => s.key === k)) ??
          strategyCatalog.find((s) => s.supported_markets.includes(nextMt))?.key;
        if (match) setStrategyCode(match);
      }
    },
    [strategyCatalog, strategyCode, symbol]
  );

  const activeAccount = useMemo(
    () => accountsList.find((a) => a.id === accountId),
    [accountsList, accountId]
  );
  const isShadowSelected = !activeAccount || activeAccount.env === "shadow" || accountId === SHADOW_ACCOUNT_ID;
  const activeExchange = isShadowSelected ? shadowExchange : activeAccount.exchange;
  const liveCreateTickerCh = useMemo(
    () => `public:ticker.${(activeExchange || "okx").toLowerCase()}.${symbol.replace(/[/:]/g, "-")}`,
    [activeExchange, symbol]
  );
  const liveCreateTicker = useConsoleChannel<{ last?: number | string }>(liveCreateTickerCh);
  useEffect(() => {
    const px = Number(liveCreateTicker.data?.last ?? 0);
    if (Number.isFinite(px) && px > 0) {
      setLiveSpotPrice(px);
    }
  }, [liveCreateTicker.data]);
  const isMultiSymbolStrategy =
    strategyCode === "rebalance" || strategyCode === "stat_arb" || strategyCode === "funding_arbitrage";
  const isOptionsMode =
    marketType === "option" || strategyCode === "covered_call" || strategyCode === "cash_secured_put";

  useEffect(() => {
    setPageContext({
      route: "/bots/create",
      title: "3 步极速建机器人",
      symbol,
    });
  }, [setPageContext, symbol]);

  // 加载预设智能选币规则包
  useEffect(() => {
    let cancelled = false;
    void apiClient
      .listUniversePresets()
      .then((res) => {
        if (!cancelled && Array.isArray(res.data) && res.data.length > 0) {
          setPresets(res.data);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [apiClient]);

  // 检测并加载未完成向导草稿（本地 + 服务端）
  useEffect(() => {
    if (draftInitializedRef.current) return;
    draftInitializedRef.current = true;
    if (searchParams.get("symbol")) {
      return;
    }
    let localDraft: WizardDraftPayload | null = null;
    try {
      const raw = window.localStorage.getItem(DRAFT_STORAGE_KEY);
      if (raw) {
        localDraft = JSON.parse(raw) as WizardDraftPayload;
      }
    } catch {
      localDraft = null;
    }
    if (localDraft?.symbol) {
      setPendingDraft(localDraft);
    }
    if (accessToken) {
      void apiClient
        .getBotDraft("create_wizard")
        .then((res) => {
          const remote = res.data?.payload_json as Partial<WizardDraftPayload> | undefined;
          if (remote && typeof remote.symbol === "string") {
            setPendingDraft({
              ...(localDraft ?? {}),
              ...(remote as WizardDraftPayload),
              ...(res.data?.updated_at ? { updatedAt: res.data.updated_at } : {}),
            });
          }
        })
        .catch(() => undefined);
    }
  }, [accessToken, apiClient, searchParams]);

  const restoreDraft = useCallback((): void => {
    if (!pendingDraft) return;
    setAccountId(pendingDraft.accountId || SHADOW_ACCOUNT_ID);
    setShadowExchange(pendingDraft.shadowExchange || "okx");
    setSelectionMode(pendingDraft.selectionMode);
    setUniversePreset(pendingDraft.universePreset);
    setMaxSymbols(pendingDraft.maxSymbols || 3);
    setRotationMinutes(pendingDraft.rotationMinutes || 240);
    setCooldownMinutes(pendingDraft.cooldownMinutes || 60);
    setOnRemoveAction(pendingDraft.onRemoveAction);
    setWhitelistText(pendingDraft.whitelistText || "");
    setBlacklistText(pendingDraft.blacklistText || "");
    setExcludeMeme(pendingDraft.excludeMeme);
    setExcludeNew(pendingDraft.excludeNew);
    setSymbol(pendingDraft.symbol || "BTC/USDT:USDT");
    setSelectedSymbols(
      Array.isArray(pendingDraft.selectedSymbols) && pendingDraft.selectedSymbols.length > 0
        ? pendingDraft.selectedSymbols
        : [pendingDraft.symbol || "BTC/USDT:USDT"]
    );
    setAllocatedUsdt(pendingDraft.allocatedUsdt || "50");
    setTemplateId(pendingDraft.templateId || "grid_steady");
    setMarketType(pendingDraft.marketType);
    setStrategyCode(pendingDraft.strategyCode || "spot_grid");
    setTradingMode(pendingDraft.tradingMode);
    setGridRangePct(pendingDraft.gridRangePct || 8);
    setGridCount(pendingDraft.gridCount || 6);
    setStopLossPct(pendingDraft.stopLossPct || 5);
    setTakeProfitPct(pendingDraft.takeProfitPct || 10);
    setPendingDraft(null);
    toast({ title: "已恢复上次未完成的机器人配置", variant: "success" });
  }, [pendingDraft, toast]);

  const discardDraft = useCallback((): void => {
    setPendingDraft(null);
    try {
      window.localStorage.removeItem(DRAFT_STORAGE_KEY);
    } catch {
      // ignore storage errors
    }
    if (accessToken) {
      void apiClient.deleteBotDraft("create_wizard").catch(() => undefined);
    }
  }, [accessToken, apiClient]);

  // 自动保存草稿（防抖 800ms）
  useEffect(() => {
    if (pendingDraft) return;
    const payload: WizardDraftPayload = {
      accountId,
      shadowExchange,
      selectionMode,
      universePreset,
      maxSymbols,
      rotationMinutes,
      cooldownMinutes,
      onRemoveAction,
      whitelistText,
      blacklistText,
      excludeMeme,
      excludeNew,
      symbol,
      selectedSymbols,
      allocatedUsdt,
      templateId,
      marketType,
      strategyCode,
      tradingMode,
      gridRangePct,
      gridCount,
      stopLossPct,
      takeProfitPct,
      updatedAt: new Date().toISOString(),
    };
    const timer = window.setTimeout(() => {
      try {
        window.localStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(payload));
      } catch {
        // ignore storage quota errors
      }
      if (accessToken) {
        void apiClient
          .upsertBotDraft(payload as unknown as Record<string, unknown>, "create_wizard")
          .catch(() => undefined);
      }
    }, 800);
    return () => {
      window.clearTimeout(timer);
    };
  }, [
    accessToken,
    accountId,
    allocatedUsdt,
    apiClient,
    blacklistText,
    cooldownMinutes,
    excludeMeme,
    excludeNew,
    gridCount,
    gridRangePct,
    marketType,
    maxSymbols,
    onRemoveAction,
    pendingDraft,
    rotationMinutes,
    selectedSymbols,
    selectionMode,
    shadowExchange,
    stopLossPct,
    strategyCode,
    symbol,
    takeProfitPct,
    templateId,
    tradingMode,
    universePreset,
    whitelistText,
  ]);

  // 加载用户已绑定交易所账户 + 始终把 10,000 模拟 U 放在首位
  useEffect(() => {
    const shadowOption: AccountOption = {
      id: SHADOW_ACCOUNT_ID,
      label: "系统自带 10,000 模拟 U（影子盘 · 推荐）",
      desc: "免绑定任何交易所 API，用实时真行情零成本试跑",
      exchange: "okx",
      env: "shadow",
    };
    void apiClient
      .listStrategies()
      .then((res) => {
        if (Array.isArray(res.data) && res.data.length > 0) {
          setStrategyCatalog(res.data as unknown as BackendStrategyMeta[]);
        }
      })
      .catch(() => {});
    if (!accessToken) {
      setAccountsList([shadowOption]);
      return;
    }
    void apiClient
      .listExchangeAccounts()
      .then((res) => {
        const bound: AccountOption[] = res.data.map((item) => ({
          id: asStr(item.id),
          label: `${asStr(item.label ?? item.exchange)} (${asStr(item.env, "demo").toUpperCase()})`,
          desc: `密钥指纹 ${asStr(item.masked_api_key, "****")} · ${item.status === "active" ? "连接正常" : "待验证"}`,
          exchange: asStr(item.exchange, "okx"),
          env: asStr(item.env, "demo") === "live"
            ? "live"
            : asStr(item.env, "demo") === "testnet"
              ? "testnet"
              : "demo",
        }));
        const preferred =
          bound.find((a) => a.exchange === "okx" && a.env === "demo") ??
          bound.find((a) => a.env === "demo" || a.env === "testnet") ??
          bound[0];
        setAccountsList(bound.length > 0 ? bound : [shadowOption]);
        if (preferred) {
          setAccountId((prev) => (prev === SHADOW_ACCOUNT_ID || !bound.some((b) => b.id === prev) ? preferred.id : prev));
        }
      })
      .catch(() => {
        setAccountsList([shadowOption]);
      });
  }, [accessToken, apiClient]);

  // 模式 A · 实时预览智能选币命中列表
  useEffect(() => {
    if (selectionMode !== "auto" || isOptionsMode) return;
    let cancelled = false;
    setPreviewLoading(true);
    const whitelist = whitelistText
      .split(/[,，\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const blacklist = blacklistText
      .split(/[,，\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    const timer = window.setTimeout(() => {
      void apiClient
        .previewSmartUniverse({
          preset: universePreset,
          exchange: activeExchange,
          market_type: marketType,
          max_symbols: maxSymbols,
          rotation_interval_minutes: rotationMinutes,
          cooldown_minutes: cooldownMinutes,
          on_remove_action: onRemoveAction,
          whitelist,
          blacklist,
          exclude_meme: excludeMeme,
          exclude_new_listings: excludeNew,
          capital_usdt: Number(allocatedUsdt) || 50,
        })
        .then((res) => {
          if (cancelled) return;
          setSmartPreview({
            matched_count: res.data.matched_count,
            summary_text: res.data.summary_text,
            selected: res.data.selected,
          });
          const topPick = res.data.selected[0]?.symbol;
          if (topPick) {
            setSymbol(topPick);
            setSelectedSymbols(res.data.selected.map((item) => item.symbol));
          }
        })
        .catch(() => {
          if (!cancelled) setSmartPreview(null);
        })
        .finally(() => {
          if (!cancelled) setPreviewLoading(false);
        });
    }, 280);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [
    activeExchange,
    allocatedUsdt,
    apiClient,
    blacklistText,
    cooldownMinutes,
    excludeMeme,
    excludeNew,
    isOptionsMode,
    marketType,
    maxSymbols,
    onRemoveAction,
    rotationMinutes,
    selectionMode,
    universePreset,
    whitelistText,
  ]);

  // 资金位置智能诊断（仅当登录后检测非影子盘或需资金核验）
  useEffect(() => {
    if (!accessToken || isShadowSelected) {
      setFundingDiag(null);
      return;
    }
    let cancelled = false;
    const reqAmt = Number(allocatedUsdt) || 50;
    const timer = window.setTimeout(() => {
      void apiClient
        .diagnoseFunding({
          required_usdt: reqAmt,
          account_id: accountId,
          environment: activeAccount.env,
        })
        .then((res) => {
          if (!cancelled) {
            setFundingDiag(res.data);
          }
        })
        .catch(() => {
          if (!cancelled) setFundingDiag(null);
        });
    }, 350);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [accessToken, accountId, activeAccount?.env, allocatedUsdt, apiClient, isShadowSelected]);

  // 根据所选账户与交易对实时拉取真实 K 线（用于右/下方 K 线交互预演）
  useEffect(() => {
    let cancelled = false;
    setKlineLoading(true);
    const ex = activeExchange || "binance";
    void Promise.allSettled([
      apiClient.getMarketKlines(ex, symbol, "15m", 50),
      apiClient.getMarketQuotes(),
    ]).then(([kRes, qRes]) => {
      if (cancelled) {
        return;
      }
      if (kRes.status === "fulfilled" && Array.isArray(kRes.value.data) && kRes.value.data.length > 0) {
        const bars: KlineBar[] = kRes.value.data.map((b, idx) => ({
          time:
            typeof b.open_time_ms === "number"
              ? Math.floor(b.open_time_ms / 1000)
              : typeof b.time === "number"
                ? b.time
                : Math.floor(Date.now() / 1000) - (50 - idx) * 900,
          open: Number(b.open ?? 0),
          high: Number(b.high ?? 0),
          low: Number(b.low ?? 0),
          close: Number(b.close ?? 0),
        }));
        setKlines(bars);
        const lastBar = bars[bars.length - 1];
        if (lastBar) {
          setLiveSpotPrice(lastBar.close);
        }
      } else {
        setKlines([]);
      }
      if (qRes.status === "fulfilled" && Array.isArray(qRes.value.data.quotes)) {
        const base = symbol.split("/")[0]?.split("-")[0] ?? "BTC";
        const match = qRes.value.data.quotes.find((q) => q.base.toUpperCase() === base.toUpperCase());
        if (match?.price) {
          setLiveSpotPrice(match.price);
        }
      }
      setKlineLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [activeExchange, apiClient, symbol]);

  const pickExpressTemplate = (tpl: ExpressTemplate): void => {
    setTemplateId(tpl.id);
    setStrategyCode(tpl.strategyCode);
    setMarketType(tpl.marketType);
    setTradingMode(tpl.tradingMode);
    setGridRangePct(tpl.defaultRangePct);
    setGridCount(tpl.defaultGridCount);
    setStopLossPct(tpl.defaultStopLossPct);
    setTakeProfitPct(tpl.defaultTakeProfitPct);
  };

  // 小资金（20-100U）实时下单门槛检查
  const numericCapital = Number(allocatedUsdt) || 0;
  const isGridLike = strategyCode === "spot_grid" || strategyCode === "futures_grid";
  const perGridUsdt = isGridLike ? numericCapital / Math.max(1, gridCount) : numericCapital;
  const minGridOrderThreshold = 10;
  const minTotalForBtc = symbol.startsWith("BTC") && isGridLike ? gridCount * 10 : selectedTemplate?.minCapitalUsdt ?? 20;

  const minNotionalWarning = useMemo(() => {
    if (numericCapital <= 0) {
      return "请输入大于 0 的投入金额（新手用 50 U 也可以起步）";
    }
    if (numericCapital < 20) {
      return "为了满足大多数交易所最小单笔下单额度，建议单台机器人至少投入 20 U。";
    }
    if (activeCatalogItem && !activeCatalogItem.is_capital_compatible && numericCapital < activeCatalogItem.min_required_usdt) {
      return `${activeCatalogItem.symbol} 在 ${activeCatalogItem.exchange.toUpperCase()} 当前最低起投约 ${String(activeCatalogItem.min_required_usdt)} U（${activeCatalogItem.capital_hint}），建议调高金额或切换到 SOL / DOGE 等低门槛币种。`;
    }
    if (strategyCode === "funding_arbitrage" && numericCapital < 200) {
      return "“资金费率套利”需要同时开现货和合约对冲，通常建议至少 200 U。";
    }
    if (isGridLike && perGridUsdt < minGridOrderThreshold) {
      return `按当前 ${String(gridCount)} 格分配，每格只有约 ${perGridUsdt.toFixed(1)} U，低于交易所常见最小下单额（约 10 U/格），${symbol.startsWith("BTC") ? "尤其 BTC 网格门槛更高，" : ""}建议缩减格数或改用 50U 专属方案。`;
    }
    if (numericCapital < minTotalForBtc) {
      return `${symbol} 跑多格策略建议至少 ${String(minTotalForBtc)} U，当前资金更适合先切成 SOL 定投或少格数方案。`;
    }
    return null;
  }, [activeCatalogItem, gridCount, isGridLike, minTotalForBtc, numericCapital, perGridUsdt, strategyCode, symbol]);

  const apply50UPlan = (): void => {
    setSelectionMode("manual");
    setSymbol("SOL/USDT");
    setSelectedSymbols(["SOL/USDT"]);
    setAllocatedUsdt("50");
    setTemplateId("dca_save");
    setStrategyCode("smart_dca");
    setMarketType("spot");
    setTradingMode("conservative");
    setMarginMode("isolated");
    setGridCount(5);
    setGridRangePct(8);
    setStopLossPct(5);
    setTakeProfitPct(10);
    toast({
      title: "已切换为适合 50U 的低门槛方案",
      description: "币种：SOL · 模式：现货分批定投（保守护航 · 逐仓 · 5% 自动止损）",
      variant: "success",
    });
  };

  // 计算 K 线图实时预演线（网格线、止盈价、止损价、单格预估利润、预计最大亏损）
  const previewMetrics = useMemo(() => {
    const ref = liveSpotPrice > 0 ? liveSpotPrice : 100;
    const lower = ref * (1 - gridRangePct / 100);
    const upper = ref * (1 + gridRangePct / 100);
    const stopLossPrice = ref * (1 - stopLossPct / 100);
    const takeProfitPrice = ref * (1 + takeProfitPct / 100);

    const gridLines: number[] = [];
    if (isGridLike || showExpert) {
      const steps = Math.min(12, Math.max(2, gridCount));
      for (let i = 0; i <= steps; i += 1) {
        gridLines.push(lower + ((upper - lower) * i) / steps);
      }
    } else {
      gridLines.push(lower, ref, upper);
    }

    const singleGridSpreadPct = (gridRangePct * 2) / Math.max(2, gridCount);
    const netSingleGridPct = Math.max(0.15, singleGridSpreadPct - 0.12);
    const estPerGridUsdt = (numericCapital / Math.max(1, gridCount)) * (netSingleGridPct / 100);
    const estMaxLossUsdt = numericCapital * (stopLossPct / 100);

    return {
      ref,
      lower,
      upper,
      stopLossPrice,
      takeProfitPrice,
      gridLines,
      singleGridSpreadPct,
      netSingleGridPct,
      estPerGridUsdt,
      estMaxLossUsdt,
    };
  }, [gridCount, gridRangePct, isGridLike, liveSpotPrice, numericCapital, showExpert, stopLossPct, takeProfitPct]);

  const applyNaturalLanguage = async (): Promise<void> => {
    if (nlPrompt.trim().length < 3) {
      return;
    }
    if (accessToken) {
      try {
        const res = await apiClient.nlStrategy(nlPrompt.trim());
        const suggestedCode = asStr(res.data.strategy_code ?? res.data.strategy_key);
        if (suggestedCode) {
          setStrategyCode(suggestedCode);
        }
        const suggestedMode = asStr(res.data.trading_mode);
        if (suggestedMode) {
          setTradingMode(suggestedMode as typeof tradingMode);
        }
        toast({
          title: "AI 小灵已为你填好高级参数",
          description: `匹配策略：${suggestedCode || strategyCode}`,
          variant: "success",
        });
        return;
      } catch {
        // 降级本地关键字匹配
      }
    }
    const text = nlPrompt.toLowerCase();
    if (text.includes("网格") || text.includes("grid")) {
      setStrategyCode(marketType === "spot" ? "spot_grid" : "futures_grid");
    } else if (text.includes("费率") || text.includes("套利")) {
      setStrategyCode("funding_arbitrage");
    } else if (text.includes("定投") || text.includes("dca")) {
      setStrategyCode("smart_dca");
    } else {
      setStrategyCode("trend_following");
    }
    toast({ title: "已按你的描述自动匹配参数", variant: "success" });
  };

  const handleLaunch = async (): Promise<void> => {
    const parsed = createBotSchema.safeParse({
      accountId,
      marketType,
      tradingMode,
      strategyCode,
      symbol,
      allocatedCapitalUsdt: allocatedUsdt,
      acceptRiskAck,
    });
    if (!parsed.success) {
      setFormError(parsed.error.issues[0]?.message ?? "请检查投入金额或风险确认勾选项");
      return;
    }
    setFormError(null);
    setLaunching(true);
    try {
      if (accessToken) {
        const pickedAcc = accountsList.find((a) => a.id === parsed.data.accountId);
        const isShadow = !pickedAcc || pickedAcc.env === "shadow" || parsed.data.accountId === SHADOW_ACCOUNT_ID;

        const profilesRes = await apiClient.listTradingModeProfiles();
        const matchedCredId = isShadow ? SHADOW_ACCOUNT_ID : parsed.data.accountId;

        let profileId = profilesRes.data.find((p) => p.mode === parsed.data.tradingMode)?.id;
        if (!profileId) {
          const prof = await apiClient.createTradingModeProfile({
            name: `${parsed.data.tradingMode}-profile`,
            mode: parsed.data.tradingMode,
            risk_acknowledged: parsed.data.acceptRiskAck,
          });
          profileId = prof.data.id;
        }
        const finalSymbols =
          selectionMode === "auto"
            ? (smartPreview?.selected.map((s) => s.symbol) ?? [parsed.data.symbol])
            : isMultiSymbolStrategy && selectedSymbols.length > 0
              ? selectedSymbols
              : [parsed.data.symbol];

        const rawStratParams: Record<string, unknown> = {
          ...(selectedStrategyMeta?.default_params ?? {}),
          ...paramValues,
          ...(strategyCode === "spot_grid" || strategyCode === "futures_grid"
            ? { grid_count: gridCount, grid_range_pct: gridRangePct }
            : {}),
          stop_loss_pct: stopLossPct,
          take_profit_pct: takeProfitPct,
          margin_mode: marginMode,
          post_only: postOnly,
          atr_multiplier: Number(atrMult) || 2.2,
          timeframe,
        };
        const allowedKeys = selectedStrategyMeta?.params_schema?.properties
          ? new Set(Object.keys(selectedStrategyMeta.params_schema.properties))
          : null;
        const filteredStratParams = allowedKeys
          ? {
              ...Object.fromEntries(
                Object.entries(rawStratParams).filter(([k]) => allowedKeys.has(k))
              ),
              timeframe,
            }
          : rawStratParams;

        const created = await apiClient.createBot({
          name: `${parsed.data.symbol.split("/")[0]?.split("-")[0] ?? "BOT"}-${selectedStrategy.name.split("（")[0] ?? parsed.data.strategyCode}`,
          credential_id: matchedCredId,
          profile_id: profileId,
          exchange: activeExchange,
          environment: isShadow ? "shadow" : pickedAcc.env,
          market_type: parsed.data.marketType,
          symbol: finalSymbols[0] ?? parsed.data.symbol,
          symbols_json: finalSymbols,
          universe_config_json:
            selectionMode === "auto"
              ? {
                  mode: "auto",
                  preset: universePreset,
                  max_symbols: maxSymbols,
                  rotation_interval_minutes: rotationMinutes,
                  cooldown_minutes: cooldownMinutes,
                  on_remove_action: onRemoveAction,
                  whitelist: whitelistText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean),
                  blacklist: blacklistText.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean),
                  exclude_meme: excludeMeme,
                  exclude_new_listings: excludeNew,
                }
              : { mode: "manual", symbols: finalSymbols },
          dynamic_position_config: dynamicHarvest,
          notification_mode: "smart_summary",
          strategy_code: parsed.data.strategyCode,
          strategy_params: filteredStratParams,
          allocated_equity_usdt: String(parsed.data.allocatedCapitalUsdt),
        });
        await apiClient.startBot(created.data.id);
        discardDraft();
        toast({
          title: `机器人已启动（${isShadow ? "10,000 模拟 U 影子盘" : "已关联账户"}）`,
          description: `${finalSymbols[0] ?? parsed.data.symbol} · 止损线已设为 -${String(stopLossPct)}%`,
          variant: "success",
        });
        router.push(`/bots/${created.data.id}`);
        return;
      }
      toast({
        title: "模拟演示已创建（登录后可持久化运行）",
        variant: "info",
      });
      router.push("/bots");
    } catch (err) {
      const raw = err instanceof Error ? err.message : "启动失败";
      setFormError(errMsg(err, raw));
      toast({ title: "未能创建机器人", description: errMsg(err, raw), variant: "error" });
    } finally {
      setLaunching(false);
    }
  };

  const handleLaunchAutopilot = async (): Promise<void> => {
    setFormError(null);
    setLaunching(true);
    try {
      const pickedAcc = accountsList.find((a) => a.id === accountId);
      const isShadow = !pickedAcc || pickedAcc.env === "shadow" || accountId === SHADOW_ACCOUNT_ID;
      let credId: string | undefined;
      if (!isShadow && accessToken) {
        credId = accountId;
      }
      const res = await apiClient.launchAutopilotBot({
        ...(credId ? { credential_id: credId } : {}),
        allocated_equity_usdt: allocatedUsdt || "500",
        trading_mode: tradingMode === "custom" ? "ai_managed" : tradingMode,
        market_type: marketType,
        auto_start: true,
      });
      const botObj = (res.data as { bot?: { id?: string; name?: string } }).bot;
      discardDraft();
      toast({
        title: "AI 全自动智能托管已启动",
        description: `${botObj?.name ?? "AlphaLynx Autopilot"} · AlphaLynx 智能托管与全球宏观风控已接管`,
        variant: "success",
      });
      if (botObj?.id) {
        router.push(`/bots/${botObj.id}`);
      } else {
        router.push("/bots");
      }
    } catch (err) {
      const raw = err instanceof Error ? err.message : "全自动启动失败";
      setFormError(errMsg(err, raw));
      toast({ title: "未能启动 AI 智能托管", description: errMsg(err, raw), variant: "error" });
    } finally {
      setLaunching(false);
    }
  };

  return (
    <div className="mx-auto max-w-[1440px] space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-bold tracking-tight sm:text-2xl">
            <Bot className="h-6 w-6 text-[#00E5FF]" />
            <span>3 步极速建机器人</span>
          </h1>
          <p className="text-xs text-[var(--lynx-text-muted)]">
            选账户、定金额、挑玩法，旁边 K 线图立刻画出网格与止损位置——专业参数已为你默认配到最优
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="profit"
            size="sm"
            loading={launching}
            onClick={() => {
              void handleLaunchAutopilot();
            }}
          >
            <Sparkles className="h-3.5 w-3.5" />
            一键 AI 全自动智能托管赚钱（免配置）
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={apply50UPlan}
          >
            <Sparkles className="h-3.5 w-3.5 text-[#00E5FF]" />
            一键填入 50U 小资金方案
          </Button>
        </div>
      </div>

      {/* 全自动智能托管快捷卡片：用户仅需选账户与 USDT，模型+新闻雷达全权接管 */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[#16C784]/40 bg-gradient-to-r from-[#16C784]/10 via-[#00E5FF]/10 to-transparent px-4 py-3 text-xs">
        <div className="space-y-1">
          <div className="flex items-center gap-2 font-bold text-[#16C784]">
            <span>AI 全自动智能托管模式（智能量化决策 + 全球宏观新闻风控）</span>
            <Badge variant="profit">推荐 · 免调参</Badge>
          </div>
          <p className="text-[11px] text-[var(--lynx-text-muted)]">
            只需选中下方账户（或内置模拟盘）并填入 {allocatedUsdt || "500"} USDT，系统自动选币、自动结合加密/美股动荡新闻缩放仓位并执行止损护盾。
          </p>
        </div>
        <Button
          variant="profit"
          size="sm"
          loading={launching}
          onClick={() => {
            void handleLaunchAutopilot();
          }}
        >
          立即托管 {allocatedUsdt || "500"} U
        </Button>
      </div>

      {/* 草稿防丢失恢复提示条 */}
      {pendingDraft ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[#00E5FF]/40 bg-[#00E5FF]/10 px-4 py-3 text-xs">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 shrink-0 text-[#00E5FF]" />
            <span>
              检测到上次未完成的配置（<b>{pendingDraft.symbol}</b> · {pendingDraft.allocatedUsdt} U），是否继续编辑？
            </span>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="primary" size="sm" onClick={restoreDraft}>
              恢复上次配置
            </Button>
            <Button variant="ghost" size="sm" onClick={discardDraft}>
              重新开始
            </Button>
          </div>
        </div>
      ) : null}

      {/* 主体左右双栏（移动端自动上下流式） */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* 左侧：3 个傻瓜式核心选择 */}
        <div className="space-y-5 lg:col-span-6">
          {/* 第 1 步：用哪个账户 */}
          <div className="lynx-glass space-y-3 rounded-2xl p-4 sm:p-5">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-bold">1. 用哪个账户跑？</h2>
              <Badge variant="profit">免绑 API 也能跑</Badge>
            </div>
            <div className="space-y-2">
              {accountsList.map((acc) => (
                <button
                  key={acc.id}
                  type="button"
                  onClick={() => {
                    setAccountId(acc.id);
                  }}
                  className={`flex min-h-[48px] w-full flex-col items-start rounded-xl border p-3.5 text-left transition ${
                    accountId === acc.id
                      ? "border-[#00E5FF] bg-[#00E5FF]/10"
                      : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 hover:border-[#00E5FF]/40"
                  }`}
                >
                  <div className="flex w-full items-center justify-between gap-2">
                    <span className="text-xs font-bold text-[var(--lynx-text)]">{acc.label}</span>
                    <Badge variant={acc.env === "live" ? "warning" : "cyan"}>
                      {acc.env === "shadow" ? "内置 10,000U" : acc.env.toUpperCase()}
                    </Badge>
                  </div>
                  <span className="mt-1 text-[11px] text-[var(--lynx-text-muted)]">{acc.desc}</span>
                </button>
              ))}
            </div>

            {isShadowSelected ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/40 px-3 py-2 text-xs">
                <span className="text-[var(--lynx-text-muted)]">模拟盘参考交易所行情：</span>
                <div className="flex gap-1.5">
                  {(["okx", "binance", "bybit"] as const).map((ex) => (
                    <button
                      key={ex}
                      type="button"
                      onClick={() => {
                        setShadowExchange(ex);
                      }}
                      className={`min-h-[32px] rounded-lg border px-2.5 text-[11px] font-semibold uppercase transition ${
                        shadowExchange === ex
                          ? "border-[#00E5FF] bg-[#00E5FF]/15 text-[#00E5FF]"
                          : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)]"
                      }`}
                    >
                      {ex}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
          </div>

          {/* 第 2 步：选目标交易对（智能自动选币 vs 全交易所搜索下拉 vs 期权阶梯）+ 人话金额 */}
          <div className="lynx-glass space-y-3 rounded-2xl p-4 sm:p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-bold">2. 买哪个币 · 投多少 USDT？</h2>
              <span className="text-[11px] text-[var(--lynx-text-muted)]">
                当前：{activeExchange.toUpperCase()} · {MARKET_TYPE_TABS.find((t) => t.id === marketType)?.label ?? marketType}
              </span>
            </div>

            {/* 市场类型切换（实时联动交易所清单） */}
            <div className="flex flex-wrap gap-1.5">
              {MARKET_TYPE_TABS.map((mt) => (
                <button
                  key={mt.id}
                  type="button"
                  onClick={() => {
                    handleMarketTypeSwitch(mt.id);
                  }}
                  className={`min-h-[36px] rounded-lg border px-3 text-xs font-medium transition ${
                    marketType === mt.id
                      ? "border-[#00E5FF] bg-[#00E5FF]/15 text-[#00E5FF]"
                      : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                  }`}
                >
                  {mt.label}
                </button>
              ))}
            </div>

            {isOptionsMode ? (
              <div className="space-y-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/40 p-3">
                <div className="text-xs font-semibold text-[#00E5FF]">
                  直观期权行权价阶梯（到期日 + 虚值/平值/胜率一目了然）
                </div>
                <OptionsLadderPicker
                  value={symbol}
                  defaultOptionType={strategyCode === "cash_secured_put" ? "put" : "call"}
                  onChange={(contractSym) => {
                    setSymbol(contractSym);
                  }}
                />
              </div>
            ) : (
              <div className="space-y-3">
                {/* 模式 A vs 模式 B 切换 */}
                <div className="grid grid-cols-2 gap-2 rounded-xl bg-[var(--lynx-surface)]/60 p-1 text-xs">
                  <button
                    type="button"
                    onClick={() => {
                      setSelectionMode("auto");
                    }}
                    className={`min-h-[40px] rounded-lg px-2 font-semibold transition ${
                      selectionMode === "auto"
                        ? "bg-[#00E5FF] text-[#0B0F17]"
                        : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                    }`}
                  >
                    模式 A · 交给系统自动挑 ⭐
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSelectionMode("manual");
                    }}
                    className={`min-h-[40px] rounded-lg px-2 font-semibold transition ${
                      selectionMode === "manual"
                        ? "bg-[#00E5FF] text-[#0B0F17]"
                        : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                    }`}
                  >
                    模式 B · 全交易所搜索自选
                  </button>
                </div>

                {selectionMode === "auto" ? (
                  <div className="space-y-3 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/40 p-3 text-xs">
                    <div className="grid gap-2 sm:grid-cols-2">
                      {presets.map((p) => (
                        <button
                          key={p.id}
                          type="button"
                          onClick={() => {
                            setUniversePreset(p.id);
                            setMaxSymbols(p.default_max_symbols);
                            setExcludeMeme(p.exclude_meme);
                            setExcludeNew(p.exclude_new_listings);
                          }}
                          className={`rounded-xl border p-2.5 text-left transition ${
                            universePreset === p.id
                              ? "border-[#00E5FF] bg-[#00E5FF]/10"
                              : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 hover:border-[#00E5FF]/40"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-1">
                            <span className="font-bold text-[var(--lynx-text)]">{p.name}</span>
                            <Badge variant="cyan">{p.badge}</Badge>
                          </div>
                          <p className="mt-1 text-[11px] leading-relaxed text-[var(--lynx-text-muted)]">
                            {p.desc}
                          </p>
                        </button>
                      ))}
                    </div>

                    <div className="grid gap-2 sm:grid-cols-3">
                      <label className="space-y-1">
                        <span className="text-[11px] text-[var(--lynx-text-muted)]">最多同时跑几个币</span>
                        <input
                          type="number"
                          min={1}
                          max={10}
                          value={maxSymbols}
                          onChange={(e) => {
                            setMaxSymbols(Math.max(1, Math.min(10, Number(e.target.value) || 1)));
                          }}
                          className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[var(--lynx-text)]"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-[var(--lynx-text-muted)]">换币周期（分钟）</span>
                        <input
                          type="number"
                          min={15}
                          step={15}
                          value={rotationMinutes}
                          onChange={(e) => {
                            setRotationMinutes(Math.max(15, Number(e.target.value) || 60));
                          }}
                          className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[var(--lynx-text)]"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-[var(--lynx-text-muted)]">冷却期（分钟）</span>
                        <input
                          type="number"
                          min={0}
                          step={15}
                          value={cooldownMinutes}
                          onChange={(e) => {
                            setCooldownMinutes(Math.max(0, Number(e.target.value) || 0));
                          }}
                          className="lynx-mono-num min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[var(--lynx-text)]"
                        />
                      </label>
                    </div>

                    <div className="grid gap-2 sm:grid-cols-2">
                      <select
                        value={onRemoveAction}
                        onChange={(e) => {
                          setOnRemoveAction(e.target.value as "keep_until_tp" | "smooth_rotate");
                        }}
                        className="min-h-[38px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[11px] text-[var(--lynx-text)]"
                      >
                        <option value="keep_until_tp">旧币有持仓时不强平，只停开新仓等自然止盈</option>
                        <option value="smooth_rotate">到周期按最优挂单平滑换仓</option>
                      </select>
                      <div className="flex items-center gap-3 px-1 text-[11px]">
                        <label className="flex cursor-pointer items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={excludeMeme}
                            onChange={(e) => {
                              setExcludeMeme(e.target.checked);
                            }}
                            className="accent-[#00E5FF]"
                          />
                          <span>排除 Meme</span>
                        </label>
                        <label className="flex cursor-pointer items-center gap-1.5">
                          <input
                            type="checkbox"
                            checked={excludeNew}
                            onChange={(e) => {
                              setExcludeNew(e.target.checked);
                            }}
                            className="accent-[#00E5FF]"
                          />
                          <span>排除新币</span>
                        </label>
                      </div>
                    </div>

                    <div className="grid gap-2 sm:grid-cols-2">
                      <input
                        type="text"
                        value={whitelistText}
                        onChange={(e) => {
                          setWhitelistText(e.target.value);
                        }}
                        placeholder="必选白名单（如 BTC, ETH）"
                        className="min-h-[38px] rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[11px] text-[var(--lynx-text)]"
                      />
                      <input
                        type="text"
                        value={blacklistText}
                        onChange={(e) => {
                          setBlacklistText(e.target.value);
                        }}
                        placeholder="排除黑名单（如 DOGE, PEPE）"
                        className="min-h-[38px] rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[11px] text-[var(--lynx-text)]"
                      />
                    </div>

                    {/* 实时命中预览列表 */}
                    <div className="rounded-xl border border-[#00E5FF]/25 bg-[#00E5FF]/5 p-2.5">
                      <div className="mb-1.5 flex items-center justify-between text-[11px]">
                        <span className="font-semibold text-[#00E5FF]">
                          {previewLoading ? "正在联网雷达实时筛选..." : (smartPreview?.summary_text ?? "实时命中预览")}
                        </span>
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {smartPreview?.selected.map((hit) => (
                          <div
                            key={hit.symbol}
                            className="flex items-center gap-1.5 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2 py-1 text-[11px]"
                          >
                            <span className="font-bold text-[var(--lynx-text)]">{hit.symbol}</span>
                            <Badge variant="profit">分 {hit.score}</Badge>
                            <span className="text-[10px] text-[var(--lynx-text-muted)]">{hit.reason}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                ) : (
                  <SymbolSelector
                    exchange={activeExchange}
                    marketType={marketType}
                    capitalUsdt={numericCapital}
                    multi={isMultiSymbolStrategy}
                    value={symbol}
                    values={selectedSymbols}
                    onChange={(sym, item) => {
                      setSymbol(sym);
                      if (item) setActiveCatalogItem(item);
                    }}
                    onMultiChange={(syms) => {
                      setSelectedSymbols(syms);
                      if (syms[0]) setSymbol(syms[0]);
                    }}
                    onItemResolved={(item) => {
                      setActiveCatalogItem(item);
                    }}
                  />
                )}
              </div>
            )}

            {/* 人话单位金额输入（支持 USDT / 币数量 / 可用%） */}
            <div className="space-y-2 pt-1">
              <AmountUnitInput
                label="投入金额（支持切 U / 币数量 / 可用余额比例）"
                symbol={symbol}
                price={liveSpotPrice > 0 ? liveSpotPrice : (activeCatalogItem?.price ?? 100)}
                availableUsdt={isShadowSelected ? 10000 : (fundingDiag?.active_available_usdt ?? 1000)}
                stepSize={activeCatalogItem?.step_size ?? "0.0001"}
                contractSize={activeCatalogItem?.contract_size ?? "1"}
                isPerp={marketType !== "spot"}
                usdtValue={allocatedUsdt}
                onUsdtChange={(next) => {
                  setAllocatedUsdt(next);
                }}
              />
              <div className="flex flex-wrap items-center gap-2">
                {QUICK_AMOUNTS.map((amt) => (
                  <button
                    key={amt}
                    type="button"
                    onClick={() => {
                      setAllocatedUsdt(amt);
                    }}
                    className={`min-h-[38px] rounded-xl border px-3 py-1 text-xs font-semibold ${
                      allocatedUsdt === amt
                        ? "border-[#00E5FF] bg-[#00E5FF]/15 text-[#00E5FF]"
                        : "border-[var(--lynx-glass-border)] text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]"
                    }`}
                  >
                    {amt} U
                  </button>
                ))}
              </div>
            </div>

            {/* 资金位置智能诊断（仅当实盘/测试网余额可能不足时展示） */}
            {fundingDiag && !fundingDiag.sufficient ? (
              <div className="space-y-2 rounded-xl border border-amber-500/45 bg-amber-500/10 p-3 text-xs">
                <div className="flex items-start gap-2 text-amber-500">
                  <Coins className="mt-0.5 h-4 w-4 shrink-0" />
                  <span className="leading-relaxed">{fundingDiag.human_message}</span>
                </div>
                {fundingDiag.other_sources.length > 0 ? (
                  <div className="space-y-1 pl-6 text-[11px] text-[var(--lynx-text-muted)]">
                    {fundingDiag.other_sources.map((src) => (
                      <div key={src.id}>
                        • {src.label}：可调配 <b>{src.available_usdt.toFixed(2)} U</b>（{src.hint}）
                      </div>
                    ))}
                  </div>
                ) : null}
                <div className="flex flex-wrap gap-2 pl-6">
                  {fundingDiag.suggested_max_usdt >= 20 ? (
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => {
                        setAllocatedUsdt(String(Math.floor(fundingDiag.suggested_max_usdt)));
                      }}
                    >
                      一键调整为当前可用 {Math.floor(fundingDiag.suggested_max_usdt)} U
                    </Button>
                  ) : null}
                  <Link href="/accounts">
                    <Button variant="outline" size="sm">
                      去账户资金划转 →
                    </Button>
                  </Link>
                </div>
              </div>
            ) : null}

            {minNotionalWarning ? (
              <div className="rounded-xl border border-amber-500/45 bg-amber-500/10 p-3 text-xs">
                <div className="flex items-start gap-2 text-amber-500">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span className="leading-relaxed">{minNotionalWarning}</span>
                </div>
                <div className="mt-2 pl-6">
                  <Button variant="primary" size="sm" onClick={apply50UPlan}>
                    <Sparkles className="h-3.5 w-3.5" />
                    一键切换为适合 50U 的方案
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex items-center gap-1.5 text-[11px] text-[#16C784]">
                <ShieldCheck className="h-3.5 w-3.5" />
                <span>资金门槛检查通过，可正常分批挂单并启用风控止损</span>
              </div>
            )}
          </div>

          {/* 第 3 步：选什么模式 / 模板 */}
          <div className="lynx-glass space-y-3 rounded-2xl p-4 sm:p-5">
            <h2 className="text-sm font-bold">3. 想怎么帮你自动赚钱（选一种玩法）</h2>
            <div className="grid gap-2.5 sm:grid-cols-2">
              {EXPRESS_TEMPLATES.map((tpl) => (
                <button
                  key={tpl.id}
                  type="button"
                  onClick={() => {
                    pickExpressTemplate(tpl);
                  }}
                  className={`flex min-h-[48px] flex-col justify-between rounded-xl border p-3.5 text-left transition ${
                    templateId === tpl.id
                      ? "border-[#00E5FF] bg-[#00E5FF]/10"
                      : "border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 hover:border-[#00E5FF]/40"
                  }`}
                >
                  <div className="flex w-full items-center justify-between gap-2">
                    <span className="text-xs font-bold text-[var(--lynx-text)]">{tpl.title}</span>
                    <Badge variant="cyan">{tpl.tag}</Badge>
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-[var(--lynx-text-muted)]">
                    {tpl.plainDesc}
                  </p>
                </button>
              ))}
            </div>

            {/* 全部量化策略选择（按当前市场类型自动筛选适配） */}
            <div className="space-y-2 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/45 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-semibold text-[#00E5FF]">
                  全部量化策略库（当前市场可用 {compatibleStrategies.length} / 共 {strategyCatalog.length} 种）
                </span>
                <input
                  type="text"
                  value={strategySearch}
                  onChange={(e) => {
                    setStrategySearch(e.target.value);
                  }}
                  placeholder="搜索策略名或代码（如 期权 / 费率 / 网格 / AI）..."
                  className="h-8 w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-bg)] px-2.5 text-xs text-[var(--lynx-text)] sm:w-64"
                />
              </div>
              <select
                value={strategyCode}
                onChange={(e) => {
                  setStrategyCode(e.target.value);
                }}
                className="min-h-[42px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-bg)] px-3 py-2 text-xs font-medium text-[var(--lynx-text)]"
              >
                {compatibleStrategies.map((s) => (
                  <option key={s.key} value={s.key}>
                    {s.name} ({s.key}) · 最低 {s.min_capital_usdt}U · {s.category}
                  </option>
                ))}
              </select>
              {selectedStrategyMeta ? (
                <div className="rounded-lg bg-[var(--lynx-bg)]/60 px-3 py-2 text-[11px] leading-relaxed text-[var(--lynx-text-muted)]">
                  <span className="font-semibold text-[var(--lynx-text)]">{selectedStrategyMeta.name}</span>：
                  {selectedStrategyMeta.guide_zh?.principle ?? selectedStrategy.description}
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    {selectedStrategyMeta.supported_markets.map((sm) => (
                      <span
                        key={sm}
                        className="rounded border border-[var(--lynx-glass-border)] px-1.5 py-0.5 text-[10px]"
                      >
                        {sm}
                      </span>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>

            {/* 推荐方案直观开关：智能收割与净利保护 */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#16C784]/35 bg-[#16C784]/10 p-3 text-xs">
              <div>
                <div className="font-bold text-[#16C784]">✨ 智能收割与扣费真保本守护</div>
                <div className="text-[11px] text-[var(--lynx-text-muted)]">
                  自动扣除双边手续费与滑点后计算净利，绝不「表面赚、实则倒亏」或亏损补仓
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {(
                  [
                    { k: "steady_harvest", label: "稳健落袋" },
                    { k: "pulse_adaptive", label: "脉冲自适应" },
                    { k: "trend_hold", label: "趋势拿住" },
                  ] as const
                ).map((m) => (
                  <button
                    key={m.k}
                    type="button"
                    onClick={() => {
                      setDynamicHarvest((prev) => ({ ...prev, enabled: true, harvest_mode: m.k }));
                    }}
                    className={`min-h-[34px] rounded-lg px-2.5 text-[11px] font-semibold transition ${
                      dynamicHarvest.enabled && dynamicHarvest.harvest_mode === m.k
                        ? "bg-[#16C784] text-[#0B0F17]"
                        : "border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] text-[var(--lynx-text-muted)]"
                    }`}
                  >
                    {m.label}
                  </button>
                ))}
                <button
                  type="button"
                  onClick={() => {
                    setDynamicHarvest((prev) => ({ ...prev, enabled: !prev.enabled }));
                  }}
                  className="min-h-[34px] rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-2.5 text-[11px] text-[var(--lynx-text-muted)]"
                >
                  {dynamicHarvest.enabled ? "已开启" : "已关闭"}
                </button>
              </div>
            </div>

            {/* 智能 K 线周期配置 */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/10 p-3 text-xs">
              <div>
                <div className="font-bold text-[#00E5FF]">🧠 K 线决策周期（支持智能自适应）</div>
                <div className="text-[11px] text-[var(--lynx-text-muted)]">
                  默认由引擎根据策略类型、风控档位与实时 ATR 波动率自动匹配最佳 K 线周期，避免单周期钝化或频繁磨损
                </div>
              </div>
              <select
                value={timeframe}
                onChange={(e) => {
                  setTimeframe(e.target.value);
                }}
                aria-label="K 线决策周期"
                className="min-h-[38px] rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-1.5 text-xs font-semibold text-[var(--lynx-text)]"
              >
                <option value="smart">🧠 智能自适应周期 (Smart · 推荐)</option>
                <option value="5m">5 分钟 (短线高频)</option>
                <option value="15m">15 分钟 (日内波段)</option>
                <option value="30m">30 分钟 (平滑噪音)</option>
                <option value="1h">1 小时 (趋势主线)</option>
                <option value="4h">4 小时 (中长线波段)</option>
                <option value="1d">1 天 (宏观趋势)</option>
              </select>
            </div>
          </div>

          {/* 折叠高级参数（默认系统已配好） */}
          <div className="lynx-glass rounded-2xl p-4 sm:p-5 text-xs">
            <button
              type="button"
              onClick={() => {
                setShowExpert((v) => !v);
              }}
              className="flex min-h-[44px] w-full items-center justify-between gap-2 text-left"
            >
              <div>
                <div className="font-bold text-[var(--lynx-text)]">
                  高级参数（系统已自动配好）
                </div>
                <div className="text-[11px] text-[var(--lynx-text-muted)]">
                  已预设：逐仓模式 · {gridCount} 格 · ATR {atrMult}x · 仅挂单省手续费 · 3%–5% 自动止损
                </div>
              </div>
              {showExpert ? (
                <ChevronUp className="h-4 w-4 shrink-0 text-[#00E5FF]" />
              ) : (
                <ChevronDown className="h-4 w-4 shrink-0 text-[var(--lynx-text-muted)]" />
              )}
            </button>

            {showExpert ? (
              <div className="mt-4 space-y-4 border-t border-[var(--lynx-glass-border)] pt-4">
                {/* 自然语言生成策略 */}
                <div className="space-y-1.5">
                  <label className="font-semibold text-[var(--lynx-text)]">
                    用一句话让 AI 帮你配策略（可选）
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="text"
                      value={nlPrompt}
                      onChange={(e) => {
                        setNlPrompt(e.target.value);
                      }}
                      placeholder="例如：帮我用 100U 跑个震荡网格，控制好回撤"
                      className="min-h-[44px] flex-1 rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                    />
                    <Button
                      variant="outline"
                      size="md"
                      onClick={() => {
                        void applyNaturalLanguage();
                      }}
                    >
                      <Wand2 className="h-3.5 w-3.5 text-[#00E5FF]" />
                      智能填参
                    </Button>
                  </div>
                </div>

                {/* 专业策略与风控档位 */}
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">底层策略模板（17 种）</label>
                    <select
                      value={strategyCode}
                      onChange={(e) => {
                        setStrategyCode(e.target.value);
                      }}
                      className="min-h-[44px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                    >
                      {compatibleStrategies.map((s) => (
                        <option key={s.key} value={s.key}>
                          {s.name} ({s.key})
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">风险档位</label>
                    <select
                      value={tradingMode}
                      onChange={(e) => {
                        setTradingMode(e.target.value as typeof tradingMode);
                      }}
                      className="min-h-[44px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                    >
                      {MODE_CARDS.map((m) => (
                        <option key={m.key} value={m.key}>
                          {m.label}（最大杠杆 {m.lev} · {m.note}）
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 flex items-center gap-1 text-[var(--lynx-text-muted)]">
                      <TermTooltip term="逐仓/全仓">
                        <span>保证金模式</span>
                      </TermTooltip>
                    </label>
                    <select
                      value={marginMode}
                      onChange={(e) => {
                        setMarginMode(e.target.value as "isolated" | "cross");
                      }}
                      className="min-h-[44px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                    >
                      <option value="isolated">逐仓（推荐新手，单份资金独立止损）</option>
                      <option value="cross">全仓（共享账户余额抗插针）</option>
                    </select>
                  </div>
                  <div>
                    <label className="mb-1 block text-[var(--lynx-text-muted)]">ATR 止损倍数</label>
                    <input
                      type="number"
                      inputMode="decimal"
                      step="0.1"
                      value={atrMult}
                      onChange={(e) => {
                        setAtrMult(e.target.value);
                      }}
                      className="lynx-mono-num min-h-[44px] w-full rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-[var(--lynx-text)]"
                    />
                  </div>
                </div>

                <label className="flex min-h-[44px] cursor-pointer items-center gap-2 text-[var(--lynx-text)]">
                  <input
                    type="checkbox"
                    checked={postOnly}
                    onChange={(e) => {
                      setPostOnly(e.target.checked);
                    }}
                    className="h-4 w-4 accent-[#00E5FF]"
                  />
                  <TermTooltip term="Maker/Taker">
                    <span>优先只挂单（Post-Only），尽量享受低手续费甚至手续费返佣</span>
                  </TermTooltip>
                </label>

                <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3">
                  <div className="mb-2 flex items-center justify-between text-[11px]">
                    <span className="font-semibold text-[var(--lynx-text)]">智能收割开关与风格</span>
                    <span className="text-[var(--lynx-text-muted)]">
                      {dynamicHarvest.enabled
                        ? dynamicHarvest.harvest_mode === "steady_harvest"
                          ? "稳健落袋型（先拿50%落袋）"
                          : dynamicHarvest.harvest_mode === "pulse_adaptive"
                            ? "脉冲自适应（假突破快收）"
                            : "趋势拿住（宽追踪）"
                        : "已关闭"}
                    </span>
                  </div>
                  <DynamicHarvestCard
                    value={dynamicHarvest}
                    onChange={setDynamicHarvest}
                    allocatedUsdt={Number(allocatedUsdt) || 500}
                    leverage={tradingMode === "aggressive" ? 5 : tradingMode === "balanced" ? 3 : 2}
                    entryPrice={liveSpotPrice || 0}
                    tradingMode={tradingMode}
                    compact
                  />
                </div>

                {selectedStrategy.paramSchema.slice(0, 3).map((field) => {
                  const val = paramValues[field.key] ?? String(field.defaultValue);
                  return (
                    <div key={field.key}>
                      <div className="mb-1 flex items-center justify-between text-[var(--lynx-text-muted)]">
                        <span>{field.label}</span>
                        <span>{field.tooltip}</span>
                      </div>
                      <input
                        type={field.type === "number" ? "number" : "text"}
                        value={val}
                        onChange={(e) => {
                          setParamValues((prev) => ({ ...prev, [field.key]: e.target.value }));
                        }}
                        className="lynx-mono-num min-h-[40px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-1.5 text-[var(--lynx-text)]"
                      />
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>
        </div>

        {/* 右侧：所见即所得 K 线交互预演 + 一键启动 */}
        <div className="space-y-5 lg:col-span-6">
          <div className="lynx-glass space-y-4 rounded-2xl p-4 sm:p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold">实时 K 线交互预演（所见即所得）</h2>
                <p className="text-[11px] text-[var(--lynx-text-muted)]">
                  拖动下方滑块时，图上的买卖网格线与止盈/止损线会实时跟着移动
                </p>
              </div>
              <div className="text-right">
                <div className="text-[10px] text-[var(--lynx-text-muted)]">{symbol} 当前参考价</div>
                <div className="text-sm font-bold">
                  <PriceText value={previewMetrics.ref} />
                </div>
              </div>
            </div>

            {klineLoading ? (
              <div className="flex h-[280px] items-center justify-center rounded-xl border border-[var(--lynx-glass-border)] text-xs text-[var(--lynx-text-muted)]">
                正在读取真实 K 线行情并计算区间...
              </div>
            ) : klines.length > 0 ? (
              <KlineChart
                data={klines}
                gridLines={previewMetrics.gridLines}
                stopLossPrice={previewMetrics.stopLossPrice}
                takeProfitPrice={previewMetrics.takeProfitPrice}
                height={280}
              />
            ) : (
              <div className="flex h-[280px] items-center justify-center rounded-xl border border-dashed border-[var(--lynx-glass-border)] text-xs text-[var(--lynx-text-muted)]">
                暂未获取到该交易对 K 线，切换币种或稍后可查看图表
              </div>
            )}

            {/* 预演滑块 */}
            <div className="grid gap-3 sm:grid-cols-3 text-xs">
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3">
                <div className="flex justify-between">
                  <span className="text-[var(--lynx-text-muted)]">运行区间幅度</span>
                  <span className="lynx-mono-num font-bold text-[#00E5FF]">±{gridRangePct}%</span>
                </div>
                <input
                  type="range"
                  min={2}
                  max={25}
                  step={1}
                  value={gridRangePct}
                  onChange={(e) => {
                    setGridRangePct(Number(e.target.value));
                  }}
                  className="mt-2 w-full accent-[#00E5FF]"
                />
              </div>

              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3">
                <div className="flex justify-between">
                  <span className="text-[var(--lynx-text-muted)]">网格层数</span>
                  <span className="lynx-mono-num font-bold text-[#00E5FF]">{gridCount} 格</span>
                </div>
                <input
                  type="range"
                  min={2}
                  max={24}
                  step={1}
                  value={gridCount}
                  onChange={(e) => {
                    setGridCount(Number(e.target.value));
                  }}
                  className="mt-2 w-full accent-[#00E5FF]"
                />
              </div>

              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/50 p-3">
                <div className="flex justify-between">
                  <span className="text-[var(--lynx-text-muted)]">止损底线</span>
                  <span className="lynx-mono-num font-bold text-[#EA3943]">-{stopLossPct}%</span>
                </div>
                <input
                  type="range"
                  min={1}
                  max={20}
                  step={0.5}
                  value={stopLossPct}
                  onChange={(e) => {
                    setStopLossPct(Number(e.target.value));
                  }}
                  className="mt-2 w-full accent-[#EA3943]"
                />
              </div>
            </div>

            {/* 预估收益与最大亏损直觉卡片 */}
            <div className="grid gap-3 sm:grid-cols-3 text-xs">
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-3">
                <div className="text-[10px] text-[var(--lynx-text-muted)]">预估单格毛收益（非承诺）</div>
                <div className="lynx-mono-num mt-1 text-sm font-bold text-[#16C784]">
                  +{previewMetrics.netSingleGridPct.toFixed(2)}% (约 +{previewMetrics.estPerGridUsdt.toFixed(2)} U)
                </div>
              </div>
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-3">
                <div className="text-[10px] text-[var(--lynx-text-muted)]">触发止损价</div>
                <div className="lynx-mono-num mt-1 text-sm font-bold text-[var(--lynx-text)]">
                  <PriceText value={previewMetrics.stopLossPrice} />
                </div>
              </div>
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)]/60 p-3">
                <div className="text-[10px] text-[var(--lynx-text-muted)]">预计最大亏损上限</div>
                <div className="lynx-mono-num mt-1 text-sm font-bold text-[#EA3943]">
                  约 -{previewMetrics.estMaxLossUsdt.toFixed(2)} U
                </div>
              </div>
            </div>

            {/* 启动确认卡片 */}
            <div className="space-y-3 rounded-xl border border-[#00E5FF]/30 bg-[#00E5FF]/5 p-4 text-xs">
              <div className="flex items-start gap-2 text-[var(--lynx-text)]">
                <Info className="mt-0.5 h-4 w-4 shrink-0 text-[#00E5FF]" />
                <span>
                  风控与日亏损熔断已全程自动开启；历史测算不代表未来收益，市场剧烈波动时请留意杠杆和止损线。
                </span>
              </div>

              <label className="flex min-h-[44px] cursor-pointer items-center gap-2 text-[var(--lynx-text)]">
                <input
                  type="checkbox"
                  checked={acceptRiskAck}
                  onChange={(e) => {
                    setAcceptRiskAck(e.target.checked);
                  }}
                  className="h-4 w-4 accent-[#00E5FF]"
                />
                <span>我已了解策略波动风险，同意由风控盾在触发止损线时自动保护本金。</span>
              </label>

              {formError ? <p className="text-[#EA3943]">{formError}</p> : null}

              <Button
                variant="profit"
                size="lg"
                loading={launching}
                className="w-full"
                onClick={() => {
                  void handleLaunch();
                }}
              >
                立即启动机器人（投入 {allocatedUsdt || "0"} USDT）
              </Button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function CreateBotWizardPage(): ReactElement {
  return (
    <Suspense fallback={<div className="p-6 text-xs text-[var(--lynx-text-muted)]">加载极速向导...</div>}>
      <CreateBotWizardInner />
    </Suspense>
  );
}
