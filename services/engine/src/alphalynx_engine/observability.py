"""交易引擎、雷达、AI、风控与队列积压统一 Prometheus 监控指标。"""

from prometheus_client import Counter, Gauge, Histogram

BOTS_STATUS_GAUGE = Gauge(
    "alphalynx_bots_total",
    "按状态与交易环境分布的机器人数量",
    labelnames=("status", "environment"),
)

ORDER_EXECUTION_LATENCY_MS = Histogram(
    "alphalynx_order_execution_latency_ms",
    "订单路由到交易所回执的延迟（毫秒）",
    labelnames=("exchange", "order_type"),
    buckets=(10.0, 25.0, 50.0, 100.0, 200.0, 400.0, 800.0, 1500.0, 5000.0),
)

ORDERS_TOTAL = Counter(
    "alphalynx_orders_total",
    "订单执行结果计数",
    labelnames=("exchange", "status"),
)

EXCHANGE_API_REQUESTS_TOTAL = Counter(
    "alphalynx_exchange_api_requests_total",
    "交易所 REST/WS 请求总数与结果状态",
    labelnames=("exchange", "outcome"),
)

EXCHANGE_RATE_LIMIT_HITS_TOTAL = Counter(
    "alphalynx_exchange_rate_limit_hits_total",
    "交易所限流器触发与 429 命中计数",
    labelnames=("exchange",),
)

RADAR_FACTOR_UPDATE_LATENCY_MS = Histogram(
    "alphalynx_radar_factor_update_latency_ms",
    "机会雷达全市场因子增量计算耗时（毫秒）",
    labelnames=("exchange",),
    buckets=(10.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0),
)

RADAR_LAST_UPDATE_TS = Gauge(
    "alphalynx_radar_last_update_timestamp_seconds",
    "机会雷达最近一次成功更新因子与榜单的 Unix 时间戳（秒）",
)

MARKET_LAST_TICK_TS = Gauge(
    "alphalynx_market_last_tick_timestamp_seconds",
    "公共行情最近一次收到交易所行情的 Unix 时间戳（秒）",
    labelnames=("exchange",),
)

AI_CALL_LATENCY_MS = Histogram(
    "alphalynx_ai_call_latency_ms",
    "AI 专家委员会与小灵助手调用延迟（毫秒）",
    labelnames=("provider", "model"),
    buckets=(100.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0, 10000.0, 20000.0),
)

AI_COST_USD_TOTAL = Counter(
    "alphalynx_ai_cost_usd_total",
    "AI 模型累计费用（USD）",
    labelnames=("provider", "model"),
)

QUEUE_BACKLOG_SIZE = Gauge(
    "alphalynx_queue_backlog_size",
    "Redis Streams 与 arq 异步任务队列积压长度",
    labelnames=("queue",),
)

CIRCUIT_BREAKER_TRIGGERS_TOTAL = Counter(
    "alphalynx_circuit_breaker_triggers_total",
    "Lynx Shield 风控熔断触发次数",
    labelnames=("scope", "mode"),
)
