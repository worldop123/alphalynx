# AlphaLynx MCP Server

**English** | [简体中文](./README.zh-CN.md) | [Project Root](../../README.md)

Model Context Protocol (MCP) automation server for AlphaLynx (`alphalynx-mcp`). It exposes **25 tools** covering live market telemetry, deduplicated turbulence news, bot/autopilot lifecycle management, Lynx Shield risk-guarded terminal orders, XiaoLing AI & AI Council analysis, Lynx Lab backtesting, and user preference settings.

## Quick Start

```bash
uv run --package alphalynx-mcp alphalynx-mcp
```

### Claude Desktop / Cursor / Antigravity (`mcp_config.json`)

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
        "ALPHALYNX_EMAIL": "your-email@example.com",
        "ALPHALYNX_PASSWORD": "your-password"
      }
    }
  }
}
```

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `ALPHALYNX_API_URL` | `https://alphalynx-api.aigoogle.xyz` | AlphaLynx backend REST API base URL |
| `ALPHALYNX_EMAIL` | `""` | Account email (used with `ALPHALYNX_PASSWORD` for automatic login & token refresh) |
| `ALPHALYNX_PASSWORD` | `""` | Account password |
| `ALPHALYNX_API_TOKEN` | `""` | Optional pre-issued bearer JWT token (alternative to email/password) |
| `ALPHALYNX_TOTP_CODE` | `""` | Optional 6-digit 2FA code if TOTP is enabled on the account |
| `ALPHALYNX_TIMEOUT_SECONDS` | `30` | Default HTTP request timeout in seconds |
| `ALPHALYNX_MCP_TRANSPORT` | `stdio` | Transport protocol: `stdio` or `streamable-http` |

## Available Tools (25)

- **Market Intelligence**: `get_market_briefing`, `get_market_quotes`, `get_market_klines`, `get_orderbook`, `get_radar_opportunities`, `get_turbulence_news`
- **Bot & Autopilot Management**: `list_bots`, `get_bot_detail`, `launch_autopilot_bot`, `launch_shadow_demo_bot`, `control_bot`, `list_strategies_and_modes`
- **Terminal Orders & Risk**: `get_terminal_workspace`, `place_terminal_order`, `cancel_terminal_order`, `list_risk_events`
- **AI & Backtesting**: `ask_xiaoling_ai`, `run_ai_council_analysis`, `submit_backtest`, `get_backtest_result`
- **Account & Preferences**: `get_user_profile`, `list_exchange_accounts`, `update_user_preferences`, `update_quiet_hours`, `list_notifications`
