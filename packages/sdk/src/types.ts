/**
 * 统一 API 响应信封：{ code, message, data }
 */
export interface ApiResponse<T> {
  code: number;
  message: string;
  data: T;
}

export interface HealthPayload {
  status: string;
  service: string;
  env: string;
  timestamp: string;
}

export interface ReadinessPayload {
  status: string;
  checks: Record<string, string>;
  timestamp: string;
}

export interface AuthSessionData {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  refresh_expires_in: number;
  device_id: string;
  anomalous_location_alert: boolean;
  roles: string[];
}

export interface UserProfileDto {
  id: string;
  tenant_id: string;
  email: string;
  display_name: string;
  roles: string[];
  totp_enabled: boolean;
  invite_code: string | null;
}

export interface CredentialDto {
  id: string;
  exchange: string;
  environment: string;
  is_simulated: boolean;
  label: string;
  masked_api_key: string;
  permissions: Record<string, unknown>;
  ws_status: string;
  is_active: boolean;
  created_at: string;
}

export interface TradingModeProfileDto {
  id: string;
  name: string;
  mode: string;
  max_leverage: string;
  risk_per_trade_pct: string;
  daily_loss_limit_pct: string;
  max_drawdown_limit_pct: string;
  allowed_strategies: string[];
  is_circuit_breaker_enabled: boolean;
  is_default: boolean;
}

export interface DynamicPositionConfigDto {
  enabled: boolean;
  harvest_mode: "steady_harvest" | "pulse_adaptive" | "trend_hold";
  entry_fee_bps?: string | number;
  exit_fee_bps?: string | number;
  estimated_slippage_bps?: string | number;
  breakeven_buffer_pct?: string | number;
  trailing_drawdown_pct?: string | number;
  trailing_atr_mult?: string | number;
  pulse_min_net_harvest_pct?: string | number;
  pulse_fast_close_ratio_pct?: string | number;
  time_decay_enabled?: boolean;
  max_sideways_hours?: string | number;
  negative_funding_bleed_exit?: boolean;
  atr_derisk_enabled?: boolean;
  drawdown_derisk_enabled?: boolean;
  pyramid_enabled?: boolean;
  auto_deleverage_enabled?: boolean;
  auto_increase_leverage_enabled?: boolean;
  max_custom_leverage?: string | number;
  margin_mode?: "cross" | "isolated";
  harvest_ladder?: Array<{
    trigger_net_pct: string | number;
    close_ratio_pct: string | number;
    move_sl_to_breakeven: boolean;
  }>;
}

export interface BotNetPnlSummaryDto {
  gross_unrealized_pnl_usdt: string;
  actual_fees_usdt: string;
  est_exit_fee_usdt: string;
  est_slippage_usdt: string;
  total_funding_usdt: string;
  net_pnl_usdt: string;
  est_close_net_usdt: string;
  breakeven_threshold_pct: string;
}

export interface BotDto {
  id: string;
  name: string;
  exchange: string;
  environment: string;
  is_simulated: boolean;
  market_type: string;
  symbol: string;
  strategy_code: string;
  trading_mode: string;
  status: string;
  allocated_equity_usdt: string;
  current_equity_usdt: string;
  daily_pnl_usdt: string;
  dynamic_position_config?: DynamicPositionConfigDto;
  net_pnl_summary?: BotNetPnlSummaryDto;
}

export interface BacktestJobDto {
  id: string;
  strategy_code: string;
  symbol: string;
  timeframe: string;
  status: string;
  is_simulated: boolean;
  progress_pct: number;
  metrics: Record<string, unknown>;
  error_message: string | null;
}

export interface RadarOpportunityDto {
  id: string;
  exchange: string;
  market_type: string;
  symbol: string;
  opportunity_type: string;
  score: string;
  l1_metrics: Record<string, unknown>;
  l2_metrics: Record<string, unknown>;
  ai_summary: string | null;
  detected_at: string;
}

export interface CouncilExpertDto {
  role: string;
  title: string;
  stance: string;
  confidence: number;
  rationale: string;
}

export interface CouncilDecisionDto {
  decision_id: string;
  symbol: string;
  consensus_stance: string;
  consensus_confidence: number;
  recommended_strategy: string;
  summary_zh: string;
  shield_decision: string;
  shield_reason: string;
  experts: CouncilExpertDto[];
}

export interface XiaoLingReplyDto {
  answer: string;
  model: string;
  provider?: string;
  llm_tokens_used?: number;
  latency_ms?: number;
  tokens_per_sec?: number;
  disclaimer: string;
}

