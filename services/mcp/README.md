# AlphaLynx MCP Server

Model Context Protocol (MCP) automation server for AlphaLynx. Allows AI assistants and agents to watch live markets, read deduplicated turbulence news, manage bots (including 1-click AI Autopilot), place risk-guarded terminal orders, run backtests, and update user settings.

## Quick Start

```bash
uv run --package alphalynx-mcp alphalynx-mcp
```

Or configure inside Claude Desktop / Cursor / Antigravity (`mcp_config.json`):

```json
{
  "mcpServers": {
    "alphalynx": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/alphalynx", "--package", "alphalynx-mcp", "alphalynx-mcp"],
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

- `ALPHALYNX_API_URL`: Backend API origin (default `https://alphalynx-api.aigoogle.xyz`)
- `ALPHALYNX_EMAIL` & `ALPHALYNX_PASSWORD`: Account credentials (or set `ALPHALYNX_API_TOKEN`)
- `ALPHALYNX_TOTP_CODE`: Optional 6-digit 2FA code if TOTP is enabled on the account
- `ALPHALYNX_MCP_TRANSPORT`: `stdio` (default) or `streamable-http`
