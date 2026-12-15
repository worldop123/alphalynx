# AlphaLynx MCP 自动化服务端

[English](./README.md) | **简体中文** | [返回项目主页](../../README.zh-CN.md)

基于 Model Context Protocol (MCP) 的 AlphaLynx 官方自动化服务端（`alphalynx-mcp`）。将用户控制台能力封装为 **25 个标准化 MCP 工具**，供 Claude Desktop、Cursor、Antigravity 或自研 AI Agent 实现自动盯盘、动荡舆情研判、AI 全自动托管启停、风控护航下单、策略回测及系统偏好配置。

## 快速启动

```bash
uv run --package alphalynx-mcp alphalynx-mcp
```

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
        "ALPHALYNX_EMAIL": "your-email@example.com",
        "ALPHALYNX_PASSWORD": "your-password"
      }
    }
  }
}
```

## 环境变量说明

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ALPHALYNX_API_URL` | `https://alphalynx-api.aigoogle.xyz` | AlphaLynx 后端 API 根地址 |
| `ALPHALYNX_EMAIL` | `""` | 登录邮箱（与密码配合使用，支持自动登录与过期无感续期） |
| `ALPHALYNX_PASSWORD` | `""` | 登录密码 |
| `ALPHALYNX_API_TOKEN` | `""` | 可选：直接传入已签发的 Bearer Token（替代邮箱密码登录） |
| `ALPHALYNX_TOTP_CODE` | `""` | 可选：若账户开启了 TOTP 二步验证，填入 6 位动态验证码 |
| `ALPHALYNX_TIMEOUT_SECONDS` | `30` | HTTP 请求默认超时时间（秒） |
| `ALPHALYNX_MCP_TRANSPORT` | `stdio` | 传输模式：支持 `stdio`（默认）或 `streamable-http` |

## 全部可用工具（25 个）

- **实时盯盘与行情情报**：`get_market_briefing`、`get_market_quotes`、`get_market_klines`、`get_orderbook`、`get_radar_opportunities`、`get_turbulence_news`
- **机器人与 AI 托管控制**：`list_bots`、`get_bot_detail`、`launch_autopilot_bot`、`launch_shadow_demo_bot`、`control_bot`、`list_strategies_and_modes`
- **交易终端下单与硬风控**：`get_terminal_workspace`、`place_terminal_order`、`cancel_terminal_order`、`list_risk_events`
- **AI 研判与历史回测**：`ask_xiaoling_ai`、`run_ai_council_analysis`、`submit_backtest`、`get_backtest_result`
- **账户信息与系统设置**：`get_user_profile`、`list_exchange_accounts`、`update_user_preferences`、`update_quiet_hours`、`list_notifications`
