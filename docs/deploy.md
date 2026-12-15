# AlphaLynx · 灵犀 生产环境部署指南 (`docs/deploy.md`)

> 品牌：AlphaLynx · 灵犀 — 洞见先机，纪律执行 / See the Alpha. Trade with Discipline.

---

## 1. 云基础设施与网络拓扑建议

### 1.1 服务器区域与规格选型

- **推荐区域**：**AWS 东京（`ap-northeast-1`）**（首选，与 Binance、OKX、Bybit 亚洲撮合节点网络 RTT 极低）或 **AWS 新加坡（`ap-southeast-1`）**。
- **固定弹性 IP（EIP）出口**：为宿主机的公网网卡或私有子网 NAT Gateway 绑定至少 1–2 个固定 **Elastic IP**，并在平台配置 `ALPHALYNX_PLATFORM_EGRESS_IPS` 中同步填写；用户在交易所创建 API Key 时须将这些固定出口 IP 加入交易所白名单。
- **推荐单机 / 双机规格（Ubuntu 22.04 / 24.04 LTS）**：
  - 核心应用 + 引擎节点：8 vCPU / 32 GiB RAM / 200 GiB GP3 NVMe（建议 6000 IOPS）。
  - 独立数据库磁盘建议挂载独立 EBS 卷用于 `/var/lib/postgresql/data` 与 WAL 归档。

### 1.2 Cloudflare 与直连分流策略

```mermaid
flowchart LR
    U["用户浏览器"] -->|Cloudflare 代理 + WAF| CF["Cloudflare Edge"]
    CF -->|web:3000| Caddy["Caddy (自动 HTTPS / HTTP3)"]
    CF -->|admin:3001 + IP白名单| Caddy
    U2["WebSocket / API 交易客户端"] -->|直连 AWS EIP (不走 Cloudflare)| Caddy
    Caddy -->|/api/*| API["api (多副本)"]
    Caddy -->|/connection/websocket| Cent["Centrifugo (Redis Broker)"]
    Engine["engine-worker / streams / market-data"] -->|固定 AWS EIP 直连交易所| EX["OKX / Binance / Bybit 等交易所"]
```

- **`web`（`app.alphalynx.ai`）与 `admin`（`admin.alphalynx.ai`）**：开启 Cloudflare 代理（橙云），利用其 DDoS 清洗与静态缓存，同时在 `admin` 开启 `ADMIN_IP_ALLOWLIST` 与强制 2FA。
- **`api` 交易控制面与所有交易所下行出口**：**不经过 Cloudflare**，直连 AWS EIP + Caddy/ALB，避免 Cloudflare 代理超时与额外的跨节点转发延迟，确保端到端事件延迟目标 `P95 < 500ms`。

---

## 2. 生产编排架构 (`deploy/docker-compose.prod.yml`)

