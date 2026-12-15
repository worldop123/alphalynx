# AlphaLynx · 灵犀 上线前检查清单（Go-Live Checklist）

> 本文档严格依据实测结果记录每项状态：`[x]` 表示已在本地/沙箱验证通过，`[ ]` 表示需在生产环境凭真实外部密钥/域名/72 小时窗口完成签字确认。

## 1. 端到端全流程验证（Playwright E2E）

- [x] **全链路 Playwright 浏览器 + 后端联调** (`services/api/tests/test_e2e_playwright_journey.py::test_e2e_full_user_journey_with_playwright`)
  - 实测结果：`PASSED`（覆盖邮箱验证码注册 + 三项协议勾选 -> TOTP 2FA 开启与二次登录 -> 绑定 OKX Demo & Binance Testnet -> 模拟盘界面丝带校验 -> 交易所手动下单 `<1s` 实时同步至控制台快照 -> 雷达一键建机器人 -> Lynx Lab 回测 -> 止损订单放行 + 日亏损 4% 触发 Lynx Shield 熔断拒单 -> 停止机器人 -> NOWPayments 沙箱支付 + IPN 验签升级 Pro）。
  - 联调期间发现并修复 2 项真实前端阻塞缺陷：
    1. `@alphalynx/sdk` (`packages/sdk/src/client.ts`) `fetch` 调用上下文绑定修复（解决 Chromium `Illegal invocation`）。
    2. `apps/web/next.config.ts` CSP `connect-src` 放行本地回环调试地址。

## 2. 故障注入与混沌测试（Fault Injection）

- [x] **7 大高危故障场景** (`services/engine/tests/test_fault_injection.py`, `7 passed in 4.38s`)
  - [x] 交易所断网：`AsyncCircuitBreaker` 指数退避重试恢复、持续故障跳闸 `OPEN`、冷却期后 `HALF_OPEN -> CLOSED` 自愈。
  - [x] WebSocket 断开：`PrivateStreamPoolManager` 自动重连计数递增、拉取 REST 全量快照补全断档、事件序列号 `seq` 单调递增。
  - [x] 下单超时防重单：`OrderManager.submit_idempotent` 在交易所已接单但响应超时后通过 `client_order_id` 反查，严格保证仅下单 1 次。
  - [x] Worker 进程被 kill：心跳过期分布式锁释放后备用 `BotWorkerManager` 自动接管、对账修复差异挂单并检出幽灵仓位。
  - [x] Redis 重启：`EventNormalizer` / `RedisEventBus` 短暂断连报错后在恢复瞬间无缝继续写流与快照，且 `seq` 不回退。
  - [x] 数据库短暂不可用：`OperationalError` 指数退避重试 3 次后成功落库恢复。
  - [x] DeepSeek 调用超时：`AiDecisionOrchestrator` 自动降级为纯规则决断，记录 `error` 审计流水并保持策略不中断。

## 3. 并发压力测试与单机容量评估

- [x] **全链路并发压测** (`scripts/stress_test.py`, 完整报告见 [stress-test-report.md](file:///d:/oooo/oodr/docs/stress-test-report.md))
  - 压测规模：`1000` 个模拟盘机器人 (`EmaTrendStrategy` + `ShadowPaperBroker`) + `500` 条私有流 (`EventNormalizer`) + `5000/5000` 个真实并发 `websockets` 连接。
  - 实测性能（5.224s 稳态窗口）：
    - 策略 K 线驱动 `81,000` 次，私有流标准化 `2,970` 帧，浏览器实收 `29,700` 条消息（吞吐 `5,685.22 msg/s`）。
    - 端到端推送延迟：**P50 = `1.462 ms`**，**P95 = `4.495 ms`**（远低于 `< 500 ms` SLA），**P99 = `8.818 ms`**，Max = `11.185 ms`。
    - 资源占用：基线 RSS `172.46 MiB` -> 峰值 RSS `2,592.53 MiB`（含同进程 5,000 个压测客户端协程）；16 逻辑核下进程平均 CPU `91.03%` / 峰值 `105.4%`。
  - 单机容量建议：推荐生产单节点规格 `8 vCPU / 16 GiB RAM`，单引擎分片安全承载约 `4,000` 个并发机器人；千级机器人建议按 `engine-worker x2 + streams x2 + publisher x1 + Centrifugo` 拆分部署。

## 4. OKX 模拟盘 & 币安测试网 72 小时连续稳定性测试

- [x] **脚本准备与本地干跑验证** (`scripts/soak_72h_stability.py --mode mock-smoke`, 报告见 [soak-smoke-report.md](file:///d:/oooo/oodr/docs/soak-smoke-report.md))
  - 干跑结果（2.059s）：提交 `10/10` 笔测试单（`100.0%` 成功）、撤单 `10` 笔、对账 `10` 次、对账差异 `0`、异常 `0`。
- [ ] **真实 72 小时测试网连续运行（PENDING：需配置外部测试网 Key 并连续运行 72 小时）**
  - 当前环境变量未配置 `OKX_DEMO_API_KEY / OKX_DEMO_API_SECRET / OKX_DEMO_PASSPHRASE` 与 `BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET`。
  - 启动命令：
    ```bash
    python scripts/soak_72h_stability.py --mode live-testnet --duration-hours 72 --cycle-interval-seconds 60 --json-out docs/soak_72h_report.json --md-out docs/soak-72h-report.md
    ```
  - 验收门槛：总下单成功率 `>= 99.5%`，对账自动修复后无未解决差异，无内存泄漏或未捕获进程崩溃。

## 5. 安全、部署与运维上线核验

- [x] **核心工程安全约束**：API Key 信封加密落库且仅 `engine` 解密；日志与异常脱敏；绑定强制拦截提现权限 Key；All Money/Price 使用 `Decimal` 与 UTC；PostgreSQL RLS 租户隔离（详见 [security.md](file:///d:/oooo/oodr/docs/security.md)）。
- [x] **生产编排、监控告警与应急手册**：已完成 `deploy/docker-compose.prod.yml`、`deploy/deploy.sh`、S3 + WAL 备份脚本及演练文档（详见 [deploy.md](file:///d:/oooo/oodr/docs/deploy.md)、[runbook.md](file:///d:/oooo/oodr/docs/runbook.md)）。
- [ ] **生产密钥与网络切流签收（部署窗口执行）**：
  - 生成并注入生产高熵 `ALPHALYNX_MASTER_KEY` / Vault KMS、JWT Secret、Centrifugo HMAC Secret、支付 Webhook Secret。
  - 绑定 AWS ap-northeast-1 / 新加坡弹性公网 IP（EIP），更新 `PLATFORM_EGRESS_IPS` 并在 Cloudflare 仅代理 `web`/`admin`（`api` 交易所出口直连）。
  - 验证生产 HTTPS 证书自动签发、Prometheus/Alertmanager Telegram 告警测试推送、以及全局紧急停止开关演练。
