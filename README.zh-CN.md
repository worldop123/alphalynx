<div align="center">

# AlphaLynx · 灵犀

**洞见先机，纪律执行**

[English](./README.md) | **简体中文**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](./pyproject.toml)
[![Node.js 22+](https://img.shields.io/badge/Node.js-22%2B-339933.svg)](./package.json)
[![MCP Server](https://img.shields.io/badge/MCP_Tools-25-6B4FBB.svg)](./services/mcp/README.zh-CN.md)

</div>

AlphaLynx 是一套非托管、多租户的定量与 AI 量化交易平台，面向策略研究、模拟盘仿真验证以及受严格风控约束的自动化执行。平台集成多交易所行情与交易接入（OKX、Binance、Bybit 等）、事件驱动策略执行引擎、确定性预交易硬风控网关（**Lynx Shield**）、CPU 可推理的轻量 PyTorch 混合专家网络（MoE）、全网多源加密/宏观动荡去重新闻引擎、25 个完整接口的 **Model Context Protocol (MCP)** AI 自动化服务端，以及完备的运营管理后台与可观测性套件。

- **在线用户控制台**：[`https://alphalynx.aigoogle.xyz`](https://alphalynx.aigoogle.xyz) *(内置 10,000 USDT 影子模拟盘一键试跑，也支持绑定交易所模拟盘或测试网 API Key)*
- **运营管理后台**：[`https://alphalynx-admin.aigoogle.xyz`](https://alphalynx-admin.aigoogle.xyz)
- **Grafana 监控大盘**：[`https://alphalynx-monitor.aigoogle.xyz`](https://alphalynx-monitor.aigoogle.xyz)

> [!WARNING]
> **风险与安全声明**：本项目面向定量研究、策略回测与交易基础设施工程实践。数字资产与衍生品市场具有极高波动性，任何历史回测、影子仿真或模型评估指标均不构成未来收益承诺。**严禁在任何环境中绑定具备提现（Withdraw）权限的交易所 API Key。**

---

## 目录

- [核心特性与工程亮点](#核心特性与工程亮点)
- [界面实景展示](#界面实景展示)
- [系统架构与目录结构](#系统架构与目录结构)
- [快速本地部署（Docker Compose）](#快速本地部署docker-compose)
- [接入 AI MCP 自动化工具（services/mcp）](#接入-ai-mcp-自动化工具servicesmcp)
- [开发检查与单元测试](#开发检查与单元测试)
- [生产部署与运维文档](#生产部署与运维文档)
- [参与贡献](#参与贡献)
- [开源致谢](#开源致谢)
- [开源协议](#开源协议)

---

## 核心特性与工程亮点

### 1. 非托管多租户隔离与信封加密
- **信封加密体系 (`services/shared/src/alphalynx_shared/crypto`)**：每条交易所凭证独立生成 AES-256-GCM 数据密钥（DEK），并由带版本号的 KMS 主密钥（KEK，支持 `env`、`local_file` 或 HashiCorp Vault）加密封装；支持多版本密钥环无缝轮换与 HMAC 指纹查重（`ALPHALYNX_KEY_FINGERPRINT_PEPPER`）。
- **提现权限强校验**：绑定与校验交易所凭证时主动检查接口权限，直接拒绝带有提现权限的 API Key。
- **PostgreSQL 行级安全隔离 (`services/shared/src/alphalynx_shared/db/rls.py`)**：API 与引擎运行时默认使用非超级用户 `alphalynx_app` 连接数据库，在数据库内核层面强制执行多租户行级隔离。

### 2. Lynx Shield 预交易硬风控网关
- 无论策略机器人还是专业终端手动下单，均无法绕过风控层直接向交易所发单。
- 每笔下单意图必须通过确定性规则核验：单笔风险占比上限、当日累计亏损熔断、总净值回撤停机线、胖手指价差偏离检查、防自成交校验以及最大杠杆限制。
- 所有风控拦截、告警与熔断记录均落盘留痕，用户端与管理端均可实时审计。

### 3. 全自动托管（AI Autopilot）与防亏损晋升闸门
- **`ai_autopilot_trader`**：内置可在普通 CPU 上高效推理的 8 专家门控神经网络（`lightquant_v2_moe.pt`）与收盘增量在线适配机制，同时实时读取全球新闻动荡风控系数，在极端宏观事件发生时自动缩仓或暂停顺势开多。
- **防亏损模拟仿真与权重晋升**：后台周期性遍历五档风险模式（`conservative` / `steady` / `balanced` / `aggressive` / `ai_managed`）在模拟盘 K 线上执行仿真测试。候选权重必须同时满足样本外扣费净收益为正（`> 0%`）、夏普比率达标且不显著劣化、最大回撤 `<= 15%` 等**防亏损晋升闸门**后，才会替换现网推理权重。

### 4. 全球加密 / 美股 / 宏观动荡去重新闻引擎
- 并发采编 **Finnhub**、**Alpha Vantage**、**Polygon.io**、**CoinDesk**、**Cointelegraph**、**MarketWatch RSS** 与 **Alternative.me Fear & Greed** 指数。
- 通过 URL 规范化、标题指纹提取以及 Jaccard 语义相似度多级过滤去除跨渠道重复新闻。
- 去重后的动荡舆情摘要与风控乘数直接注入 **小灵 AI 助手**、**AI 多专家智囊团** 以及自动托管仓位风控。

### 5. 稳定实时推送网关与简繁英三语控制台
- **Centrifugo WebSocket 增量总线**：按频道粒度推送（`public:*` / `radar:*` / `user:*` / `bot:*` / `admin:*`），在 `@alphalynx/sdk` 中内建序列号断档自动拉取快照恢复、合理重连退避与单并发 JWT 无感续期。
- **真三语切换（`简体中文` / `English` / `繁體中文`）**：完整菜单与界面文案实时切换，持久化至本地并通过 `PATCH /api/v1/users/me/preferences` 同步后端偏好。
- **真实可扫描二维码**：通过 `node-qrcode` 在客户端真实生成邀请返佣二维码与认证器 `otpauth://` TOTP 二维码。
- **Lynx Lab 回测与 DataHub 2.0**：支持异步事件驱动回测（`POST /api/v1/backtests`）输出净值曲线与逐笔明细，结合全市场异动雷达、数据中心 2.0 与跟单金库。

### 6. 运营管理后台与全链路可观测性
- **管理后台 (`apps/admin`)**：具备 RBAC 权限控制，支持服务器节点遥测、模拟盘训练队列监测、新闻源状态检查、全局风控干预、订阅计费管理及 **17 家 LLM 提供商**路由配置。未绑定 TOTP 的管理员账号可直接使用邮箱 + 密码登录解锁，绑定 TOTP 后则走 `/api/admin/v1/2fa/unlock` 真实验证。
- **全套观测基础设施**：`deploy/` 下开箱集成 **Prometheus**、**Grafana**、**Loki + Promtail** 与 **Alertmanager**。

---

## 界面实景展示

### 官网落地页与用户交易控制台

| 官网落地页与实时雷达预览 | 资产与机器人总览仪表盘 |
| :---: | :---: |
| ![官网落地页](./docs/screenshots/01_landing.png) | ![总览仪表盘](./docs/screenshots/02_dashboard.png) |

| 全市场机会雷达与热力图 | 一键 AI 全自动托管与 K 线预演 |
| :---: | :---: |
| ![机会雷达](./docs/screenshots/03_radar.png) | ![创建机器人向导](./docs/screenshots/04_bots_create.png) |

| 专业交易终端（K 线 / 盘口 / 逐笔） | 数据中心 2.0 与动荡去重情报流 |
| :---: | :---: |
| ![专业终端](./docs/screenshots/05_terminal.png) | ![数据中心](./docs/screenshots/06_datahub.png) |

| AI 多专家智囊团与小灵对话 | 邀请返佣与真实可扫二维码 |
| :---: | :---: |
| ![AI 智囊团](./docs/screenshots/07_council.png) | ![邀请返佣](./docs/screenshots/08_referrals.png) |

### 运营管理后台与 Grafana 监控

| 管理后台总览仪表盘 | 模拟盘防亏损训练与新闻监控 |
| :---: | :---: |
| ![管理后台总览](./docs/screenshots/09_admin_overview.png) | ![运维与训练面板](./docs/screenshots/10_admin_ops.png) |

| 17 家 LLM 提供商配置与成本管理 | Grafana 生产全景监控面板 |
| :---: | :---: |
| ![AI 提供商矩阵](./docs/screenshots/11_admin_ai.png) | ![Grafana 监控面板](./docs/screenshots/12_grafana_dashboard.png) |

---

## 系统架构与目录结构

```mermaid
flowchart LR
    Clients["Web / Admin / MCP Agent 客户端"] --> Edge["Nginx / Caddy 网关"]
    Edge --> API["FastAPI 网关 (services/api)"]
    Edge --> WS["Centrifugo WebSocket (WS)"]
    API --> PG["PostgreSQL 16 + TimescaleDB (RLS)"]
    API --> Redis["Redis 7 + Streams"]
    Engine["策略 / 风控 / 行情引擎 (services/engine)"] <--> Redis
    Engine --> PG
    Engine --> Exchanges["CCXT / 交易所 WS 与 REST"]
    Engine --> News["Finnhub / Polygon / RSS / Fear&Greed"]
    Engine --> WS
    API -.指标/日志.-> Obs["Prometheus + Grafana + Loki"]
    Engine -.指标/日志.-> Obs
```

```text
.
├── apps/
│   ├── web/              # Next.js 15 官网落地页与用户交易控制台
│   └── admin/            # Next.js 15 运营管理、风控审计与 AI 配置后台
├── packages/
│   ├── sdk/              # 共享 TypeScript REST 客户端（无感刷新 Token）与 Centrifugo 封装
│   └── ui/               # 设计令牌、TradingView Lightweight Charts、ECharts 与多语言工具
├── services/
│   ├── shared/           # SQLAlchemy 2 模型、Alembic 迁移、PostgreSQL RLS、KMS/AES-GCM 加密
│   ├── api/              # FastAPI REST 网关（鉴权、交易终端、回测、数据仓、AI、后台 RBAC）
│   ├── engine/           # 异步策略执行、Lynx Shield 硬风控、行情流聚合、MoE 与回测引擎
│   └── mcp/              # AlphaLynx MCP 自动化服务（通过 stdio / streamable-http 暴露 25 个工具）
├── deploy/               # Docker Compose（开发/生产）、Centrifugo、Nginx、Caddy、Prometheus、Grafana、Loki、Helm
├── scripts/              # 环境生成、主密钥轮换、账户初始化、MoE 训练与长稳压测脚本
└── docs/                 # 部署指南、运维手册、安全与 RLS 架构说明及项目截图
```

---

## 快速本地部署（Docker Compose）

### 环境准备
- **Docker** 与 **Docker Compose v2**
- **Node.js `>= 22.0.0`** 与 **pnpm `>= 10.0.0`**（工作区使用 `pnpm@11.9.0`）
- **Python `>= 3.12`** 与 **`uv`**

### 1. 生成环境变量配置

```bash
cp .env.example .env
# 或使用初始化脚本生成带随机 KMS / JWT / Centrifugo 密钥的 .env：
python3 scripts/setup_local_prod_env.py
```

按需在 `.env` 中填入大模型 Key（如 `ALPHALYNX_DEEPSEEK_API_KEY` 等）及行情/新闻 API Key。**请勿在 `.env` 中配置交易所 API Key**——所有交易所模拟盘或测试网凭证均通过前端「交易所账户 API」经由 KMS 信封加密后安全入库。

### 2. 启动本地完整容器栈

```bash
docker compose -f deploy/docker-compose.dev.yml up -d --build
# 或使用 Makefile 快捷命令：
make dev
```

默认本地访问端口：
- **Nginx 统一入口**：`http://localhost:80`
- **用户控制台 (`apps/web`)**：`http://localhost:3000`
- **管理后台 (`apps/admin`)**：`http://localhost:3001`
- **FastAPI 接口文档 (`services/api`)**：`http://localhost:8000/docs`
- **Centrifugo 实时网关**：`http://localhost:8001`

### 3. 执行数据库迁移与可选初始化数据

```bash
# 执行 Alembic 表结构迁移与 PostgreSQL RLS 策略
make migrate

# 导入 DataHub 2.0 冷启动历史行情数据包（可选）
make seed-datahub

# 可选：通过环境变量初始化管理员与体验账号（脚本中无任何硬编码密码）
ALPHALYNX_SEED_ADMIN_EMAIL=admin@example.com \
ALPHALYNX_SEED_ADMIN_PASSWORD=your_strong_password \
python3 scripts/seed_accounts.py
```

---

## 接入 AI MCP 自动化工具（`services/mcp`）

`services/mcp` 提供了基于 FastMCP 实现的官方 Python MCP 服务端（`alphalynx-mcp`，支持 `stdio` 与 `streamable-http`），把用户端核心操盘、盯盘与设置能力封装为 **25 个标准 MCP 工具**，可直接接入 Claude Desktop、Cursor、Antigravity 或自研 Agent。详细参数说明见 [services/mcp/README.zh-CN.md](./services/mcp/README.zh-CN.md)（[English](./services/mcp/README.md)）。

### 客户端配置示例（`mcp_config.json`）

```json
{
  "mcpServers": {
    "alphalynx": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/path/to/alphalynx",
        "--package",
        "alphalynx-mcp",
        "alphalynx-mcp"
      ],
      "env": {
        "ALPHALYNX_API_URL": "https://alphalynx-api.aigoogle.xyz",
        "ALPHALYNX_EMAIL": "your-account@example.com",
        "ALPHALYNX_PASSWORD": "your-password"
      }
    }
  }
}
```

### 全部 25 个 MCP 工具清单

| 分类 | 工具名称 | 功能说明 |
| :--- | :--- | :--- |
| **自动盯盘与情报** | `get_market_briefing` | 并发拉取实时报价、雷达机会、动荡去重新闻与我的活跃机器人 |
| | `get_market_quotes` | 获取多交易所实时行情报价、24 小时涨跌幅与资金费率 |
| | `get_market_klines` | 获取指定交易所、交易对和周期的实时 K 线 OHLCV 数据 |
| | `get_orderbook` | 读取指定交易对的 L2 买卖盘口深度 |
| | `get_radar_opportunities` | 扫描 Lynx Radar 全市场量化套利与趋势机会 |
| | `get_turbulence_news` | 获取全网多源去重加密/美股/宏观动荡新闻及 AI 风控缩放系数 |
| **机器人与策略托管** | `list_bots` | 列出当前账户名下全部交易机器人 |
| | `get_bot_detail` | 查询单个机器人的运行状态、参数配置、净值与执行明细 |
| | `launch_autopilot_bot` | 一键启动 AI Autopilot 全自动托管（支持 `conservative`..`ai_managed` 五档） |
| | `launch_shadow_demo_bot` | 一键创建并启动 10,000 USDT 真实行情影子模拟盘机器人 |
| | `control_bot` | 对指定机器人执行 `start` / `pause` / `stop` 控制 |
| | `list_strategies_and_modes` | 获取平台全量策略模板与各交易模式风控档位说明 |
| **交易终端与风控** | `get_terminal_workspace` | 查看持仓、当前委托、可用余额与含手续费保本价 |
| | `place_terminal_order` | 经过 Lynx Shield 硬风控提交 `market` / `limit` / `conditional` 订单 |
| | `cancel_terminal_order` | 撤回交易终端中的活跃手动挂单 |
| | `list_risk_events` | 查阅近期 Lynx Shield 风控审查拦截与熔断告警记录 |
| **AI 分析与策略回测** | `ask_xiaoling_ai` | 携带实时行情、持仓与动荡新闻上下文咨询「小灵」AI 助手 |
| | `run_ai_council_analysis` | 触发 AI 多专家智囊团对目标交易对进行行情结构与风险会诊 |
| | `submit_backtest` | 在 Lynx Lab 提交异步事件驱动策略回测任务 |
| | `get_backtest_result` | 轮询回测任务状态、核心指标、净值曲线与逐笔成交清单 |
| **账户与系统偏好** | `get_user_profile` | 获取当前用户资料、角色、会员等级、语言、时区与 2FA 状态 |
| | `list_exchange_accounts` | 列出已绑定交易所账户（密钥严格脱敏，永不暴露明文） |
| | `update_user_preferences` | 切换界面语言（`zh-CN` / `en` / `zh-TW`）、时区与每日 AI 早报开关 |
| | `update_quiet_hours` | 设置通知免打扰时段（触发硬风控熔断通知始终强制送达） |
| | `list_notifications` | 读取近期系统告警通知，支持一键标记全部已读 |

---

## 开发检查与单元测试

项目根目录下可直接运行 `pnpm` 与 `Makefile` 定义的检查任务：

```bash
# 前端依赖安装、类型检查、Lint 与单元测试
pnpm install
pnpm typecheck
pnpm test
pnpm lint

# 后端 Python 代码规范、严格 mypy 类型检查与 pytest 测试
make lint
make typecheck
make test
```

> 提示：执行后端 Python 测试前请确保使用 `uv sync` 同步工作区依赖（`alphalynx-shared`、`alphalynx-api`、`alphalynx-engine`、`alphalynx-mcp`）。

---

## 生产部署与运维文档

`deploy/` 目录包含了生产级多副本编排文件（`deploy/docker-compose.prod.yml`）、Nginx / Caddy 反向代理配置、Vault 密钥初始化与 Helm 模板；更多运维细节可参考 `docs/` 目录：

- [生产部署指南](./docs/deploy.md)
- [日常运维手册](./docs/runbook.md)
- [安全架构设计](./docs/security.md) & [PostgreSQL RLS 隔离设计](./docs/security_and_rls.md)
- [交易所适配器说明](./docs/exchanges.md)
- [上线前核对清单](./docs/go-live-checklist.md)

---

## 参与贡献

欢迎提交 Issue 与 Pull Request！发起 PR 前请阅读 [CONTRIBUTING.md](./CONTRIBUTING.md)。严禁向仓库提交 `.env` 文件、个人 API Key 或交易所密钥凭证。

---

## 开源致谢

本项目的工程实现离不开以下优秀的开源项目与社区生态：

- **后端与量化引擎**：[FastAPI](https://fastapi.tiangolo.com/)、[SQLAlchemy](https://www.sqlalchemy.org/)、[Alembic](https://alembic.sqlalchemy.org/)、[Pydantic](https://docs.pydantic.dev/)、[PyTorch](https://pytorch.org/)、[NumPy](https://numpy.org/)、[httpx](https://www.python-httpx.org/)、[arq](https://arq-docs.helpmanual.io/)、[pyotp](https://github.com/pyauth/pyotp)、[structlog](https://www.structlog.org/)
- **前端控制台与可视化**：[Next.js](https://nextjs.org/)、[React](https://react.dev/)、[Tailwind CSS](https://tailwindcss.com/)、[Zustand](https://zustand-demo.pmnd.rs/)、[TanStack Query](https://tanstack.com/query)、[TradingView lightweight-charts](https://github.com/tradingview/lightweight-charts)、[Apache ECharts](https://echarts.apache.org/)、[Lucide Icons](https://lucide.dev/)、[Framer Motion](https://www.framer.com/motion/)、[node-qrcode](https://github.com/soldair/node-qrcode)、[next-intl](https://next-intl.dev/)
- **AI 协议与实时基础设施**：[Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk)、[Centrifugo](https://centrifugal.dev/)、[PostgreSQL](https://www.postgresql.org/) & [TimescaleDB](https://www.timescale.com/)、[Redis](https://redis.io/)
- **监控与可观测性**：[Prometheus](https://prometheus.io/)、[Grafana](https://grafana.com/)、[Loki & Promtail](https://grafana.com/oss/loki/)、[Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/)

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