[docker-compose.prod.yml](file:///d:/oooo/oodr/deploy/docker-compose.prod.yml) 使用多阶段构建的极简镜像（[Dockerfile.python](file:///d:/oooo/oodr/deploy/docker/Dockerfile.python)、[Dockerfile.next](file:///d:/oooo/oodr/deploy/docker/Dockerfile.next)）：

| 服务            | 副本/角色     | 说明                                                                                                                        |
| :-------------- | :------------ | :-------------------------------------------------------------------------------------------------------------------------- |
| `web` / `admin` | 各 1+ 副本    | Next.js 15 Standalone 极简镜像（端口 3000 / 3001）                                                                          |
| `api`           | `replicas: 2` | FastAPI 无状态主服务（端口 8000，含 `/healthz` `/readyz` `/metrics`）                                                       |
| `engine-worker` | `replicas: 2` | 策略执行核心与风控运行时（一致性哈希 + Redis 分布式锁）                                                                     |
| `market-data`   | 1 副本        | 公共行情去重 WebSocket 收集与 TimescaleDB 持久化                                                                            |
| `streams`       | `replicas: 2` | 交易所私有数据流（按 `account_id` 一致性哈希分片 + 60s REST 校对）                                                          |
| `pnl`           | 1 副本        | 实时未实现盈亏、强平距离计算（250ms 节流推送 + 每分钟权益快照）                                                             |
| `radar`         | 1 副本        | Lynx Radar L1 广扫 / L2 深扫、质量过滤与 0-100 因子评分                                                                     |
| `publisher`     | 1 副本        | 消费 Redis Streams 合并节流并推送至 Centrifugo                                                                              |
| `arq-worker`    | 1+ 副本       | 异步回测（Lynx Lab）、Optuna 优化与 Walk-Forward 任务执行                                                                   |
| `centrifugo`    | 1+ 副本       | WebSocket 推送网关（Redis Broker + 历史与断线恢复）                                                                         |
| `postgres`      | 1 实例        | PostgreSQL 16 + TimescaleDB，开启 `archive_mode=on` 写入 WAL 归档                                                           |
| `redis`         | 1 实例        | Redis 7（AOF + 密码认证 + 禁用危险管理指令）                                                                                |
| `caddy`         | 边缘网关      | 自动 HTTPS + 面向 Centrifugo `/connection/websocket` 零缓冲反代（[Caddyfile](file:///d:/oooo/oodr/deploy/caddy/Caddyfile)） |
| 观测告警栈      | 6 组件        | `prometheus` + `alertmanager` + `grafana` + `loki` + `promtail` + 3 个 Exporter                                             |

---

## 3. Ubuntu 22.04 / 24.04 一键部署与滚动更新

### 3.1 首次初始化

1. 初始化服务器环境（安装 Docker、Compose v2 与 UFW 防火墙，仅放行 22/80/443）：
   ```bash
   sudo bash deploy/deploy.sh bootstrap
   ```
2. 创建 `deploy/secrets/` 密钥文件（严禁提交至 Git）：
   - `postgres_admin_password.txt`、`postgres_app_password.txt`、`redis_password.txt`、`jwt_secret_key.txt`、`centrifugo_api_key.txt`、`centrifugo_hmac_secret.txt`、`vault_token.txt`、`key_fingerprint_pepper.txt`。
3. 配置环境变量并启动首版发布（自动执行 Alembic 数据库迁移与全链路健康检查）：
   ```bash
   IMAGE_TAG=v0.1.0 bash deploy/deploy.sh deploy v0.1.0
   ```

### 3.2 零停机滚动更新与一键回滚

- **滚动更新**：脚本先记录当前版本号至 `.deploy_state/previous_image_tag`，完成向后兼容的数据库迁移后，逐个服务以 `start-first` + `--no-deps` 拉起新副本并等待健康检查全部通过后再替换旧副本：
  ```bash
  bash deploy/deploy.sh deploy v0.1.1
  ```
- **一键回滚**：若新版本探针失败或观测异常，执行回滚立即切回上一稳定版本：
  ```bash
  bash deploy/deploy.sh rollback
  ```

---

## 4. 监控与告警体系

- **Grafana 生产全景面板**：自动加载 [alphalynx-prod.json](file:///d:/oooo/oodr/deploy/grafana/dashboards/alphalynx-prod.json)（通过 `ssh -L 3002:127.0.0.1:3002` 安全隧道访问），涵盖系统资源、API P50/P95/P99 与 5xx、机器人状态分布、订单延迟与失败率、交易所 API 错误率与限流、行情延迟、私有流连接/重连/对账差异、端到端推送 P50/P95/P99、Centrifugo 在线连接/频道、雷达因子延迟、AI 延迟/成本、队列积压。
- **Alertmanager 多渠道告警**：[alerts.yml](file:///d:/oooo/oodr/deploy/prometheus/alerts.yml) 与 [alertmanager.yml](file:///d:/oooo/oodr/deploy/alertmanager/alertmanager.yml) 将服务宕机、异常机器人突增、对账差异、交易所连续报错、行情中断 >30s、私有流大面积断开、E2E P95 >1s、雷达停更、磁盘/DB 容量及风控熔断同步推送至 **Telegram 运维群** 与 **运维邮箱**。

---

## 5. 数据库备份至 S3 与恢复演练

- **每日全量 + WAL 增量备份**（[pg_backup_s3.sh](file:///d:/oooo/oodr/deploy/backup/pg_backup_s3.sh)）：
  - 配置 S3 桶 `30` 天自动过期生命周期（`--sse aws:kms` 加密）。
  - Crontab 示例：
    ```cron
    0 2 * * * ALPHALYNX_BACKUP_S3_BUCKET=alphalynx-backups /opt/alphalynx/deploy/backup/pg_backup_s3.sh all
    */5 * * * * ALPHALYNX_BACKUP_S3_BUCKET=alphalynx-backups /opt/alphalynx/deploy/backup/pg_backup_s3.sh wal
    ```
- **自动化恢复演练**（[pg_restore_drill.sh](file:///d:/oooo/oodr/deploy/backup/pg_restore_drill.sh)）：
  - 每周自动下载最新全量备份至隔离临时容器，校验 SHA-256、恢复数据库、抽检核心表行数并记录实际 RTO，随后自动销毁演练容器。

---

## 6. Kubernetes Helm 扩容指南 (`deploy/helm/alphalynx`)

预留生产 Helm Chart 位于 [deploy/helm/alphalynx](file:///d:/oooo/oodr/deploy/helm/alphalynx/Chart.yaml)（包含 [values.yaml](file:///d:/oooo/oodr/deploy/helm/alphalynx/values.yaml)、[hpa.yaml](file:///d:/oooo/oodr/deploy/helm/alphalynx/templates/hpa.yaml)、[deployments.yaml](file:///d:/oooo/oodr/deploy/helm/alphalynx/templates/deployments.yaml)）：

- **`api` / `web` / `arq-worker`**：完全无状态，HPA 按 CPU 65–75% 自动扩缩（`3–16` 副本）。
- **`engine-worker` & `streams`**：扩容前基于一致性哈希与 Redis 分布式锁确保同一 `bot_id` / `account_id` 在任意时刻仅在一个 Pod 运行，扩容/缩容平滑迁移不丢消息、不重复下单。
- **`centrifugo`**：通过共同连接 Redis Cluster/Sentinel Broker 实现水平扩容。
- **NetworkPolicy**：显式禁止来自集群外部的任何直接访问进入 PostgreSQL 与 Redis Pod。
