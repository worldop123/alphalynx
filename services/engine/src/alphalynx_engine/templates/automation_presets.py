"""30+ 风控与 IF→THEN 条件自动化预设模板库（复用并扩展 automation 引擎规则模型）。"""

from typing import Any

from alphalynx_engine.automation.engine import AUTOMATION_TEMPLATES

_EXTRA_RISK_AUTOMATION_TEMPLATES: list[dict[str, Any]] = [
    {
        "code": "cpi_pre_30m_1x",
        "name": "CPI 发布前 30 分钟强制降为 1x 杠杆",
        "category": "macro_guard",
        "description": "检测到美国 CPI 发布倒计时 <= 30 分钟，自动将全仓高倍合约杠杆降至 1x。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "macro_countdown_min", "event_code": "CPI", "cmp": "<=", "value": "30"},
                {"metric": "macro_countdown_min", "event_code": "CPI", "cmp": ">=", "value": "0"},
            ],
        },
        "action_type": "clamp_leverage",
        "action_params": {"max_leverage": "1"},
        "cooldown_seconds": 3600,
    },
    {
        "code": "nfp_pre_15m_halt_new",
        "name": "非农发布前 15 分钟暂停所有高风险新开仓",
        "category": "macro_guard",
        "description": "NFP 非农数据前 15 分钟冻结 L3/L4 新建仓请求，已有止损继续生效。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "macro_countdown_min", "event_code": "NFP", "cmp": "<=", "value": "15"},
                {"metric": "macro_countdown_min", "event_code": "NFP", "cmp": ">=", "value": "0"},
            ],
        },
        "action_type": "pause_new_entries",
        "action_params": {"tiers": ["L3", "L4"]},
        "cooldown_seconds": 3600,
    },
    {
        "code": "funding_3periods_overheat_trim",
        "name": "资金费率连续 3 期过热减仓 30%",
        "category": "derivatives_risk",
        "description": "年化资金费率持续 >= 75% 且多空拥挤时自动减仓 30% 锁定多头利润。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "funding_rate_annual_pct", "cmp": ">=", "value": "75"},
                {"metric": "overheat_consecutive_periods", "cmp": ">=", "value": "3"},
            ],
        },
        "action_type": "reduce_position_pct",
        "action_params": {"reduce_pct": "30"},
        "cooldown_seconds": 14400,
    },
    {
        "code": "weekend_low_liquidity_guard",
        "name": "周末低流动性保护降杠杆",
        "category": "liquidity_guard",
        "description": "周六/周日 ±2% 深度低于平时 40% 时自动下调挂单名义额与杠杆。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "is_weekend_utc", "cmp": "==", "value": "1"},
                {"metric": "depth_2pct_ratio_pct", "cmp": "<", "value": "60"},
            ],
        },
        "action_type": "switch_trading_mode",
        "action_params": {"target_mode": "conservative"},
        "cooldown_seconds": 21600,
    },
    {
        "code": "profit_lockbox_auto_sweep",
        "name": "利润达标自动转入只进不出保险箱",
        "category": "vault_protection",
        "description": "资金仓已实现利润突破 20% 门槛时自动将超额盈利抽离并锁入利润保险箱。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "vault_realized_roi_pct", "cmp": ">=", "value": "20"},
            ],
        },
        "action_type": "vault_lockbox_sweep",
        "action_params": {"lockbox_pct": "30"},
        "cooldown_seconds": 7200,
    },
    {
        "code": "drawdown_10_halve_leverage",
        "name": "回撤达 10% 自动杠杆减半",
        "category": "vault_protection",
        "description": "资金仓从高水位回撤达到 10%，联动 Lynx Shield 阶梯降杠杆至 50%。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "vault_drawdown_pct", "cmp": ">=", "value": "10"}],
        },
        "action_type": "clamp_leverage_scale",
        "action_params": {"scale": "0.5"},
        "cooldown_seconds": 1800,
    },
    {
        "code": "drawdown_20_quarter_leverage",
        "name": "回撤达 20% 杠杆压至 25%",
        "category": "vault_protection",
        "description": "回撤触及 20% 二级防线，仅允许轻仓低杠杆修复或对冲。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "vault_drawdown_pct", "cmp": ">=", "value": "20"}],
        },
        "action_type": "clamp_leverage_scale",
        "action_params": {"scale": "0.25"},
        "cooldown_seconds": 1800,
    },
    {
        "code": "liq_distance_under_15_deleverage",
        "name": "强平距离小于 15% 自动减仓 40%",
        "category": "position_guard",
        "description": "Lynx Guard 检测到任意仓位强平距离跌破 15% 时立即市价减仓并告警。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "liq_distance_pct", "cmp": "<", "value": "15"}],
        },
        "action_type": "reduce_position_pct",
        "action_params": {"reduce_pct": "40", "notify": True},
        "cooldown_seconds": 300,
    },
    {
        "code": "breakeven_after_5pct_gain",
        "name": "浮盈超 5% 自动上移保本止损",
        "category": "position_guard",
        "description": "手动或策略多空单浮盈达到 5% 后触发 Lynx Guard 将止损推至开仓成本线以上。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "unrealized_pnl_pct", "cmp": ">=", "value": "5"}],
        },
        "action_type": "move_stop_to_entry",
        "action_params": {"buffer_pct": "0.2"},
        "cooldown_seconds": 600,
    },
    {
        "code": "btc_volatility_spike_pause_grid",
        "name": "BTC 15m 波动飙升超阈值暂停网格防穿透",
        "category": "volatility_guard",
        "description": "15 分钟振幅 >= 3.5% 时暂时冻结网格挂单等待企稳。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "btc_15m_range_pct", "cmp": ">=", "value": "3.5"}],
        },
        "action_type": "pause_bots_by_category",
        "action_params": {"category": "grid"},
        "cooldown_seconds": 1800,
    },
    {
        "code": "usdt_depeg_alert_exit",
        "name": "USDT 汇率跌破 0.992 避险提醒与暂停开仓",
        "category": "stablecoin_risk",
        "description": "监测稳定币脱锚超 0.8% 时立即暂停稳定币保证金策略并通知用户。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "usdt_usd_price", "cmp": "<", "value": "0.992"}],
        },
        "action_type": "pause_new_entries_and_notify",
        "action_params": {"severity": "critical"},
        "cooldown_seconds": 900,
    },
    {
        "code": "fear_greed_extreme_fear_dca_boost",
        "name": "恐惧贪婪指数 <= 18 启动定投温和加码",
        "category": "sentiment_dca",
        "description": "极端恐慌区间在保守/稳健预算上限内将值平均定投系数调至 1.25x。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "fear_greed_index", "cmp": "<=", "value": "18"}],
        },
        "action_type": "scale_dca_multiplier",
        "action_params": {"multiplier": "1.25"},
        "cooldown_seconds": 86400,
    },
    {
        "code": "fear_greed_extreme_greed_take_profit",
        "name": "恐惧贪婪指数 >= 85 分批止盈 25%",
        "category": "sentiment_dca",
        "description": "市场进入极度贪婪拥挤阶段自动对现货趋势仓位兑现 25% 盈利。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "fear_greed_index", "cmp": ">=", "value": "85"}],
        },
        "action_type": "take_profit_pct",
        "action_params": {"sell_pct": "25"},
        "cooldown_seconds": 43200,
    },
    {
        "code": "radar_top_opportunity_notify",
        "name": "Lynx Radar 高分趋势突破信号推送",
        "category": "radar_alert",
        "description": "出现评分 >= 85 且量能突增 >= 3x 的 trend_breakout 机会时多渠道提醒。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "radar_score", "cmp": ">=", "value": "85"},
                {"metric": "volume_spike_ratio", "cmp": ">=", "value": "3.0"},
            ],
        },
        "action_type": "send_notification",
        "action_params": {"channels": ["in_app", "telegram"]},
        "cooldown_seconds": 1800,
    },
    {
        "code": "new_listing_alert_only",
        "name": "新币公告识别即时安全提醒（默认禁自动买入）",
        "category": "radar_alert",
        "description": "检测到主流交易所新币上线公告后仅发送风控简报，保护主仓安全。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "new_listing_detected", "cmp": "==", "value": "1"}],
        },
        "action_type": "send_notification",
        "action_params": {"channels": ["in_app", "telegram"], "auto_trade": False},
        "cooldown_seconds": 300,
    },
    {
        "code": "api_latency_over_1500ms_halt",
        "name": "交易所私有流/下单延迟超 1500ms 暂停高频策略",
        "category": "infra_health",
        "description": "检测到 API P95 延迟超过 1.5 秒立即暂停做市与跨所价差套利。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "exchange_api_latency_ms", "cmp": ">", "value": "1500"}],
        },
        "action_type": "pause_bots_by_category",
        "action_params": {"category": "arbitrage"},
        "cooldown_seconds": 600,
    },
    {
        "code": "daily_loss_80pct_prewarn",
        "name": "日内亏损接近熔断线 80% 提前降频保护",
        "category": "risk_shield",
        "description": "在正式触发硬熔断前先将可开单频率限制为每小时最多 1 单。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "daily_loss_budget_used_pct", "cmp": ">=", "value": "80"}],
        },
        "action_type": "throttle_order_rate",
        "action_params": {"max_orders_per_hour": 1},
        "cooldown_seconds": 3600,
    },
    {
        "code": "consecutive_losses_3_cooldown",
        "name": "单机器人连续止损 3 次自动静默 6 小时",
        "category": "risk_shield",
        "description": "防止信号与当前市场完全错拍导致连环磨损。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "consecutive_losses", "cmp": ">=", "value": "3"}],
        },
        "action_type": "pause_bot_temporarily",
        "action_params": {"pause_minutes": 360},
        "cooldown_seconds": 3600,
    },
    {
        "code": "oi_spike_without_price_move",
        "name": "持仓量激增超 15% 但价格横盘预警即将大变盘",
        "category": "derivatives_risk",
        "description": "杠杆筹码高度堆积往往伴随方向选择，提示收敛网格或加宽止损。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "oi_24h_change_pct", "cmp": ">=", "value": "15"}],
        },
        "action_type": "send_notification",
        "action_params": {"channels": ["in_app"], "tag": "squeeze_warning"},
        "cooldown_seconds": 7200,
    },
    {
        "code": "strategy_decay_auto_deweight",
        "name": "模板/策略 90 天衰退触发自动降权一半",
        "category": "evidence_guard",
        "description": "当滚动夏普显著跌破回测基线时自动减半该机器人分配额度。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "strategy_decay_status", "cmp": "==", "value": "demoted_decay"}],
        },
        "action_type": "scale_bot_allocation",
        "action_params": {"factor": "0.5"},
        "cooldown_seconds": 86400,
    },
    {
        "code": "fee_ratio_alert_switch_maker",
        "name": "累计手续费占比超 1.5% 自动切为 Maker-First",
        "category": "fee_optimizer",
        "description": "联动手续费优化引擎将市价吃单切换为优先挂单降低摩擦磨损。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "fee_to_equity_pct", "cmp": ">=", "value": "1.5"}],
        },
        "action_type": "enable_maker_first",
        "action_params": {"enabled": True},
        "cooldown_seconds": 86400,
    },
    {
        "code": "earn_idle_usdt_daily_sweep",
        "name": "每日空闲 USDT 超 200U 自动清扫至活期理财",
        "category": "earn_yield",
        "description": "保留安全缓冲垫后将未占用 USDT 自动调往活期理财吃息。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "idle_excess_usdt", "cmp": ">=", "value": "200"}],
        },
        "action_type": "trigger_earn_sweep",
        "action_params": {"asset": "USDT"},
        "cooldown_seconds": 43200,
    },
    {
        "code": "rocket_vault_double_sweep",
        "name": "L4 火箭仓净值翻倍自动抽回本金与半数利润",
        "category": "vault_protection",
        "description": "强制保护盈利不回吐：达到 2x 初始本金立即执行抽离回流主金库。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "vault_equity_multiple", "cmp": ">=", "value": "2.0"}],
        },
        "action_type": "vault_profit_sweep",
        "action_params": {"keep_principal": False},
        "cooldown_seconds": 3600,
    },
    {
        "code": "cross_exchange_basis_negative_exit",
        "name": "跨所/期现正基差转负立即同步平仓退出",
        "category": "arbitrage_guard",
        "description": "避免持续亏损基差磨损本金，双腿同时市价平仓回归 USDT。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "annualized_basis_pct", "cmp": "<", "value": "-1.0"}],
        },
        "action_type": "close_arbitrage_legs",
        "action_params": {"reduce_only": True},
        "cooldown_seconds": 600,
    },
    {
        "code": "btc_dominance_surge_rotate_alts_down",
        "name": "BTC 市占率单周急升减持山寨多头权重",
        "category": "macro_guard",
        "description": "吸血效应显著期减少小币种方向暴露，防备山寨流动性失血。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "btc_dom_7d_change_pct", "cmp": ">=", "value": "2.5"}],
        },
        "action_type": "reduce_altcoin_exposure",
        "action_params": {"target_cap_pct": "30"},
        "cooldown_seconds": 43200,
    },
    {
        "code": "token_unlock_24h_pre_hedge",
        "name": "持仓币种 24h 内大额解锁 >= 3% 自动警示并缩仓",
        "category": "event_guard",
        "description": "防范悬崖解锁抛压冲击，提前 24 小时缩减对应币种 50% 仓位。",
        "condition_tree": {
            "op": "AND",
            "rules": [
                {"metric": "unlock_hours_away", "cmp": "<=", "value": "24"},
                {"metric": "unlock_supply_pct", "cmp": ">=", "value": "3.0"},
            ],
        },
        "action_type": "reduce_symbol_position_pct",
        "action_params": {"reduce_pct": "50"},
        "cooldown_seconds": 43200,
    },
    {
        "code": "manual_order_auto_sl_3pct",
        "name": "交易所 App 手动开仓自动挂载 3% 兜底止损",
        "category": "position_guard",
        "description": "Lynx Guard 实时发现手动单未带止损时 3 秒内自动补齐 3% 硬止损。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "manual_position_no_sl", "cmp": "==", "value": "1"}],
        },
        "action_type": "attach_stop_loss",
        "action_params": {"stop_loss_pct": "3.0"},
        "cooldown_seconds": 30,
    },
    {
        "code": "option_iv_percentile_90_covered_call",
        "name": "期权 IV 分位突破 90% 触发备兑加卖信号",
        "category": "options_guard",
        "description": "隐含波动率处于全年高位极值区间时提示现货持仓开启备兑看涨。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "iv_rank_pct", "cmp": ">=", "value": "90"}],
        },
        "action_type": "send_notification",
        "action_params": {"suggested_strategy": "covered_call"},
        "cooldown_seconds": 21600,
    },
    {
        "code": "ai_council_low_conf_veto",
        "name": "AI 委员会一致性低于 65% 自动转观望",
        "category": "ai_guard",
        "description": "专家严重分歧时避免强行交易。",
        "condition_tree": {
            "op": "AND",
            "rules": [{"metric": "council_confidence", "cmp": "<", "value": "65"}],
        },
        "action_type": "veto_ai_signal",
        "action_params": {"action": "hold"},
        "cooldown_seconds": 300,
    },
]


def _build_all_automation_presets() -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for item in AUTOMATION_TEMPLATES:
        code = str(item["code"])
        merged[code] = {"category": "core_preset", **item}
    for item in _EXTRA_RISK_AUTOMATION_TEMPLATES:
        code = str(item["code"])
        if code not in merged:
            merged[code] = dict(item)
    return list(merged.values())


RISK_AND_AUTOMATION_TEMPLATES: list[dict[str, Any]] = _build_all_automation_presets()
