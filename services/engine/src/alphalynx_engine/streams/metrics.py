"""私有数据流、校对与端到端推送延迟 Prometheus 指标。"""

from prometheus_client import Counter, Gauge, Histogram

PRIVATE_ACTIVE_CONNECTIONS = Gauge(
    "alphalynx_private_active_connections",
    "当前活跃的交易所私有 WebSocket 连接数",
    labelnames=("exchange", "env"),
)

PRIVATE_WS_RECONNECT_TOTAL = Counter(
    "alphalynx_private_ws_reconnect_total",
    "交易所私有 WebSocket 断线重连累计次数",
    labelnames=("exchange", "env", "reason"),
)

REALTIME_E2E_LATENCY_MS = Histogram(
    "alphalynx_realtime_e2e_latency_ms",
    "交易所事件产生到 Centrifugo 推送完成端到端延迟（毫秒）",
    labelnames=("exchange", "channel_ns"),
    buckets=(10.0, 25.0, 50.0, 100.0, 200.0, 350.0, 500.0, 1000.0, 2500.0, 5000.0),
)

PRIVATE_RECONCILE_DIFFS_TOTAL = Counter(
    "alphalynx_private_reconcile_diffs_total",
    "每 60 秒 REST 校对发现状态差异并修正的累计次数",
    labelnames=("exchange", "diff_type"),
)
