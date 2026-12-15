"""公共行情服务 Prometheus 监控指标定义（订阅数、消息延迟、重连次数、数据质量异常）。"""

from prometheus_client import Counter, Gauge, Histogram

MARKET_ACTIVE_SUBSCRIPTIONS = Gauge(
    "alphalynx_market_active_subscriptions",
    "当前去重后的活跃公共行情 WebSocket 订阅数",
    labelnames=("exchange", "channel_type"),
)

MARKET_MESSAGE_LATENCY_MS = Histogram(
    "alphalynx_market_message_latency_ms",
    "交易所公共行情事件产生到引擎处理完成延迟（毫秒）",
    labelnames=("exchange", "channel_type"),
    buckets=(5.0, 15.0, 30.0, 50.0, 100.0, 200.0, 350.0, 500.0, 1000.0, 3000.0),
)

MARKET_WS_RECONNECT_TOTAL = Counter(
    "alphalynx_market_ws_reconnect_total",
    "公共行情 WebSocket 断线重连累计次数",
    labelnames=("exchange", "channel_type", "reason"),
)

MARKET_QUALITY_ANOMALIES_TOTAL = Counter(
    "alphalynx_market_quality_anomalies_total",
    "公共行情数据质量检查异常计数（时间戳断档、价格异常跳变）",
    labelnames=("exchange", "anomaly_type"),
)

MARKET_SYNC_EVENTS_TOTAL = Counter(
    "alphalynx_market_sync_events_total",
    "全市场交易对同步发现的变更事件计数",
    labelnames=("exchange", "event_type"),
)
