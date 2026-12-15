<div align="center">

# AlphaLynx · 灵犀

**See the Alpha. Trade with Discipline.**

**English** | [简体中文](./README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](./pyproject.toml)
[![Node.js 22+](https://img.shields.io/badge/Node.js-22%2B-339933.svg)](./package.json)
[![MCP Server](https://img.shields.io/badge/MCP_Tools-25-6B4FBB.svg)](./services/mcp/README.md)

</div>

AlphaLynx is a non-custodial, multi-tenant quantitative and AI-assisted trading platform built for research, paper validation, and disciplined automated execution. It combines multi-exchange market ingestion and order routing (OKX, Binance, Bybit, etc.), an event-driven strategy engine, a deterministic pre-trade risk gateway (**Lynx Shield**), CPU-friendly PyTorch Mixture-of-Experts (MoE) adaptive execution, multi-source deduplicated turbulence news filtering, a 25-tool **Model Context Protocol (MCP)** automation server, and a full operations & observability stack.

- **Live User Console**: [`https://alphalynx.aigoogle.xyz`](https://alphalynx.aigoogle.xyz) *(includes an instant 10,000 USDT shadow paper-trading mode as well as exchange testnet/API binding)*
- **Admin & Ops Console**: [`https://alphalynx-admin.aigoogle.xyz`](https://alphalynx-admin.aigoogle.xyz)
- **Grafana Monitoring**: [`https://alphalynx-monitor.aigoogle.xyz`](https://alphalynx-monitor.aigoogle.xyz)

> [!WARNING]
> **Risk & Security Disclaimer**: AlphaLynx is intended for quantitative strategy research, backtesting, and algorithmic trading infrastructure development. Cryptocurrency and derivatives markets carry substantial risk of loss. Historical backtests, shadow simulations, and model evaluation metrics do not guarantee future performance. **Never bind exchange API keys with withdrawal (`Withdraw`) permissions.**

---

## Table of Contents

- [Core Capabilities](#core-capabilities)
- [Interface Walkthrough](#interface-walkthrough)
- [System Architecture & Directory Layout](#system-architecture--directory-layout)
- [Quick Start (Local Development)](#quick-start-local-development)
- [MCP Automation Server (`services/mcp`)](#mcp-automation-server-servicesmcp)
- [Testing, Linting & Quality Checks](#testing-linting--quality-checks)
- [Production Deployment & Operations Docs](#production-deployment--operations-docs)
- [Contributing](#contributing)
- [Acknowledgements](#acknowledgements)
- [License](#license)

---

## Core Capabilities

### 1. Non-Custodial Tenant Isolation & Envelope Encryption
- **Envelope Encryption (`services/shared/src/alphalynx_shared/crypto`)**: User exchange credentials are encrypted with per-record Data Encryption Keys (AES-256-GCM DEK) wrapped by a versioned KMS Master Key (KEK via `env`, `local_file`, or HashiCorp Vault) with key-rotation keyring support and HMAC fingerprint deduplication (`ALPHALYNX_KEY_FINGERPRINT_PEPPER`).
- **Withdrawal Permission Guard**: Exchange key validation explicitly inspects API permissions and rejects keys with withdrawal capabilities enabled.
- **PostgreSQL Row-Level Security (`services/shared/src/alphalynx_shared/db/rls.py`)**: Runtime queries connect via the non-superuser role `alphalynx_app` so database-level tenant isolation stays enforced independently of application code.

### 2. Lynx Shield Pre-Trade Hard Risk Gateway
- Strategies and manual terminal orders cannot bypass pre-trade verification.
- Every order intent passes deterministic checks for per-trade risk limits, daily loss circuit breakers, maximum cumulative drawdown bounds, fat-finger price deviation checks, self-trade prevention, and maximum leverage caps.
- Full risk audit events are persisted and queryable from both the User Console and the Admin Risk panel.

### 3. Hands-Free AI Autopilot & Loss-Averse Self-Evaluation Loop
- **`ai_autopilot_trader`**: Integrates an 8-expert gated PyTorch Mixture-of-Experts network (`lightquant_v2_moe.pt`) suitable for CPU inference, combined with live news turbulence scaling factors that dynamically reduce exposure or halt aggressive long bias during macro shocks.
- **Shadow Validation & Promotion Gates**: Background evaluation loops test across five risk profiles (`conservative`, `steady`, `balanced`, `aggressive`, `ai_managed`) on simulated market bars. Candidate weights are promoted only if out-of-sample evaluation clears strict anti-loss gates (positive net return after fees, Sharpe ratio check without severe degradation vs. baseline, and maximum drawdown `<= 15%`).

### 4. Global Crypto, Equity & Macro Turbulence News Engine
- Concurrently aggregates headlines and sentiment from **Finnhub**, **Alpha Vantage**, **Polygon.io**, **CoinDesk**, **Cointelegraph**, **MarketWatch RSS**, and **Alternative.me Fear & Greed**.
- Applies multi-stage deduplication via URL canonicalization, title fingerprinting, and Jaccard semantic similarity filtering.
- Deduplicated turbulence briefs and computed risk multipliers directly inform position sizing, **XiaoLing AI Copilot**, and the multi-agent **AI Council**.

### 5. Real-Time Delta Streaming & Trilingual Console
- **Centrifugo WebSocket Bus**: Scoped channels (`public:*`, `radar:*`, `user:*`, `bot:*`, `admin:*`) with sequence tracking, automatic snapshot recovery on sequence gaps, configurable reconnect backoff, and single-flight JWT silent refresh in `@alphalynx/sdk`.
- **Trilingual UI (`en` / `zh-CN` / `zh-TW`)**: Instant UI language switching persisted in `localStorage` and synchronized to user preferences via `PATCH /api/v1/users/me/preferences`.
- **Verifiable QR Generation**: Client-side PNG QR generation via `node-qrcode` for referral invite links and authenticator `otpauth://` TOTP provisioning.
- **Lynx Lab & DataHub 2.0**: Event-driven historical backtesting (`POST /api/v1/backtests`) with equity curves and trade logs, plus market snapshots, opportunity radar, and copy-trade vaults.

### 6. Operations Console & Full-Stack Observability
- **Admin Console (`apps/admin`)**: RBAC-protected platform operations covering node telemetry, demo/training pipelines, news feed health, risk overrides, billing/subscriptions, and configuration matrices for 17 LLM providers. Supports standard email+password login directly when TOTP is not bound, and backend `/api/admin/v1/2fa/unlock` verification when TOTP is enabled.
- **Observability Stack**: Pre-wired **Prometheus**, **Grafana**, **Loki + Promtail**, and **Alertmanager** under `deploy/`.

---

## Interface Walkthrough

### Landing Page & User Console

| Landing Page & Live Radar Preview | Portfolio & Bot Dashboard |
| :---: | :---: |
| ![Landing Page](./docs/screenshots/01_landing.png) | ![Dashboard](./docs/screenshots/02_dashboard.png) |

| Market Opportunity Radar & Heatmap | 1-Click AI Autopilot & Kline Preview |
| :---: | :---: |
| ![Opportunity Radar](./docs/screenshots/03_radar.png) | ![Bot Creation Wizard](./docs/screenshots/04_bots_create.png) |

| Pro Terminal (Chart / Orderbook / Trades) | DataHub 2.0 & Deduplicated Turbulence Feed |
| :---: | :---: |
| ![Trading Terminal](./docs/screenshots/05_terminal.png) | ![DataHub](./docs/screenshots/06_datahub.png) |

| AI Council & XiaoLing Copilot | Referrals & Scannable QR Code |
| :---: | :---: |
| ![AI Council](./docs/screenshots/07_council.png) | ![Referrals](./docs/screenshots/08_referrals.png) |

### Admin Operations & Grafana Monitoring

| Admin Operations Overview | Shadow Training & Turbulence Monitor |
| :---: | :---: |
| ![Admin Overview](./docs/screenshots/09_admin_overview.png) | ![Admin Ops](./docs/screenshots/10_admin_ops.png) |

| 17-Provider LLM & Cost Matrix | Grafana Production Overview |
| :---: | :---: |
| ![Admin AI Config](./docs/screenshots/11_admin_ai.png) | ![Grafana Dashboard](./docs/screenshots/12_grafana_dashboard.png) |

---

## System Architecture & Directory Layout

```mermaid
flowchart LR
    Clients["Web / Admin / MCP Agents"] --> Edge["Nginx / Caddy Edge"]
    Edge --> API["FastAPI Gateway (services/api)"]
    Edge --> WS["Centrifugo WebSocket (WS)"]
    API --> PG["PostgreSQL 16 + TimescaleDB (RLS)"]
    API --> Redis["Redis 7 + Streams"]
    Engine["Strategy, Risk & Market Engine (services/engine)"] <--> Redis
    Engine --> PG
    Engine --> Exchanges["CCXT / Exchange WS & REST"]
    Engine --> News["Finnhub / Polygon / RSS / Fear&Greed"]
    Engine --> WS
    API -.metrics/logs.-> Obs["Prometheus + Grafana + Loki"]
    Engine -.metrics/logs.-> Obs
```

```text
.
├── apps/
│   ├── web/              # Next.js 15 public landing page and user trading console
│   └── admin/            # Next.js 15 platform operations, risk, and AI provider console
├── packages/
│   ├── sdk/              # Shared TypeScript REST client (auto-refresh) and Centrifugo realtime wrapper
│   └── ui/               # Design tokens, TradingView Lightweight Charts, ECharts, and i18n helpers
├── services/
│   ├── shared/           # SQLAlchemy 2 models, Alembic migrations, PostgreSQL RLS, KMS/AES-GCM crypto
│   ├── api/              # FastAPI REST endpoints (auth, trading, backtests, datahub, AI, admin RBAC)
│   ├── engine/           # Async strategy runner, Lynx Shield risk gate, market streams, MoE & backtester
│   └── mcp/              # AlphaLynx MCP server exposing 25 tools over stdio / streamable-http
├── deploy/               # Docker Compose (dev & prod), Centrifugo, Nginx, Caddy, Prometheus, Grafana, Loki, Helm
├── scripts/              # Env setup, KMS key rotation, account seeding, training & soak test utilities
└── docs/                 # Deployment runbooks, security/RLS guides, exchange notes & screenshots
```

---

## Quick Start (Local Development)

### Prerequisites
- **Docker** & **Docker Compose v2**
- **Node.js `>= 22.0.0`** & **pnpm `>= 10.0.0`** (workspace uses `pnpm@11.9.0`)
- **Python `>= 3.12`** & **`uv`**

### 1. Generate Environment Configuration

```bash
cp .env.example .env
# Or generate a randomized local .env with KMS / JWT / Centrifugo secrets:
python3 scripts/setup_local_prod_env.py
```

Review `.env` and add optional LLM keys (`ALPHALYNX_DEEPSEEK_API_KEY`, etc.) or market/news API keys as needed. Leave exchange API keys out of `.env` — bind exchange testnet or paper accounts via the Web UI so they are stored with KMS envelope encryption.

### 2. Start the Local Stack

```bash
docker compose -f deploy/docker-compose.dev.yml up -d --build
# Or using the Makefile shortcut:
make dev
```

Default local service ports:
- **Nginx Gateway**: `http://localhost:80`
- **User Console (`apps/web`)**: `http://localhost:3000`
- **Admin Console (`apps/admin`)**: `http://localhost:3001`
- **FastAPI OpenAPI Docs (`services/api`)**: `http://localhost:8000/docs`
- **Centrifugo Realtime Gateway**: `http://localhost:8001`

### 3. Run Database Migrations & Optional Seed Data

```bash
# Apply Alembic migrations and PostgreSQL RLS policies
make migrate

# Seed cold-start market and reference packs for DataHub 2.0 (optional)
make seed-datahub

# Optionally bootstrap an initial admin/demo account via environment variables
# (No hardcoded credentials exist in repository scripts)
ALPHALYNX_SEED_ADMIN_EMAIL=admin@example.com \
ALPHALYNX_SEED_ADMIN_PASSWORD=replace_with_strong_password \
python3 scripts/seed_accounts.py
```

---

## MCP Automation Server (`services/mcp`)

`services/mcp` provides an official Python MCP server (`alphalynx-mcp`) wrapping all user-panel actions via FastMCP (`stdio` or `streamable-http`), enabling Claude Desktop, Cursor, Antigravity, or custom agent pipelines to monitor markets, audit risk, place terminal orders, and control bots programmatically. Full configuration details live in [services/mcp/README.md](./services/mcp/README.md) ([中文版](./services/mcp/README.zh-CN.md)).

### Client Configuration (`mcp_config.json`)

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

### Complete Tool Reference (25 Tools)

| Category | Tool Name | Purpose |
| :--- | :--- | :--- |
| **Market Watch & Intelligence** | `get_market_briefing` | Concurrent snapshot of quotes, radar opportunities, deduplicated news & user bots |
| | `get_market_quotes` | Real-time multi-exchange ticker quotes, 24h changes, and funding rates |
| | `get_market_klines` | OHLCV candlestick bars for a given exchange, symbol, and timeframe |
| | `get_orderbook` | Live L2 bid/ask order book depth |
| | `get_radar_opportunities` | Quantitative opportunities from Lynx Radar |
| | `get_turbulence_news` | Deduplicated global crypto/equity/macro news + AI risk scaling multiplier |
| **Bots & Strategies** | `list_bots` | List all bots owned by the authenticated user |
| | `get_bot_detail` | Detailed status, config, equity, and execution logs for a bot |
| | `launch_autopilot_bot` | Launch AI Autopilot with `conservative`..`ai_managed` risk profiles |
| | `launch_shadow_demo_bot` | Start an instant 10,000 USDT shadow paper-trading bot |
| | `control_bot` | Execute `start`, `pause`, or `stop` on an existing bot |
| | `list_strategies_and_modes` | Fetch available strategy templates and platform trading mode risk profiles |
| **Terminal & Risk Guard** | `get_terminal_workspace` | Inspect positions, open orders, balances, and fee-adjusted breakeven levels |
| | `place_terminal_order` | Submit `market` / `limit` / `conditional` orders through Lynx Shield |
| | `cancel_terminal_order` | Cancel an open manual terminal order |
| | `list_risk_events` | Review Lynx Shield risk audit logs and circuit-breaker triggers |
| **AI & Backtesting** | `ask_xiaoling_ai` | Chat with XiaoLing AI Copilot with live market, bot, and news context |
| | `run_ai_council_analysis` | Run multi-expert AI Council regime, risk, and strategy evaluation |
| | `submit_backtest` | Queue an asynchronous event-driven backtest in Lynx Lab |
| | `get_backtest_result` | Poll metrics, equity curve, and trade list for a backtest job |
| **Account & Preferences** | `get_user_profile` | Fetch profile, roles, subscription tier, locale, timezone, and 2FA status |
| | `list_exchange_accounts` | List bound exchange accounts with masked API keys (secrets never exposed) |
| | `update_user_preferences` | Switch `locale` (`zh-CN` / `en` / `zh-TW`), `timezone`, and daily briefing |
| | `update_quiet_hours` | Configure notification quiet hours (critical risk alerts always bypass) |
| | `list_notifications` | Read recent notifications and optionally mark all as read |

---

## Testing, Linting & Quality Checks

Use the workspace `Makefile` and `pnpm` scripts:

```bash
# Install JavaScript/TypeScript dependencies and run checks
pnpm install
pnpm typecheck
pnpm test
pnpm lint

# Run Python workspace linting, strict mypy checks, and pytest suites
make lint
make typecheck
make test
```

> Note: Keep `uv` virtual environments synced (`uv sync`) when running Python backend tests (`alphalynx-shared`, `alphalynx-api`, `alphalynx-engine`, `alphalynx-mcp`).

---

## Production Deployment & Operations Docs

Detailed production compose definitions (`deploy/docker-compose.prod.yml`), Nginx/Caddy configs, Vault key bootstrap scripts, and Helm templates live under `deploy/`, alongside operational guides in `docs/`:

- [Deployment Guide](./docs/deploy.md)
- [Operations Runbook](./docs/runbook.md)
- [Security Architecture](./docs/security.md) & [PostgreSQL RLS Design](./docs/security_and_rls.md)
- [Exchange Adapter Notes](./docs/exchanges.md)
- [Production Go-Live Checklist](./docs/go-live-checklist.md)

---

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](./CONTRIBUTING.md) before opening a pull request. Never commit `.env` files, private API keys, or exchange secrets.

---

## Acknowledgements

AlphaLynx stands on the shoulders of outstanding open-source projects:

- **Backend & Quant Engine**: [FastAPI](https://fastapi.tiangolo.com/), [SQLAlchemy](https://www.sqlalchemy.org/), [Alembic](https://alembic.sqlalchemy.org/), [Pydantic](https://docs.pydantic.dev/), [PyTorch](https://pytorch.org/), [NumPy](https://numpy.org/), [httpx](https://www.python-httpx.org/), [arq](https://arq-docs.helpmanual.io/), [pyotp](https://github.com/pyauth/pyotp), [structlog](https://www.structlog.org/)
- **Frontend & Visualization**: [Next.js](https://nextjs.org/), [React](https://react.dev/), [Tailwind CSS](https://tailwindcss.com/), [Zustand](https://zustand-demo.pmnd.rs/), [TanStack Query](https://tanstack.com/query), [TradingView lightweight-charts](https://github.com/tradingview/lightweight-charts), [Apache ECharts](https://echarts.apache.org/), [Lucide Icons](https://lucide.dev/), [Framer Motion](https://www.framer.com/motion/), [node-qrcode](https://github.com/soldair/node-qrcode), [next-intl](https://next-intl.dev/)
- **AI Protocol & Real-Time Infra**: [Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk), [Centrifugo](https://centrifugal.dev/), [PostgreSQL](https://www.postgresql.org/) & [TimescaleDB](https://www.timescale.com/), [Redis](https://redis.io/)
- **Monitoring & Observability**: [Prometheus](https://prometheus.io/), [Grafana](https://grafana.com/), [Loki & Promtail](https://grafana.com/oss/loki/), [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/)

---

## License

Released under the [MIT License](./LICENSE).
