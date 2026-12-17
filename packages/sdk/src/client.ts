import type {
  ApiResponse,
  AuthSessionData,
  BacktestJobDto,
  BillingSummaryDto,
  BotDto,
  ChannelSnapshotDto,
  CouncilDecisionDto,
  CredentialDto,
  HealthPayload,
  HubStrategyDto,
  RadarOpportunityDto,
  ReadinessPayload,
  RealtimeTokenDto,
  TradingModeProfileDto,
  UserProfileDto,
  XiaoLingReplyDto,
  OverviewAnalyticsDto,
} from "./types";

export class AlphaLynxSdkError extends Error {
  public readonly code: number;
  public readonly status: number;

  public constructor(message: string, code: number, status: number) {
    super(message);
    this.name = "AlphaLynxSdkError";
    this.code = code;
    this.status = status;
  }
}

export interface AlphaLynxClientOptions {
  baseUrl: string;
  timeoutMs?: number | undefined;
  fetchImpl?: typeof fetch | undefined;
  getToken?: (() => string | null) | undefined;
  onUnauthorized?: (() => Promise<string | null> | void) | undefined;
}

/**
 * AlphaLynx · 灵犀 前端 TypeScript API 客户端（覆盖认证、交易、雷达、AI 与管理接口）。
 */
export class AlphaLynxApiClient {
  private readonly baseUrl: string;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly getToken: (() => string | null) | undefined;
  private readonly onUnauthorized: (() => Promise<string | null> | void) | undefined;

  public constructor(options: AlphaLynxClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.timeoutMs = options.timeoutMs ?? 15000;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.getToken = options.getToken;
    this.onUnauthorized = options.onUnauthorized;
  }

  public async getHealth(traceId?: string): Promise<ApiResponse<HealthPayload>> {
    return this.request<HealthPayload>("/healthz", { traceId });
  }

  public async getReadiness(traceId?: string): Promise<ApiResponse<ReadinessPayload>> {
    return this.request<ReadinessPayload>("/readyz", { traceId });
  }

  public async sendEmailCode(
    email: string,
    purpose: "register" | "reset_password"
  ): Promise<ApiResponse<{ status: string }>> {
    return this.request("/api/v1/auth/email/send-code", {
      method: "POST",
      body: { email, purpose },
    });
  }

