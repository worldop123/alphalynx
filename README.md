# AlphaLynx · 灵犀

> **洞见先机，纪律执行 / See the Alpha. Trade with Discipline.**

非托管多租户定量与 AI 量化交易平台：集成多交易所行情/执行接入（OKX / Binance / Bybit 等）、事件驱动量化引擎、预交易硬风控网关（Lynx Shield）、本地轻量 PyTorch MoE 自适应推理、多源加密与宏观动荡新闻去重、全功能 MCP 自动化接口，以及完整的管理后台与 Prometheus + Grafana + Loki 可观测性体系。

- **在线体验入口**：[`https://alphalynx.aigoogle.xyz`](https://alphalynx.aigoogle.xyz)（支持内置 10,000 USDT 影子模拟盘一键体验，也可绑定交易所模拟盘/测试网 Key）
- **管理后台**：[`https://alphalynx-admin.aigoogle.xyz`](https://alphalynx-admin.aigoogle.xyz)
- **监控面板（Grafana）**：[`https://alphalynx-monitor.aigoogle.xyz`](https://alphalynx-monitor.aigoogle.xyz)

> 免责声明：本项目用于量化策略研究、仿真回测及技术交流。数字资产及衍生品交易具有高波动风险，所有策略与模型历史回测/模拟盘指标均不构成任何收益承诺。生产环境严禁绑定带提现权限的交易所 API Key。

---

## 核心特性

- **全自动托管（AI Autopilot）与防亏损自进化闭环**
  - `ai_autopilot_trader` 策略融合本地 CPU 可推理的 8 专家门控神经网络（`lightquant_v2_moe.pt`）与收盘增量在线适配，同时接收全球突发新闻动荡系数动态缩放仓位或暂停顺多。
  - 后台定时遍历多种风险模式（`conservative` / `steady` / `balanced` / `aggressive` / `ai_managed`）在模拟盘 K 线上运行仿真评测，候选模型需通过样本外扣费净收益 `> 0%`、夏普达标且不显著低于现网基线、最大回撤 `<= 15%` 等**防亏损闸门**后方能晋升替换权重。
- **全网加密 / 美股 / 宏观动荡去重新闻引擎**
  - 并发采集 Finnhub、Alpha Vantage、Polygon.io、CoinDesk、Cointelegraph、MarketWatch RSS 与 Alternative.me Fear & Greed，采用 URL 规范化、标题指纹与 Jaccard 语义相似度多级去重。
  - 去重后的动荡态势直接注入小灵 AI 对话、AI 智囊团决策和策略仓位风控。
- **Lynx Shield 预交易硬风控**
  - 策略无法绕过风控直接下单：所有意图均经过单笔风险上限、日亏损熔断、总回撤限制、胖手指偏离校验、反自成交与杠杆上限审核。
  - 交易所密钥采用 KMS 主密钥 + AES-256-GCM 信封加密存储，强制检测并拒绝具备提现（Withdraw）权限的凭证。
- **配套 MCP 自动化工具（`services/mcp`）**
  - 提供标准 Model Context Protocol (MCP) 服务端，支持通过 Claude Desktop、Cursor、Antigravity 等 AI 客户端全自动盯盘、查询新闻与雷达、启停托管机器人、下单撤单、运行回测及调整账户偏好设置。
- **简繁英三语与实时长连接**
  - 基于 Centrifugo WebSocket 的分频道增量推送（`public:*` / `radar:*` / `user:*` / `bot:*` / `admin:*`），支持序列号断档自动拉取快照恢复、Token 无感刷新以及中/繁/英三语持久化切换。

---

## 界面预览

### 用户控制台与落地页

| 官网落地页与实时雷达预览 | 资产与机器人总览 |
| :---: | :---: |
| ![落地页](./docs/screenshots/01_landing.png) | ![总览仪表盘](./docs/screenshots/02_dashboard.png) |

| 全市场机会雷达与热力图 | 一键 AI 全自动托管与 K 线预演 |
| :---: | :---: |
| ![机会雷达](./docs/screenshots/03_radar.png) | ![创建机器人向导](./docs/screenshots/04_bots_create.png) |

| 专业交易终端（K 线 / 盘口 / 逐笔） | 数据中心 2.0 与全球动荡去重情报流 |
| :---: | :---: |
| ![交易终端](./docs/screenshots/05_terminal.png) | ![数据中心](./docs/screenshots/06_datahub.png) |

| AI 智囊团与小灵对话 | 邀请返佣与真实可扫二维码 |
| :---: | :---: |
| ![AI 智囊团](./docs/screenshots/07_council.png) | ![邀请返佣](./docs/screenshots/08_referrals.png) |

### 运营管理后台与 Grafana 监控

| 管理后台总览仪表盘 | 模拟盘防亏损训练与新闻监控 |
| :---: | :---: |
| ![后台总览](./docs/screenshots/09_admin_overview.png) | ![运维与训练面板](./docs/screenshots/10_admin_ops.png) |

| 17 家 LLM 提供商配置与成本管理 | Grafana 生产全景监控面板 |
| :---: | :---: |
| ![AI 管理矩阵](./docs/screenshots/11_admin_ai.png) | ![Grafana 监控面板](./docs/screenshots/12_grafana_dashboard.png) |

---

## 系统架构与目录结构

```text
.
├── apps/
│   ├── web/              # Next.js 15 落地页与用户交易控制台
│   └── admin/            # Next.js 15 运营管理与风控审计后台
├── packages/
│   ├── sdk/              # 浏览器/Node TypeScript API 与 Centrifugo 实时客户端
│   └── ui/               # 共享设计令牌、TradingView K 线、ECharts 图表与国际化字典
├── services/
│   ├── shared/           # SQLAlchemy 模型、Alembic 迁移、配置、信封加密与日志中间件
│   ├── api/              # FastAPI REST 网关（用户、交易、回测、数据仓、AI、后台 RBAC）
│   ├── engine/           # 异步量化执行、风控网关、行情聚合、回测与 MoE 训练引擎
│   └── mcp/              # AlphaLynx MCP 自动化服务（供外部 AI 工具接入盯盘与操控）
├── deploy/               # Docker Compose、Centrifugo、Nginx、Prometheus、Grafana、Loki
├── scripts/              # 环境变量生成与账户初始化脚本
└── docs/                 # 部署指南、运维手册与项目截图
```

---

## 快速本地部署（Docker Compose）

### 1. 配置环境变量

```bash
cp .env.example .env
# 或使用脚本生成带随机 KMS / JWT / Centrifugo 密钥的 .env
python3 scripts/setup_local_prod_env.py
```

请按需在 `.env` 中填入数据库连接串、大模型 Key（如 DeepSeek / GLM / OpenAI 等）或行情数据源 Key；**不要在 `.env` 中填写交易所 API Key**（交易所模拟盘/测试网密钥通过前端「交易所账户 API」加密入库绑定）。

### 2. 启动基础服务与应用

```bash
docker compose -f deploy/docker-compose.dev.yml up -d --build
```

默认本地访问端口：

- Nginx 统一入口：`http://localhost:80`
- 用户控制台 (`apps/web`)：`http://localhost:3000`
- 管理后台 (`apps/admin`)：`http://localhost:3001`
- FastAPI 接口文档 (`services/api`)：`http://localhost:8000/docs`
- Centrifugo 实时网关：`http://localhost:8001`

### 3. 初始化数据库与默认测试账号（可选）

```bash
make migrate
# 通过环境变量指定初始管理员与体验账户（脚本内不包含硬编码密钥）
ALPHALYNX_SEED_ADMIN_EMAIL=admin@example.com \
ALPHALYNX_SEED_ADMIN_PASSWORD=your_strong_password \
python3 scripts/seed_accounts.py
```

---

## 接入 AI MCP 自动化工具（`services/mcp`）

`services/mcp` 提供了 21 个与用户面板一一对应的 MCP 工具，支持任意兼容 MCP 协议的 AI 工具直接调用。详细说明见 [services/mcp/README.md](./services/mcp/README.md)。

在 Claude Desktop / Cursor / Antigravity 的 `mcp_config.json` 中添加：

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

常用工具涵盖：
- **自动盯盘与情报**：`get_market_briefing`、`get_market_quotes`、`get_market_klines`、`get_orderbook`、`get_radar_opportunities`、`get_turbulence_news`
- **机器人与策略调度**：`launch_autopilot_bot`、`launch_shadow_demo_bot`、`control_bot`、`list_bots`、`get_bot_detail`
- **终端下单与风控**：`get_terminal_workspace`、`place_terminal_order`、`cancel_terminal_order`、`list_risk_events`
- **AI 分析、回测与设置**：`ask_xiaoling_ai`、`run_ai_council_analysis`、`submit_backtest`、`get_backtest_result`、`update_user_preferences`、`update_quiet_hours`、`list_notifications`

---

## 本地开发与测试

```bash
# 前端依赖安装、类型检查与单元测试
pnpm install
pnpm typecheck
pnpm test

# 后端检查与测试
make lint
make test
```

---

## 开源致谢（Acknowledgements）

本项目的构建离不开以下优秀的开源项目与社区生态：

- **后端与量化引擎**：[FastAPI](https://fastapi.tiangolo.com/)、[SQLAlchemy](https://www.sqlalchemy.org/)、[Alembic](https://alembic.sqlalchemy.org/)、[Pydantic](https://docs.pydantic.dev/)、[PyTorch](https://pytorch.org/)、[NumPy](https://numpy.org/)、[httpx](https://www.python-httpx.org/)、[arq](https://arq-docs.helpmanual.io/)、[pyotp](https://github.com/pyauth/pyotp)、[structlog](https://www.structlog.org/)
- **前端控制台与可视化**：[Next.js](https://nextjs.org/)、[React](https://react.dev/)、[Tailwind CSS](https://tailwindcss.com/)、[Zustand](https://zustand-demo.pmnd.rs/)、[TanStack Query](https://tanstack.com/query)、[TradingView lightweight-charts](https://github.com/tradingview/lightweight-charts)、[Apache ECharts](https://echarts.apache.org/)、[Lucide Icons](https://lucide.dev/)、[Framer Motion](https://www.framer.com/motion/)、[node-qrcode](https://github.com/soldair/node-qrcode)、[next-intl](https://next-intl.dev/)
- **AI 协议与实时基础设施**：[Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk)、[Centrifugo](https://centrifugal.dev/)、[PostgreSQL](https://www.postgresql.org/) & [TimescaleDB](https://www.timescale.com/)、[Redis](https://redis.io/)
- **监控与可观测性**：[Prometheus](https://prometheus.io/)、[Grafana](https://grafana.com/)、[Loki & Promtail](https://grafana.com/oss/loki/)、[Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/)

---

## License

本项目基于 [MIT License](./LICENSE) 开源。
