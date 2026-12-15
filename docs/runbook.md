# AlphaLynx · 灵犀 运维故障处理手册 (`docs/runbook.md`)

> 本手册覆盖生产环境核心告警的快速定位、止损处置与恢复验证 SOP。

---

## 1. 交易所宕机 / 连续报错 (`ExchangeConsecutiveErrors`)

### 现象与触发条件

- Prometheus 触发 `ExchangeConsecutiveErrors`（目标交易所 2 分钟 API 错误率 > 20%）或大量限流命中。
- Telegram / 邮件收到关键告警。

### 标准处置步骤

1. **立即风控降级（止损优先）**：
   - 登录管理后台 `https://admin.alphalynx.ai/risk`（需 IP 白名单 + 2FA）。
   - 若该交易所出现大面积 5xx/撮合故障，立即点击 **「暂停交易所」**（禁止在该所新开仓，保留现有平仓与止损监控）。
2. **核实官方状态与出口连通性**：
   - 确认 OKX / Binance Status 页面公告与维护窗口。
   - 在服务器查看 `engine-worker` 与 `streams` 结构化日志，排查是交易所侧故障还是 AWS EIP 被交易所限流/风控：
     ```bash
     docker compose -f deploy/docker-compose.prod.yml logs --tail=200 engine-worker streams | grep -iE "exchange|rate_limit|429|503"
     ```
3. **恢复与状态校对**：
   - 交易所恢复正常后，等待 `streams` 60 秒 REST 全量对账完成（确认 Grafana `PrivateStreamReconcileDiff` 归零）后再解除管理后台的交易所暂停开关。

---

## 2. 公共行情中断超过 30 秒 (`MarketDataInterrupted`)

### 现象与触发条件

- 超过 30 秒未收到特定交易所公共行情 WebSocket 推送，或 Grafana 行情延迟曲线断档。

### 标准处置步骤

1. **检查 `market-data` 容器与健康状态**：
   ```bash
   docker compose -f deploy/docker-compose.prod.yml ps market-data
   docker compose -f deploy/docker-compose.prod.yml logs --tail=200 market-data
   ```
2. **触发重启与缺口回补**：
   - 若 WS 心跳卡死，执行滚动重启（服务启动后自动按断点用 REST 补齐缺失 K 线）：
     ```bash
     docker compose -f deploy/docker-compose.prod.yml restart market-data
     ```
3. **联动安全验证**：
   - 确认策略未因过时行情误触发（策略依赖风控引擎价格偏离保护与 `StaleGuard` 提示）。
   - 查看 Grafana `alphalynx_market_message_latency_ms` P95 恢复至 `< 200ms`。

---

## 3. 私有数据流断开与对账异常 (`PrivateStreamsMassDisconnect` / `PrivateStreamReconcileDiff`)

### 现象与触发条件

- 多个用户 `exchange_accounts` 的私有 WebSocket 集中掉线、频繁重连，或 REST 60 秒全量对账检测到本地记录与交易所真实持仓/挂单不一致。

### 标准处置步骤

1. **定位分片节点**：
   ```bash
   docker compose -f deploy/docker-compose.prod.yml ps streams
   docker compose -f deploy/docker-compose.prod.yml logs --tail=300 streams | grep -iE "reconcile|ghost|invalid_key|disconnect"
   ```
2. **排查分布式锁与 Redis 健康**：
   - 检查 `redis-exporter` 内存与连接数，确认没有 Redis OOM 或阻塞导致分片心跳续约超时。
3. **排查幽灵仓位（Ghost Position）与币安 `listenKey` 续期**：
   - 若对账发现本地无记录但交易所存在仓位（或用户直接在交易所 App 手动操作），核对 `bot_events` 与 `risk_events` 确认 Lynx Guard 已同步接管强平距离守护；若因 `API_KEY_INVALID` 导致失效，核实用户已收到站内信与邮件通知。

---

## 4. 端到端实时推送高延迟或队列积压 (`RealtimePushP95High`)

### 现象与触发条件

- 交易所事件到 Centrifugo 推送 P95 > 1000ms，或 `alphalynx_queue_backlog_size{queue="realtime_events"}` 持续攀升。

### 标准处置步骤

1. 检查 `publisher` 与 `centrifugo` 资源占用及 Redis Streams `XLEN`：
   ```bash
   docker compose -f deploy/docker-compose.prod.yml exec redis \
     sh -c 'REDISCLI_AUTH="$(cat /run/secrets/redis_password)" redis-cli XLEN alphalynx:events:realtime'
   ```
2. 若出现积压，检查是否有单币种异常高频刷盘，可临时扩容 `publisher` / `api` 副本并观察 `centrifugo_node_num_clients`。

---

## 5. 紧急全局停止流程 (Global Emergency Kill Switch)

> **适用场景**：系统出现严重 bug、全市场极端闪崩、发现异常自动下单行为或需立即冻结全平台交易。

### 操作步骤

1. **方式一：后台管理面板（首选，自动记录完整审计日志）**
   - 登录 `https://admin.alphalynx.ai/risk` 并输入当前管理员 **2FA TOTP 动态验证码**。
   - 选择模式：
     - **A. 全局停止新开仓**：立即拒绝所有新开仓风控请求，允许减仓与止盈止损单。
     - **B. 全局一键平仓 + 停机**：触发全部运行中机器人的 `emergency_close` 指令并切换状态至 `stopped`。
2. **方式二：API / CLI 应急降级（后台 UI 不可达时）**
   - 向 Redis 控制流写入全局停止开关或紧急平仓信号，随后暂停 `engine-worker`：
     ```bash
     docker compose -f deploy/docker-compose.prod.yml pause engine-worker
     ```
   - 注意：**不要停止 `pnl` 与 `streams`**，确保仍持续同步交易所真实持仓并向用户推送仓位告警！
3. **恢复前核查清单**：
   - 导出 `risk_events`、`audit_logs` 与故障时间窗口 Loki 日志定位根因。
   - 对所有曾触发紧急停止的账户运行一轮 REST 持仓/挂单核验，确认无孤儿挂单后方可分批恢复 `engine-worker`。