  public async register(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<Record<string, string>>> {
    return this.request("/api/v1/auth/register", { method: "POST", body: payload });
  }

  public async login(payload: Record<string, unknown>): Promise<ApiResponse<AuthSessionData>> {
    return this.request("/api/v1/auth/login", { method: "POST", body: payload });
  }

  public async getMe(): Promise<ApiResponse<UserProfileDto>> {
    return this.request("/api/v1/users/me");
  }

  public async listCredentials(): Promise<ApiResponse<CredentialDto[]>> {
    return this.request("/api/v1/credentials");
  }

  public async bindCredential(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<CredentialDto>> {
    return this.request("/api/v1/credentials", { method: "POST", body: payload });
  }

  public async deleteCredential(id: string): Promise<ApiResponse<{ deleted_id: string }>> {
    return this.request(`/api/v1/credentials/${id}`, { method: "DELETE" });
  }

  public async listTradingModeProfiles(): Promise<ApiResponse<TradingModeProfileDto[]>> {
    return this.request("/api/v1/trading-modes/profiles");
  }

  public async createTradingModeProfile(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<TradingModeProfileDto>> {
    return this.request("/api/v1/trading-modes/profiles", { method: "POST", body: payload });
  }

  public async listBots(): Promise<ApiResponse<BotDto[]>> {
    return this.request("/api/v1/bots");
  }

  public async createBot(payload: Record<string, unknown>): Promise<ApiResponse<BotDto>> {
    return this.request("/api/v1/bots", { method: "POST", body: payload });
  }

  public async previewDynamicHarvest(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/bots/harvest-preview", { method: "POST", body: payload });
  }

  public async quickShadowDemo(
    payload: {
      symbol?: string;
      strategy_code?: string;
      trading_mode?: string;
      allocated_equity_usdt?: string;
      market_type?: string;
    } = {}
  ): Promise<ApiResponse<BotDto>> {
    return this.request("/api/v1/bots/quick-shadow-demo", { method: "POST", body: payload });
  }

  public async startBot(id: string): Promise<ApiResponse<BotDto>> {
    return this.request(`/api/v1/bots/${id}/start`, { method: "POST" });
  }

  public async stopBot(id: string): Promise<ApiResponse<BotDto>> {
    return this.request(`/api/v1/bots/${id}/stop`, { method: "POST" });
  }

  public async createBacktest(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<BacktestJobDto>> {
    return this.request("/api/v1/backtests", { method: "POST", body: payload });
  }

  public async getBacktest(id: string): Promise<ApiResponse<BacktestJobDto>> {
    return this.request(`/api/v1/backtests/${id}`);
  }

  public async listRadarOpportunities(): Promise<ApiResponse<RadarOpportunityDto[]>> {
    return this.request("/api/v1/radar/opportunities");
  }

  public async runRadarScan(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<RadarOpportunityDto[]>> {
    return this.request("/api/v1/radar/scan", { method: "POST", body: payload });
  }

  public async analyzeWithCouncil(
    payload: Record<string, unknown>
  ): Promise<ApiResponse<CouncilDecisionDto>> {
    return this.request("/api/v1/ai/council/analyze", { method: "POST", body: payload, timeoutMs: 35000 });
  }

  public async chatWithXiaoLing(payload: {
    question: string;
    trading_mode?: string;
    locale?: string;
    use_cloud_llm?: boolean;
  }): Promise<ApiResponse<XiaoLingReplyDto>> {
    return this.request("/api/v1/ai/assistant/chat", { method: "POST", body: payload, timeoutMs: 35000 });
  }

  public async listHubStrategies(): Promise<ApiResponse<HubStrategyDto[]>> {
    return this.request("/api/v1/hub/strategies");
  }

  public async issueRealtimeToken(channels: string[]): Promise<ApiResponse<RealtimeTokenDto>> {
    return this.request("/api/v1/realtime/token", { method: "POST", body: { channels } });
  }

  public async getRealtimeSnapshot<T = Record<string, unknown>>(
    channel: string
  ): Promise<ApiResponse<ChannelSnapshotDto<T>>> {
    const query = new URLSearchParams({ channel }).toString();
    return this.request(`/api/v1/realtime/snapshot?${query}`);
  }

  public async adminListUsers(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/users");
  }

  public async adminListAuditLogs(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/audit-logs");
  }

  public async adminListLoginLogs(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/login-logs");
  }

  // --- 完整 OpenAPI 契约覆盖方法 (Auth / Users / Accounts / Market / Bots / Radar / AI / Billing / V2 / Admin) ---

  public async getPlatformMeta(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/meta");
  }

  public async resetPassword(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/auth/password/reset", { method: "POST", body: payload });
  }

  public async refreshTokens(refreshToken: string): Promise<ApiResponse<AuthSessionData>> {
    return this.request("/api/v1/auth/refresh", { method: "POST", body: { refresh_token: refreshToken } });
  }

  public async logout(refreshToken?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/auth/logout", { method: "POST", body: { refresh_token: refreshToken ?? null } });
  }

  public async setup2fa(): Promise<ApiResponse<{ secret: string; otpauth_uri: string }>> {
    return this.request("/api/v1/auth/2fa/setup", { method: "POST" });
  }

  public async enable2fa(secret: string, totpCode: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/auth/2fa/enable", { method: "POST", body: { secret, totp_code: totpCode } });
  }

  public async disable2fa(password: string, totpCode?: string): Promise<ApiResponse<Record<string, boolean>>> {
    return this.request("/api/v1/auth/2fa/disable", { method: "POST", body: { password, totp_code: totpCode } });
  }

  public async listDevices(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/auth/devices");
  }

  public async revokeDevice(deviceId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/auth/devices/${deviceId}`, { method: "DELETE" });
  }

  public async getGoogleOAuthUrl(): Promise<ApiResponse<{ authorize_url: string; state: string }>> {
    return this.request("/api/v1/auth/oauth/google/url");
  }

  public async googleOAuthCallback(payload: Record<string, unknown>): Promise<ApiResponse<AuthSessionData>> {
    return this.request("/api/v1/auth/oauth/google/callback", { method: "POST", body: payload });
  }

  public async getMyLoginLogs(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/users/me/login-logs");
  }

  public async getMyInvitation(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/invitations/me");
  }

  public async listExchangeAccounts(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/exchange-accounts");
  }

  public async createExchangeAccount(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/exchange-accounts", { method: "POST", body: payload });
  }

  public async deleteExchangeAccount(accountId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/exchange-accounts/${accountId}`, { method: "DELETE" });
  }

  public async syncExchangeAccount(accountId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/exchange-accounts/${accountId}/sync`, { method: "POST" });
  }

  public async getMarketAssets(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/market-data/assets");
  }

  public async getMarketMarkets(exchange?: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    const qs = exchange ? `?exchange=${encodeURIComponent(exchange)}` : "";
    return this.request(`/api/v1/market-data/markets${qs}`);
  }

  public async getMarketTicker(exchange: string, symbol: string): Promise<ApiResponse<Record<string, unknown>>> {
    const q = new URLSearchParams({ exchange, symbol }).toString();
    return this.request(`/api/v1/market-data/ticker?${q}`);
  }

  public async getMarketQuotes(): Promise<
    ApiResponse<{
      updated_at_ms: number;
      updated_at: string;
      quotes: Array<{
        symbol: string;
        base: string;
        sector: string;
        exchange: string;
        price: number;
        bid: number;
        ask: number;
        high24h: number;
        low24h: number;
        change24h: number;
        volumeUsdt: number;
        fundingPct: number;
        markPrice: number;
        indexPrice: number;
        openInterestUsdt: number;
        score: number;
        okxPrice: number;
        binancePrice: number;
        bybitPrice: number;
        timestamp_ms: number;
      }>;
      fear_greed?: { value: number; classification: string; timestamp: string } | null;
    }>
  > {
    return this.request("/api/v1/market-data/quotes");
  }

  public async getMarketOrderbook(
    exchange: string,
    symbol: string,
    limit = 12
  ): Promise<
    ApiResponse<{
      exchange: string;
      symbol: string;
      bids: Array<{ price: number; size: number }>;
      asks: Array<{ price: number; size: number }>;
      timestamp_ms: number;
    }>
  > {
    const q = new URLSearchParams({ exchange, symbol, limit: String(limit) }).toString();
    return this.request(`/api/v1/market-data/orderbook?${q}`);
  }

  public async getMarketTrades(
    exchange: string,
    symbol: string,
    limit = 20
  ): Promise<
    ApiResponse<
      Array<{
        id: string;
        price: number;
        size: number;
        side: "buy" | "sell";
        timestamp_ms: number;
        timeLabel: string;
      }>
    >
  > {
    const q = new URLSearchParams({ exchange, symbol, limit: String(limit) }).toString();
    return this.request(`/api/v1/market-data/trades?${q}`);
  }

  public async getMarketOiLongShort(
    symbol: string,
    period = "1h",
    limit = 8
  ): Promise<
    ApiResponse<{
      labels: string[];
      oi_millions: number[];
      long_short_ratios: number[];
    }>
  > {
    const q = new URLSearchParams({ symbol, period, limit: String(limit) }).toString();
    return this.request(`/api/v1/market-data/oi-long-short?${q}`);
  }

  public async getMarketKlines(exchange: string, symbol: string, timeframe = "1h", limit = 120): Promise<ApiResponse<Record<string, unknown>[]>> {
    const q = new URLSearchParams({ exchange, symbol, timeframe, limit: String(limit) }).toString();
    return this.request(`/api/v1/market-data/klines?${q}`);
  }

  public async getMarketIndicators(exchange: string, symbol: string, timeframe = "1h"): Promise<ApiResponse<Record<string, unknown>>> {
    const q = new URLSearchParams({ exchange, symbol, timeframe }).toString();
    return this.request(`/api/v1/market-data/indicators?${q}`);
  }

  public async getMarketFundingRate(exchange: string, symbol: string): Promise<ApiResponse<Record<string, unknown>>> {
    const q = new URLSearchParams({ exchange, symbol }).toString();
    return this.request(`/api/v1/market-data/funding-rate?${q}`);
  }

  public async searchExchangeMarkets(params: {
    exchange: string;
    market_type: string;
    q?: string;
    category?: string;
    capital_usdt?: number;
    limit?: number;
  }): Promise<
    ApiResponse<{
      exchange: string;
      market_type: string;
      total: number;
      items: Array<{
        exchange: string;
        market_type: string;
        symbol: string;
        exchange_symbol: string;
        base: string;
        quote: string;
        name: string;
        sectors: string[];
        aliases: string[];
        is_new: boolean;
        price: number;
        change24h_pct: number;
        volume_24h_usdt: number;
        funding_pct: number;
        radar_score: number;
        step_size: string;
        tick_size: string;
        min_amount: string;
        contract_size: string;
        max_leverage: string;
        min_required_usdt: number;
        is_capital_compatible: boolean;
        capital_hint: string;
      }>;
    }>
  > {
    const sp = new URLSearchParams({
      exchange: params.exchange,
      market_type: params.market_type,
      limit: String(params.limit ?? 150),
    });
    if (params.q) sp.set("q", params.q);
    if (params.category) sp.set("category", params.category);
    if (params.capital_usdt !== undefined) sp.set("capital_usdt", String(params.capital_usdt));
    return this.request(`/api/v1/market-data/markets/searchable?${sp.toString()}`);
  }

  public async getOptionsChain(params: {
    underlying?: string;
    expiry_bucket?: string;
    option_type?: "call" | "put";
  }): Promise<
    ApiResponse<{
      underlying: string;
      spot_price: number;
      expiry_bucket: string;
      expiry_label: string;
      contracts: Array<{
        symbol: string;
        strike: number;
        option_type: "call" | "put";
        moneyness: string;
        est_delta: number;
        implied_win_prob_pct: number;
        premium_usdt: number;
        breakeven_price: number;
        expiry_label: string;
      }>;
    }>
  > {
    const sp = new URLSearchParams({
      underlying: params.underlying ?? "BTC",
      expiry_bucket: params.expiry_bucket ?? "this_week",
      option_type: params.option_type ?? "call",
    });
    return this.request(`/api/v1/market-data/options/chain?${sp.toString()}`);
  }

  public async diagnoseFunding(params: {
    required_usdt: number;
    account_id?: string;
    environment?: string;
  }): Promise<
    ApiResponse<{
      sufficient: boolean;
      required_usdt: number;
      active_available_usdt: number;
      locked_orders_usdt: number;
      suggested_max_usdt: number;
      other_sources: Array<{
        type: string;
        id: string;
        label: string;
        available_usdt: number;
        hint: string;
      }>;
      human_message: string;
    }>
  > {
    const sp = new URLSearchParams({
      required_usdt: String(params.required_usdt),
      environment: params.environment ?? "demo",
    });
    if (params.account_id) sp.set("account_id", params.account_id);
    return this.request(`/api/v1/exchange-accounts/funding-diagnosis?${sp.toString()}`);
  }

  public async getAccountEquityCurve(range = "7d", environment?: string): Promise<
    ApiResponse<{
      range: string;
      points: Array<{
        time: number;
        value: number;
        unrealized_pnl_usdt: number;
        daily_pnl_usdt: number;
      }>;
    }>
  > {
    const envParam = environment ? `&environment=${encodeURIComponent(environment)}` : "";
    return this.request(`/api/v1/exchange-accounts/equity-curve?range=${encodeURIComponent(range)}${envParam}`);
  }

  public async getOverviewAnalytics(params: {
    preset?: "today" | "yesterday" | "7d" | "30d" | "all" | "custom";
    start_date?: string;
    end_date?: string;
    environment?: string;
    market_type?: "all" | "spot" | "perp" | "options";
    bot_id?: string;
    tz_offset_minutes?: number;
  } = {}): Promise<ApiResponse<OverviewAnalyticsDto>> {
    const sp = new URLSearchParams();
    if (params.preset) sp.set("preset", params.preset);
    if (params.start_date) sp.set("start_date", params.start_date);
    if (params.end_date) sp.set("end_date", params.end_date);
    if (params.environment) sp.set("environment", params.environment);
    if (params.market_type) sp.set("market_type", params.market_type);
    if (params.bot_id) sp.set("bot_id", params.bot_id);
    if (params.tz_offset_minutes !== undefined) {
      sp.set("tz_offset_minutes", String(params.tz_offset_minutes));
    }
    return this.request(`/api/v1/bots/overview-analytics?${sp.toString()}`);
  }

  public async getPublicRadarPreview(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/realtime/public-radar-preview");
  }

  public async getTradingModesCatalog(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/trading-modes/catalog");
  }

  public async listRiskEvents(limit = 50): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/risk/events?limit=${String(limit)}`);
  }

  public async listStrategies(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/strategies");
  }

  public async getStrategySchema(strategyKey: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/strategies/${strategyKey}/schema`);
  }

  public async getBotOrders(botId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/bots/${botId}/orders`);
  }

  public async getBotFills(botId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/bots/${botId}/fills`);
  }

  public async getBotEvents(botId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/bots/${botId}/events`);
  }

  public async getBotLogs(botId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/bots/${botId}/logs`);
  }

  public async getBotCurve(botId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/bots/${botId}/curve`);
  }