export interface OverviewPeriodBucketDto {
  bots_count: number;
  running_count: number;
  allocated_usdt: number;
  current_equity_usdt: number;
  period_fills: number;
  period_buy_fills: number;
  period_sell_fills: number;
  period_closed_fills: number;
  period_win_fills: number;
  period_win_rate_pct: number;
  period_turnover_usdt: number;
  period_realized_pnl_usdt: number;
  period_gross_profit_usdt: number;
  period_gross_loss_usdt: number;
  period_fees_usdt: number;
  period_net_pnl_usdt: number;
  cumulative_realized_usdt: number;
  cumulative_unrealized_usdt: number;
  cumulative_fees_usdt: number;
  cumulative_funding_usdt: number;
  cumulative_net_pnl_usdt: number;
}

export interface OverviewBotAnalyticsRowDto {
  bot_id: string;
  name: string;
  exchange: string;
  environment: string;
  market_type: string;
  market_bucket: "spot" | "perp" | "options";
  symbol: string;
  strategy_code: string;
  trading_mode: string;
  status: string;
  allocated_equity_usdt: number;
  current_equity_usdt: number;
  period_fills: number;
  period_win_rate_pct: number;
  period_turnover_usdt: number;
  period_realized_pnl_usdt: number;
  period_fees_usdt: number;
  period_net_pnl_usdt: number;
  cumulative_realized_usdt: number;
  cumulative_unrealized_usdt: number;
  cumulative_fees_usdt: number;
  cumulative_funding_usdt: number;
  cumulative_net_pnl_usdt: number;
  roi_pct: number;
}

export interface OverviewAnalyticsDto {
  preset: string;
  start_date: string;
  end_date: string;
  start_utc: string;
  end_utc: string;
  summary: OverviewPeriodBucketDto;
  by_market: Record<"spot" | "perp" | "options", OverviewPeriodBucketDto>;
  per_bot: OverviewBotAnalyticsRowDto[];
  equity_points: Array<{ time: number; value: number }>;
}

export interface HubStrategyDto {
  code: string;
  name: string;
  author: string;
  category: string;
  recommended_modes: string[];
  markets: string[];
  sample_return_30d_pct: string;
  sample_max_drawdown_pct: string;
  sample_win_rate_pct: string;
  default_params: Record<string, unknown>;
  description: string;
}

export interface RealtimeTokenDto {
  connection_token: string;
  subscription_tokens: Record<string, string>;
  expires_in_seconds: number;
}

export interface ChannelSnapshotDto<T = Record<string, unknown>> {
  channel: string;
  seq: number;
  ts_ms: number;
  snapshot: T;
}

export interface RealtimeEnvelopeDto<T = Record<string, unknown>> {
  seq: number;
  channel: string;
  event_type: string;
  environment: string;
  is_simulated: boolean;
  event_ts_ms: number;
  published_ts_ms: number;
  payload: T;
}

export interface BillingCreditEventDto {
  id: string;
  purpose: string;
  status: string;
  cache_hit: boolean;
  credits_spent: number;
  latency_ms: number;
  called_at: string;
}

export interface BillingSummaryDto {
  subscription: {
    id: string | null;
    plan_code: string;
    plan_name: string;
    status: string;
    billing_cycle: string;
    expires_at: string | null;
    grace_until: string | null;
    days_remaining: number | null;
    monthly_price_usdt: string;
    annual_price_usdt: string;
  };
  credits: {
    daily_total: number;
    used_today: number;
    remaining_today: number;
    reset_at_utc: string;
    unit_weights: {
      ai_call: number;
      replay: number;
      active_bot: number;
    };
  };
  quotas: {
    bots_active: number;
    bots_running: number;
    max_active_bots: number;
    ai_used_today: number;
    ai_cache_hits_today: number;
    daily_ai_quota: number;
    ai_remaining_today: number;
    ai_calls_30d: number;
    replays_used_today: number;
    daily_replay_limit: number;
    backtests_running: number;
    backtest_concurrency: number;
    backtests_30d: number;
    max_backtest_days: number;
  };
  entitlements: {
    allow_live_trading: boolean;
    allow_options: boolean;
    allow_arbitrage: boolean;
    allow_stress_test: boolean;
    allow_smart_routing: boolean;
    allow_quant_researcher: boolean;
    allow_multi_model_cv: boolean;
    allow_subaccount_transfer: boolean;
    delayed_radar_only: boolean;
  };
  referral_rewards: {
    available_usdt: string;
    frozen_usdt: string;
    withdrawn_usdt: string;
  };
  profit_share: {
    enabled: boolean;
    share_pct: string;
    high_water_mark_usdt: string;
  };
  recent_credit_events: BillingCreditEventDto[];
}