  public async sendBotCommand(botId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/commands`, { method: "POST", body: payload });
  }

  public async promoteBot(botId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/promote`, { method: "POST", body: payload });
  }

  public async updateBot(botId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}`, { method: "PATCH", body: payload });
  }

  public async cloneBot(botId: string, payload: Record<string, unknown> = {}): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/clone`, { method: "POST", body: payload });
  }

  public async batchManageBots(payload: {
    bot_ids: string[];
    action: "start" | "pause" | "stop" | "emergency_close" | "set_mode" | "set_tags" | "set_pin";
    trading_mode?: string;
    tags?: string[];
    is_pinned?: boolean;
    confirmed?: boolean;
  }): Promise<ApiResponse<{ action: string; updated_count: number; bots: Record<string, unknown>[] }>> {
    return this.request("/api/v1/bots/batch-action", { method: "POST", body: payload });
  }

  public async graduateBotToLive(
    botId: string,
    payload: {
      credential_id: string;
      allocated_equity_usdt: string;
      trading_mode?: string;
      risk_acknowledged: boolean;
      start_immediately?: boolean;
    }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/graduate-live`, { method: "POST", body: payload });
  }

  public async autoHealBot(botId: string, issueCode = "min_notional"): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/auto-heal`, { method: "POST", body: { issue_code: issueCode } });
  }

  public async getBotDraft(draftKey = "create_wizard"): Promise<ApiResponse<{ id: string; draft_key: string; payload_json: Record<string, unknown>; updated_at?: string | null } | null>> {
    return this.request(`/api/v1/bots/drafts?draft_key=${encodeURIComponent(draftKey)}`);
  }

  public async upsertBotDraft(payloadJson: Record<string, unknown>, draftKey = "create_wizard"): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/bots/drafts", {
      method: "PUT",
      body: { draft_key: draftKey, payload_json: payloadJson },
    });
  }

  public async deleteBotDraft(draftKey = "create_wizard"): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/drafts?draft_key=${encodeURIComponent(draftKey)}`, { method: "DELETE" });
  }

  public async listUniversePresets(): Promise<
    ApiResponse<
      Array<{
        id: "best_range_grid" | "high_funding_arb" | "momentum_breakout" | "low_vol_mainstream";
        name: string;
        badge: string;
        desc: string;
        default_max_symbols: number;
        min_score: number;
        exclude_meme: boolean;
        exclude_new_listings: boolean;
      }>
    >
  > {
    return this.request("/api/v1/radar/universe/presets");
  }

  public async previewSmartUniverse(payload: {
    preset: "best_range_grid" | "high_funding_arb" | "momentum_breakout" | "low_vol_mainstream";
    exchange: string;
    market_type: string;
    max_symbols: number;
    rotation_interval_minutes?: number;
    cooldown_minutes?: number;
    on_remove_action?: "keep_until_tp" | "smooth_rotate";
    whitelist?: string[];
    blacklist?: string[];
    exclude_meme?: boolean;
    exclude_new_listings?: boolean;
    min_score?: number;
    capital_usdt?: number;
  }): Promise<
    ApiResponse<{
      preset: string;
      matched_count: number;
      selected: Array<{
        symbol: string;
        base: string;
        exchange: string;
        market_type: string;
        score: number;
        price: number;
        change24h_pct: number;
        funding_pct: number;
        volume_24h_usdt: number;
        reason: string;
        locked_whitelist: boolean;
      }>;
      summary_text: string;
    }>
  > {
    return this.request("/api/v1/radar/universe/preview", { method: "POST", body: payload });
  }

  public async createBotWebhookCredentials(botId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/webhook-credentials`, { method: "POST" });
  }

  public async receiveTvWebhook(botId: string, webhookId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/webhooks/tv/${botId}/${webhookId}`, { method: "POST", body: payload });
  }

  public async listBacktests(): Promise<ApiResponse<BacktestJobDto[]>> {
    return this.request("/api/v1/backtests");
  }

  public async listRadarEvents(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/radar/events");
  }

  public async getRadarSnapshotsPerformance(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/radar/snapshots/performance");
  }

  public async listRadarFilters(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/radar/filters");
  }

  public async createRadarFilter(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/radar/filters", { method: "POST", body: payload });
  }

  public async backtestRadarOpportunity(opportunityId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/radar/opportunities/${opportunityId}/backtest`, { method: "POST" });
  }

  public async createBotFromRadarOpportunity(opportunityId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/radar/opportunities/${opportunityId}/create-bot`, { method: "POST", body: payload });
  }

  public async setBotRadarUniverse(botId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/radar/bots/${botId}/universe`, { method: "PUT", body: payload });
  }

  public async decideWithCouncil(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/council/decide", { method: "POST", body: payload, timeoutMs: 35000 });
  }

  public async listAiDecisions(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/ai/decisions");
  }

  public async nlStrategy(instruction: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/nl-strategy", { method: "POST", body: { instruction }, timeoutMs: 35000 });
  }

  public async tuneBotParams(botId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/ai/bots/${botId}/tune-params`, { method: "POST" });
  }

  public async generateBotReview(botId: string, period: "daily" | "weekly" = "daily"): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/ai/bots/${botId}/review`, { method: "POST", body: { period } });
  }

  public async cloneHubStrategy(strategyCode: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/hub/strategies/${strategyCode}/clone`, { method: "POST", body: payload });
  }

  public async listPlans(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/plans");
  }

  public async getSubscription(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/billing/subscription");
  }

  public async getBillingSummary(): Promise<ApiResponse<BillingSummaryDto>> {
    return this.request("/api/v1/billing/summary");
  }

  public async createPaymentOrder(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/billing/orders", { method: "POST", body: payload });
  }

  public async listPaymentOrders(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/billing/orders");
  }

  public async getProfitShare(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/billing/profit-share");
  }

  public async settleProfitShare(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/billing/profit-share/settle", { method: "POST", body: payload });
  }

  public async handlePaymentWebhook(providerName: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/webhooks/payments/${providerName}`, { method: "POST", body: payload });
  }

  public async getReferralSummary(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/referrals/summary");
  }

  public async listWithdrawals(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/referrals/withdrawals");
  }

  public async requestWithdrawal(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/referrals/withdrawals", { method: "POST", body: payload });
  }

  public async listNotifications(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/notifications");
  }

  public async markAllNotificationsRead(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/notifications/read-all", { method: "POST" });
  }

  public async getNotificationPreferences(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/notifications/preferences");
  }

  public async upsertNotificationPreferences(items: Record<string, unknown>[]): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/notifications/preferences", { method: "PUT", body: items });
  }

  public async bindTelegram(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/notifications/telegram/bind", { method: "POST" });
  }

  public async receiveTelegramWebhook(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/webhooks/telegram", { method: "POST", body: payload });
  }

  public async getQuietHours(): Promise<
    ApiResponse<{
      quiet_hours_enabled: boolean;
      quiet_hours_start: string;
      quiet_hours_end: string;
      quiet_hours_tz: string;
    }>
  > {
    return this.request("/api/v1/notifications/quiet-hours");
  }

  public async updateQuietHours(payload: {
    quiet_hours_enabled: boolean;
    quiet_hours_start: string;
    quiet_hours_end: string;
    quiet_hours_tz: string;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/notifications/quiet-hours", { method: "PUT", body: payload });
  }

  public async getTerminalWorkspace(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/terminal/workspace");
  }

  public async previewTerminalOrder(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/terminal/preview", { method: "POST", body: payload });
  }

  public async listTerminalOrders(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/terminal/orders");
  }

  public async placeTerminalOrders(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/terminal/orders", { method: "POST", body: payload });
  }

  public async dragAmendOrderTpSl(orderId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/terminal/orders/${orderId}/tpsl`, { method: "PATCH", body: payload });
  }

  public async cancelAllTerminalOrders(confirmed: boolean): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/terminal/orders/cancel-all", { method: "POST", body: { confirmed } });
  }

  public async listGuardRules(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/guard/rules");
  }

  public async upsertGuardRule(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/guard/rules", { method: "POST", body: payload });
  }

  public async evaluateGuardPosition(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/guard/evaluate", { method: "POST", body: payload });
  }

  public async listGuardEvents(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/guard/events");
  }

  public async listAutomationTemplates(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/automation/templates");
  }

  public async listAutomationRules(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/automation/rules");
  }

  public async createAutomationRule(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/automation/rules", { method: "POST", body: payload });
  }

  public async evaluateAutomationRules(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/automation/evaluate", { method: "POST", body: payload });
  }

  public async listAutomationLogs(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/automation/logs");
  }

  public async listMacroEvents(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/automation/macro-events");
  }

  public async listHubListings(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/hub/v2/listings");
  }

  public async createHubListing(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/hub/v2/listings", { method: "POST", body: payload });
  }

  public async subscribeHubListing(listingId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/hub/v2/listings/${listingId}/subscribe`, { method: "POST" });
  }

  public async followLeader(listingId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/hub/v2/listings/${listingId}/follow`, { method: "POST", body: payload });
  }

  public async fanoutFollowPreview(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/hub/v2/follow/fanout-preview", { method: "POST", body: payload });
  }

  public async postHubReview(listingId: string, payload: { rating: number; comment: string }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/hub/v2/listings/${listingId}/reviews`, { method: "POST", body: payload });
  }

  public async getHubLeaderboard(env: "live" | "demo" = "live"): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/hub/v2/leaderboard?env=${env}`);
  }

  public async listCompetitions(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/hub/v2/competitions");
  }

  public async joinCompetition(compId: string, payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/hub/v2/competitions/${compId}/join`, { method: "POST", body: payload });
  }

  public async getCompetitionLeaderboard(compId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/hub/v2/competitions/${compId}/leaderboard`);
  }

  public async getTenantTheme(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/tenant/theme");
  }

  public async getTenantAdminOverview(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/tenant-admin/v1/overview");
  }

  public async getPwaVapidPublicKey(): Promise<ApiResponse<{ vapid_public_key: string }>> {
    return this.request("/api/v1/pwa/vapid-public-key");
  }

  public async subscribeWebPush(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, string>>> {
    return this.request("/api/v1/pwa/subscribe", { method: "POST", body: payload });
  }

  public async tmaAuth(initData: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/tma/auth", { method: "POST", body: { init_data: initData } });
  }

  public async generateBriefing(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/suite/briefings/generate", { method: "POST", body: payload });
  }

  public async listBriefings(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/ai/suite/briefings");
  }

  public async analyzeTradingCoach(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/suite/coach/analyze", { method: "POST", body: payload });
  }

  public async runAccountRiskCheckup(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/suite/risk-checkup", { method: "POST", body: payload });
  }

  public async blocksFromNaturalLanguage(prompt: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/suite/blocks/from-nl", { method: "POST", body: { prompt } });
  }

  public async compileVisualBlocks(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai/suite/blocks/compile", { method: "POST", body: payload });
  }

  public async listDeveloperKeys(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/developer/keys");
  }

  public async createDeveloperKey(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/developer/keys", { method: "POST", body: payload });
  }

  public async openApiAccountSummary(headers: Record<string, string>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/open/v1/account/summary", { extraHeaders: headers });
  }

  public async openApiRadarOpportunities(headers: Record<string, string>): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/open/v1/radar/opportunities", { extraHeaders: headers });
  }

  public async openApiControlBot(botId: string, action: "pause" | "stop", headers: Record<string, string>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/open/v1/bots/${botId}/control?action=${action}`, { method: "POST", extraHeaders: headers });
  }

  public async listJournalEntries(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/journal/entries");
  }

  public async createJournalEntry(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/journal/entries", { method: "POST", body: payload });
  }

  public getReportsExportUrl(format: "csv" | "xlsx" = "csv"): string {
    return `${this.baseUrl}/api/v1/reports/export?format=${format}`;
  }

  // --- Admin (/api/admin/v1/*) ---

  public async adminAssignUserRole(targetUserId: string, roleCode: string, totpCode?: string): Promise<ApiResponse<Record<string, string>>> {
    return this.request(`/api/admin/v1/users/${targetUserId}/roles`, { method: "POST", body: { role_code: roleCode }, totpCode });
  }

  public async adminListTradingModes(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/trading-modes");
  }

  public async adminUpdateTradingMode(mode: string, payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/trading-modes/${mode}`, { method: "PATCH", body: payload, totpCode });
  }

  public async adminGetPlatformRiskStatus(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/risk/platform-status");
  }

  public async adminToggleEmergencyStop(enabled: boolean, reason: string, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/risk/emergency-stop", { method: "POST", body: { enabled, reason }, totpCode });
  }

  public async adminPauseExchange(exchange: string, paused: boolean, reason: string, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/risk/exchanges/${exchange}/pause`, { method: "POST", body: { paused, reason }, totpCode });
  }

  public async adminUpdateExtremeMarket(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/risk/extreme-market", { method: "POST", body: payload, totpCode });
  }

  public async adminListRiskEvents(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/risk/events");
  }

  public async adminUpdateRadarQualityFilter(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/radar/quality-filter", { method: "PUT", body: payload, totpCode });
  }

  public async adminUpdateRadarScoringWeights(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/radar/scoring-weights", { method: "PUT", body: payload, totpCode });
  }

  public async adminSwitchAiProvider(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ai/provider", { method: "PUT", body: payload, totpCode });
  }

  public async adminListAiPrompts(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ai/prompts");
  }

  public async adminUpsertAiPrompt(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ai/prompts", { method: "POST", body: payload, totpCode });
  }

  public async adminGetAiUsage(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ai/usage");
  }

  public async adminUpdatePlan(planCode: string, payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/plans/${planCode}`, { method: "PUT", body: payload, totpCode });
  }

  public async adminUpdateReferralRules(rules: Record<string, unknown>[], totpCode?: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/referrals/rules", { method: "PUT", body: rules, totpCode });
  }

  public async adminReviewWithdrawal(withdrawalId: string, payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/referrals/withdrawals/${withdrawalId}/review`, { method: "POST", body: payload, totpCode });
  }

  public async adminGetBrokerRebates(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/broker-rebates");
  }

  public async adminRunBillingLifecycle(totpCode?: string): Promise<ApiResponse<Record<string, number>>> {
    return this.request("/api/admin/v1/billing/lifecycle/run", { method: "POST", totpCode });
  }

  public async adminListAntiCheatFlags(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/hub/anti-cheat/flags");
  }

  public async adminCreateCompetition(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/hub/competitions", { method: "POST", body: payload, totpCode });
  }

  public async adminCreateMacroEvent(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/macro-events", { method: "POST", body: payload, totpCode });
  }

  public async adminCreateTenant(payload: Record<string, unknown>, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/tenants", { method: "POST", body: payload, totpCode });
  }

  public async adminGetTenantSettlement(tenantId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/tenants/${tenantId}/settlement`);
  }

  public async changePassword(payload: {
    current_password: string;
    new_password: string;
  }): Promise<ApiResponse<Record<string, string>>> {
    return this.request("/api/v1/auth/password/change", { method: "POST", body: payload });
  }

  public async updatePreferences(payload: {
    display_name?: string;
    timezone?: string;
    locale?: "zh-CN" | "en" | "zh-TW";
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/users/me/preferences", { method: "PATCH", body: payload });
  }

  public async deactivateAccount(payload: {
    password: string;
    confirm_text: string;
  }): Promise<ApiResponse<Record<string, string>>> {
    return this.request("/api/v1/users/me", { method: "DELETE", body: payload });
  }

  public async getBot(botId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}`);
  }

  public async pauseBot(botId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/bots/${botId}/pause`, { method: "POST" });
  }

  public async adminGetDashboard(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/dashboard");
  }

  public async adminGetUserDetail(userId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/users/${userId}`);
  }

  public async adminBanUser(
    userId: string,
    payload: { is_active: boolean; reason?: string },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/users/${userId}/ban`, { method: "POST", body: payload, totpCode });
  }

  public async adminAdjustUserPlan(
    userId: string,
    payload: { plan_code: string; billing_cycle?: "monthly" | "annual" },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/users/${userId}/plan`, { method: "POST", body: payload, totpCode });
  }

  public async adminResetUser2fa(
    userId: string,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/users/${userId}/reset-2fa`, { method: "POST", totpCode });
  }

  public async adminListBots(query?: {
    status?: string;
    exchange?: string;
    strategy_code?: string;
  }): Promise<ApiResponse<Record<string, unknown>[]>> {
    const qs = new URLSearchParams();
    if (query?.status) qs.set("status", query.status);
    if (query?.exchange) qs.set("exchange", query.exchange);
    if (query?.strategy_code) qs.set("strategy_code", query.strategy_code);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.request(`/api/admin/v1/bots${suffix}`);
  }

  public async adminForceControlBot(
    botId: string,
    payload: { action: "pause" | "stop"; reason?: string },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/bots/${botId}/force-control`, {
      method: "POST",
      body: payload,
      totpCode,
    });
  }

  public async adminListStrategies(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/strategies");
  }

  public async adminPatchStrategy(
    strategyCode: string,
    payload: {
      name?: string;
      description?: string;
      default_params?: Record<string, unknown>;
      enabled?: boolean;
      allowed_plans?: string[];
      allowed_modes?: string[];
      sort_order?: number;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/strategies/${strategyCode}`, {
      method: "PATCH",
      body: payload,
      totpCode,
    });
  }

  public async adminGetRadarConfig(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/radar/config");
  }

  public async adminGetAiConfig(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ai/config");
  }

  public async adminGetFinanceOverview(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/finance/overview");
  }

  public async adminUpsertPromo(
    payload: { code: string; discount_pct: number; max_uses?: number; is_active?: boolean },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/finance/promos", { method: "POST", body: payload, totpCode });
  }

  public async adminGetContent(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/content");
  }

  public async adminUpdateContent(
    payload: Record<string, unknown>,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/content", { method: "PUT", body: payload, totpCode });
  }

  public async adminGetSystemOverview(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/system/overview");
  }

  public async adminGetSystemIntegrations(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/system/integrations");
  }

  public async adminUpdateSystemParams(
    payload: {
      max_orders_per_minute: number;
      reconcile_interval_seconds: number;
      centrifugo_batch_ms: number;
      maintenance_mode: boolean;
      egress_ips?: string[];
      admin_require_2fa?: boolean;
      admin_ip_allowlist?: string[];
      allow_public_registration?: boolean;
      require_invite_code?: boolean;
      login_max_failed_attempts?: number;
      login_lockout_minutes?: number;
      jwt_access_token_expire_minutes?: number;
      exchange_http_timeout_seconds?: number;
      exchange_max_retries?: number;
      circuit_breaker_failure_threshold?: number;
      circuit_breaker_recovery_seconds?: number;
      default_locale?: string;
      brand_name?: string;
      brand_slogan?: string;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/system/params", { method: "PUT", body: payload, totpCode });
  }

  public async adminUpdateSystemIntegrations(
    payload: Record<string, unknown>,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/system/integrations", { method: "PUT", body: payload, totpCode });
  }

  public async adminCreateStrategy(
    payload: {
      strategy_key: string;
      name: string;
      description?: string;
      category?: string;
      default_params?: Record<string, unknown>;
      allowed_plans?: string[];
      allowed_modes?: string[];
      sort_order?: number;
      enabled?: boolean;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/strategies", { method: "POST", body: payload, totpCode });
  }

  public async adminDeleteStrategy(
    strategyCode: string,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/strategies/${encodeURIComponent(strategyCode)}`, {
      method: "DELETE",
      totpCode,
    });
  }

  public async adminCreatePlan(
    payload: Record<string, unknown>,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/plans", { method: "POST", body: payload, totpCode });
  }

  public async adminListAiProviders(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/ai/providers");
  }

  public async adminListTenants(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/tenants");
  }

  public async adminUpdateTenant(
    tenantId: string,
    payload: {
      brand_name?: string;
      custom_domain?: string;
      plan_tier?: string;
      revenue_share_pct?: string;
      is_active?: boolean;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/tenants/${encodeURIComponent(tenantId)}`, {
      method: "PATCH",
      body: payload,
      totpCode,
    });
  }

  public async adminListMacroEvents(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/macro-events");
  }

  public async adminDeleteMacroEvent(
    eventId: string,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/macro-events/${encodeURIComponent(eventId)}`, {
      method: "DELETE",
      totpCode,
    });
  }

  public async adminUnlock2fa(totpCode: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/2fa/unlock", { method: "POST", body: { totp_code: totpCode } });
  }

  public async adminCreateUser(
    payload: {
      email: string;
      password: string;
      display_name?: string;
      role_code?: string;
      plan_code?: string;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/users", { method: "POST", body: payload, totpCode });
  }

  public async adminUpdateUser(
    userId: string,
    payload: {
      display_name?: string;
      is_active?: boolean;
      notes?: string;
      role_code?: string;
      plan_code?: string;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/users/${userId}`, { method: "PATCH", body: payload, totpCode });
  }

  public async adminDeleteAiPrompt(promptId: string, totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/ai/prompts/${promptId}`, { method: "DELETE", totpCode });
  }

  public async adminGetAiQuotas(): Promise<ApiResponse<Record<string, number>>> {
    return this.request("/api/admin/v1/ai/quotas");
  }

  public async adminUpdateAiQuotas(
    payload: { free: number; pro: number; elite: number; team: number },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, number>>> {
    return this.request("/api/admin/v1/ai/quotas", { method: "PUT", body: payload, totpCode });
  }

  public async adminUpdateRadarTierVisibility(
    payload: {
      free_delay_min: number;
      free_top_n: number;
      pro_realtime: boolean;
      elite_custom_filters: boolean;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/radar/tier-visibility", { method: "PUT", body: payload, totpCode });
  }

  public async adminDeletePromo(promoCode: string, totpCode?: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/admin/v1/finance/promos/${encodeURIComponent(promoCode)}`, { method: "DELETE", totpCode });
  }

  public async listEarnSchemes(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/vaults/schemes");
  }

  public async checkCapitalSize(payload: {
    available_capital_usdt: string;
    scheme_code: string;
    min_notional_usdt?: string;
    requested_grid_count?: number;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/vaults/size-check", { method: "POST", body: payload });
  }

  public async listVaults(): Promise<ApiResponse<{ items: Record<string, unknown>[]; summary: Record<string, unknown> }>> {
    return this.request("/api/v1/vaults");
  }

  public async createVault(payload: Record<string, unknown>): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/vaults", { method: "POST", body: payload });
  }

  public async getVault(vaultId: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/vaults/${vaultId}`);
  }

  public async listVaultLedger(vaultId: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/vaults/${vaultId}/ledger`);
  }

  public async settleVaultProfit(
    vaultId: string,
    payload: { realized_pnl_usdt: string; idempotency_key: string; note?: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/vaults/${vaultId}/settle-profit`, { method: "POST", body: payload });
  }

  public async withdrawLockbox(
    vaultId: string,
    payload: { amount_usdt: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/vaults/${vaultId}/lockbox-withdraw`, { method: "POST", body: payload });
  }

  public async topupVault(
    vaultId: string,
    payload: { amount_usdt: string; total_user_equity_usdt: string; idempotency_key: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/vaults/${vaultId}/topup`, { method: "POST", body: payload });
  }

  public async rebalanceBarbellVault(
    vaultId: string,
    payload: { rocket_vault_id?: string; rocket_equity_usdt?: string; idempotency_key: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/vaults/${vaultId}/barbell-rebalance`, { method: "POST", body: payload });
  }

  public async getDatahubHealth(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/datahub/health");
  }

  public async getDatahubIndices(limit = 24): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/datahub/indices?limit=${String(limit)}`);
  }

  public async getDatahubMacroImpacts(eventCode?: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    const q = eventCode ? `?event_code=${encodeURIComponent(eventCode)}` : "";
    return this.request(`/api/v1/datahub/macro-impacts${q}`);
  }

  public async getDatahubBlackSwans(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/datahub/black-swans");
  }

  public async getDatahubLineage(exchange?: string, status?: string): Promise<ApiResponse<Record<string, unknown>[]>> {
    const qs = new URLSearchParams();
    if (exchange) qs.set("exchange", exchange);
    if (status) qs.set("status", status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.request(`/api/v1/datahub/lineage${suffix}`);
  }

  public async queryDatahubDataset(params: {
    exchange?: string;
    symbol?: string;
    timeframe?: string;
    limit?: number;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    const qs = new URLSearchParams();
    if (params.exchange) qs.set("exchange", params.exchange);
    if (params.symbol) qs.set("symbol", params.symbol);
    if (params.timeframe) qs.set("timeframe", params.timeframe);
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    return this.request(`/api/v1/datahub/datasets/history?${qs.toString()}`);
  }

  public async adminSeedDatahub(totpCode?: string): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/datahub/seed", { method: "POST", totpCode });
  }

  public async adminGetDatahubQuality(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/datahub/quality");
  }

  public async listSupportedExchanges(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/exchanges/supported");
  }

  public async getUnifiedMarginOverview(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/exchanges/unified-margin");
  }

  public async previewSmartRoute(payload: {
    symbol: string;
    side: "buy" | "sell";
    quantity: string;
    prefer_maker?: boolean;
    venues: Array<{
      account_id?: string;
      exchange: string;
      available_balance: string;
      vip_tier?: string;
      maker_fee_bps?: string;
      taker_fee_bps?: string;
      platform_token_discount_active?: boolean;
      platform_token_discount_pct?: string;
      bids: Array<[string, string]>;
      asks: Array<[string, string]>;
    }>;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/exchanges/smart-route-preview", { method: "POST", body: payload });
  }

  public async analyzeFeeOptimization(payload: {
    account_id: string;
    vip_tier?: string;
    maker_fee_bps?: string;
    taker_fee_bps?: string;
    platform_token_discount_active?: boolean;
    platform_token_discount_pct?: string;
    thirty_day_volume_usdt?: string;
    account_equity_usdt?: string;
    high_fee_equity_threshold_pct?: string;
    recent_fills?: Array<{
      is_maker: boolean;
      notional_usdt: string;
      fee_usdt: string;
      realized_pnl_usdt?: string;
    }>;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/exchanges/fee-optimization", { method: "POST", body: payload });
  }

  public async listEarnProducts(asset = "USDT"): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(`/api/v1/exchanges/earn/products?asset=${encodeURIComponent(asset)}`);
  }

  public async dispatchEarnAction(payload: {
    account_id: string;
    action: "subscribe" | "redeem";
    asset?: string;
    amount: string;
    product_id?: string;
    has_earn_permission?: boolean;
    estimated_apy_pct?: string;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/exchanges/earn/action", { method: "POST", body: payload });
  }

  public async getCapitalQuizQuestions(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/templates/quiz/questions");
  }

  public async evaluateCapitalQuiz(payload: {
    capital_tier: string;
    max_drawdown_tolerance: string;
    horizon?: string;
    monitoring_frequency?: string;
    risk_style?: string;
    capital_usdt?: string;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/templates/quiz/evaluate", { method: "POST", body: payload });
  }

  public async listMarketPlaybooks(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/templates/playbooks");
  }

  public async applyMarketPlaybook(
    code: string,
    payload: { capital_usdt: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/templates/playbooks/${encodeURIComponent(code)}/apply`, {
      method: "POST",
      body: payload,
    });
  }

  public async listTemplateCatalog(params?: {
    strategy_key?: string;
    symbol?: string;
    capital_tier?: string;
    earn_tier?: string;
  }): Promise<ApiResponse<{ total: number; items: Record<string, unknown>[] }>> {
    const qs = new URLSearchParams();
    if (params?.strategy_key) qs.set("strategy_key", params.strategy_key);
    if (params?.symbol) qs.set("symbol", params.symbol);
    if (params?.capital_tier) qs.set("capital_tier", params.capital_tier);
    if (params?.earn_tier) qs.set("earn_tier", params.earn_tier);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this.request(`/api/v1/templates/catalog${suffix}`);
  }

  public async adaptCatalogTemplate(
    templateId: string,
    payload: { available_capital_usdt: string; min_notional_usdt?: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/templates/catalog/${encodeURIComponent(templateId)}/adapt`, {
      method: "POST",
      body: payload,
    });
  }

  public async listAiPersonas(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/templates/ai-personas");
  }

  public async listAutomationPresets(): Promise<
    ApiResponse<{ total: number; items: Record<string, unknown>[] }>
  > {
    return this.request("/api/v1/templates/automation-presets");
  }

  public async adminEvaluateTemplateEvidence(
    payload: Record<string, unknown>,
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/templates/evidence/evaluate", {
      method: "POST",
      body: payload,
      totpCode,
    });
  }

  public async calculatePortfolioVar(payload: Record<string, unknown>): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/v1/risk-lab/portfolio-var", { method: "POST", body: payload });
  }

  public async listStressScenarios(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/risk-lab/stress-test/scenarios");
  }

  public async runStressTest(payload: Record<string, unknown>): Promise<
    ApiResponse<{ reports: Record<string, unknown>[] }>
  > {
    return this.request("/api/v1/risk-lab/stress-test/run", { method: "POST", body: payload });
  }

  public async createReplaySession(payload: Record<string, unknown>): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/v1/risk-lab/replay/sessions", { method: "POST", body: payload });
  }

  public async stepReplaySession(
    sessionId: string,
    payload: { bars_count?: number; speed_multiplier?: number }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/risk-lab/replay/sessions/${encodeURIComponent(sessionId)}/step`, {
      method: "POST",
      body: payload,
    });
  }

  public async replayManualOrder(
    sessionId: string,
    payload: { side: "buy" | "sell"; quantity: string; stop_loss_price?: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(
      `/api/v1/risk-lab/replay/sessions/${encodeURIComponent(sessionId)}/manual-order`,
      { method: "POST", body: payload }
    );
  }

  public async submitReplayChallenge(
    sessionId: string,
    payload: { challenge_id: string; display_name?: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(
      `/api/v1/risk-lab/replay/sessions/${encodeURIComponent(sessionId)}/submit-challenge`,
      { method: "POST", body: payload }
    );
  }

  public async getReplayLeaderboard(
    challengeId: string
  ): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request(
      `/api/v1/risk-lab/replay/challenges/${encodeURIComponent(challengeId)}/leaderboard`
    );
  }

  public async proposeAiResearch(payload: Record<string, unknown>): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/v1/ai-lab/researcher/propose", { method: "POST", body: payload });
  }

  public async listAiResearchQueue(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/v1/ai-lab/researcher/queue");
  }

  public async reviewAiResearchProposal(
    proposalId: string,
    payload: { decision: "approve_paper" | "reject"; note?: string }
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(
      `/api/v1/ai-lab/researcher/queue/${encodeURIComponent(proposalId)}/review`,
      { method: "POST", body: payload }
    );
  }

  public async crossValidateAiSignal(payload: Record<string, unknown>): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/v1/ai-lab/cross-validate", { method: "POST", body: payload });
  }

  public async queryAiRagKnowledge(payload: {
    query: string;
    top_k?: number;
    personal_reviews?: Array<Record<string, string>>;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/ai-lab/rag/query", { method: "POST", body: payload });
  }

  public async evaluateNoAiShadowControl(payload: Record<string, unknown>): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/v1/ai-lab/shadow-control/evaluate", {
      method: "POST",
      body: payload,
    });
  }

  public async issueVerifiableTrackRecord(payload: {
    bot_id: string;
    hide_absolute_amounts?: boolean;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/track-records/issue", { method: "POST", body: payload });
  }

  public async verifyPublicTrackRecord(
    shareToken: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/track-records/verify/${encodeURIComponent(shareToken)}`);
  }

  public async verifyTrackRecordPayload(payload: Record<string, unknown>): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/v1/track-records/verify-payload", { method: "POST", body: payload });
  }

  public async getVaultEntitlements(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/vaults/entitlements");
  }

  public async adminListExchangesHealth(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/ops/exchanges/health");
  }

  public async adminListEarnSchemes(): Promise<ApiResponse<Record<string, unknown>[]>> {
    return this.request("/api/admin/v1/ops/schemes");
  }

  public async adminUpdateEarnScheme(
    schemeCode: string,
    payload: {
      max_leverage: string;
      daily_loss_limit_pct: string;
      max_drawdown_limit_pct: string;
      min_equity_usdt: string;
      enabled_by_default?: boolean;
    },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/admin/v1/ops/schemes/${encodeURIComponent(schemeCode)}`, {
      method: "PUT",
      body: payload,
      totpCode,
    });
  }

  public async adminGetAiResearchOverview(): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ops/ai-research/overview");
  }

  public async adminOverrideRejectResearch(
    proposalId: string,
    payload: { note: string },
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(
      `/api/admin/v1/ops/ai-research/${encodeURIComponent(proposalId)}/override-reject`,
      { method: "POST", body: payload, totpCode }
    );
  }

  public async launchAutopilotBot(payload: {
    credential_id?: string;
    allocated_equity_usdt?: string;
    trading_mode?: string;
    market_type?: string;
    auto_start?: boolean;
  }): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/v1/bots/autopilot", {
      method: "POST",
      body: payload,
    });
  }

  public async getDatahubNews(
    limit = 25
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request(`/api/v1/datahub/news?limit=${encodeURIComponent(String(limit))}`);
  }

  public async adminRefreshDatahubNews(
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/datahub/news/refresh", {
      method: "POST",
      totpCode,
    });
  }

  public async adminGetAutoTrainerStatus(): Promise<
    ApiResponse<Record<string, unknown>>
  > {
    return this.request("/api/admin/v1/ops/auto-trainer/status");
  }

  public async adminRunAutoTrainer(
    totpCode?: string
  ): Promise<ApiResponse<Record<string, unknown>>> {
    return this.request("/api/admin/v1/ops/auto-trainer/run", {
      method: "POST",
      body: {},
      totpCode,
      timeoutMs: 120000,
    });
  }

  public async request<T>(
    path: string,
    options: {
      method?: string | undefined;
      traceId?: string | undefined;
      totpCode?: string | undefined;
      extraHeaders?: Record<string, string> | undefined;
      timeoutMs?: number | undefined;
      body?: unknown;
      _retried401?: boolean | undefined;
    } = {}
  ): Promise<ApiResponse<T>> {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      controller.abort();
    }, options.timeoutMs ?? this.timeoutMs);

    const headers: Record<string, string> = {
      Accept: "application/json",
    };
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (options.traceId) {
      headers["X-Trace-ID"] = options.traceId;
    }
    if (options.totpCode) {
      headers["X-TOTP-Code"] = options.totpCode;
    }
    if (options.extraHeaders) {
      Object.assign(headers, options.extraHeaders);
    }
    const token = this.getToken?.();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    try {
      const init: RequestInit = {
        method: options.method ?? "GET",
        headers,
        signal: controller.signal,
      };
      if (options.body !== undefined) {
        init.body = JSON.stringify(options.body);
      }
      const fetchFn = this.fetchImpl;
      const response =
        typeof globalThis.fetch === "function" && fetchFn === globalThis.fetch
          ? await globalThis.fetch(`${this.baseUrl}${path}`, init)
          : await fetchFn(`${this.baseUrl}${path}`, init);

      const rawText = await response.text();
      let body: ApiResponse<T> | null = null;
      if (rawText) {
        try {
          body = JSON.parse(rawText) as ApiResponse<T>;
        } catch {
          body = null;
        }
      }
      if (
        response.status === 401 &&
        !options._retried401 &&
        !path.startsWith("/api/v1/auth/") &&
        this.onUnauthorized
      ) {
        const refreshed = await this.onUnauthorized();
        if (typeof refreshed === "string" && refreshed.length > 0) {
          return this.request<T>(path, { ...options, _retried401: true });
        }
      }

      if (!response.ok || !body || body.code !== 0) {
        throw new AlphaLynxSdkError(
          body?.message || `Request failed (${String(response.status)})`,
          body?.code ?? response.status,
          response.status
        );
      }
      return body;
    } finally {
      clearTimeout(timer);
    }
  }
}

export function resolveRuntimeApiOrigin(): string {
  const envBase = process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/api\/v1$/, "");
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host === "localhost" || host === "127.0.0.1") {
      return "http://localhost:8000";
    }
    if (envBase && !envBase.includes("localhost") && !envBase.includes("127.0.0.1")) {
      return envBase;
    }
    if (host.startsWith("app.") || host.startsWith("admin.")) {
      return `${window.location.protocol}//${host.replace(/^(app|admin)\./, "api.")}`;
    }
    return window.location.origin;
  }
  return envBase || "http://localhost:8000";
}

export function resolveRuntimeWsUrl(): string | undefined {
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host === "localhost" || host === "127.0.0.1") {
      return "ws://localhost:8001/connection/websocket";
    }
    const envWs = process.env.NEXT_PUBLIC_CENTRIFUGO_WS_URL;
    if (envWs && !envWs.includes("localhost") && !envWs.includes("127.0.0.1")) {
      return envWs;
    }
    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    if (host.startsWith("app.") || host.startsWith("admin.")) {
      return `${wsProto}//${host.replace(/^(app|admin)\./, "ws.")}/connection/websocket`;
    }
    return `${wsProto}//${window.location.host}/connection/websocket`;
  }
  return process.env.NEXT_PUBLIC_CENTRIFUGO_WS_URL;
}
