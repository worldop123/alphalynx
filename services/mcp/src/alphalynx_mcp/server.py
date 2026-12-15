"""FastMCP server exposing all AlphaLynx user-console controls to AI agents."""

from __future__ import annotations

import asyncio
import os
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from alphalynx_mcp.client import AlphaLynxHttpClient


def create_mcp_server(client: AlphaLynxHttpClient | None = None) -> FastMCP:
    """Create and configure the AlphaLynx MCP server with full trading & settings tools."""
    mcp = FastMCP("alphalynx-trader")
    api = client or AlphaLynxHttpClient()

    @mcp.tool()
    async def get_market_briefing(news_limit: int = 10) -> dict[str, Any]:
        """Fetch an all-in-one market watch snapshot: live quotes, radar opportunities, deduplicated turbulence news, and user's active bots."""
        quotes_t = api.request("GET", "/api/v1/market-data/quotes", auth_required=False)
        radar_t = api.request("GET", "/api/v1/radar/opportunities", auth_required=True)
        news_t = api.request(
            "GET",
            "/api/v1/datahub/news",
            params={"limit": max(1, min(news_limit, 30))},
            auth_required=False,
        )
        bots_t = api.request("GET", "/api/v1/bots", auth_required=True)
        quotes, radar, news, bots = await asyncio.gather(
            quotes_t, radar_t, news_t, bots_t, return_exceptions=True
        )
        return {
            "quotes": quotes if not isinstance(quotes, Exception) else {"error": str(quotes)},
            "radar_opportunities": (
                radar[:12] if isinstance(radar, list) else {"error": str(radar)}
            ),
            "turbulence_news": news if not isinstance(news, Exception) else {"error": str(news)},
            "bots": bots if not isinstance(bots, Exception) else {"error": str(bots)},
        }

    @mcp.tool()
    async def get_market_quotes() -> Any:
        """Get real-time multi-exchange ticker quotes, 24h changes, and funding rates."""
        return await api.request("GET", "/api/v1/market-data/quotes", auth_required=False)

    @mcp.tool()
    async def get_market_klines(
        symbol: str = "BTC/USDT:USDT",
        timeframe: str = "1h",
        limit: int = 100,
        exchange: str = "okx",
    ) -> Any:
        """Fetch live OHLCV candlestick bars for a symbol and timeframe."""
        return await api.request(
            "GET",
            "/api/v1/market-data/klines",
            params={
                "exchange": exchange,
                "symbol": symbol,
                "timeframe": timeframe,
                "limit": max(10, min(limit, 500)),
            },
            auth_required=False,
        )

    @mcp.tool()
    async def get_orderbook(
        symbol: str = "BTC/USDT:USDT",
        exchange: str = "okx",
        limit: int = 15,
    ) -> Any:
        """Fetch live L2 bid/ask order book depth for a symbol."""
        return await api.request(
            "GET",
            "/api/v1/market-data/orderbook",
            params={"exchange": exchange, "symbol": symbol, "limit": limit},
            auth_required=False,
        )

    @mcp.tool()
    async def get_radar_opportunities() -> Any:
        """Scan current Lynx Radar quantitative trading opportunities across exchanges."""
        return await api.request("GET", "/api/v1/radar/opportunities")

    @mcp.tool()
    async def get_turbulence_news(limit: int = 20) -> Any:
        """Read deduplicated global crypto, equity, and macro turbulence news plus AI risk scaling multiplier."""
        return await api.request(
            "GET",
            "/api/v1/datahub/news",
            params={"limit": max(1, min(limit, 50))},
            auth_required=False,
        )

    @mcp.tool()
    async def get_user_profile() -> Any:
        """Get the authenticated user profile, roles, subscription tier, locale, timezone, and 2FA status."""
        return await api.request("GET", "/api/v1/users/me")

    @mcp.tool()
    async def list_exchange_accounts() -> Any:
        """List exchange accounts bound to the user (masked keys, environment, connection status; secrets never exposed)."""
        return await api.request("GET", "/api/v1/exchange-accounts")

    @mcp.tool()
    async def get_terminal_workspace() -> Any:
        """Inspect current manual & automated positions, open orders, balances, and fee-adjusted breakeven levels."""
        return await api.request("GET", "/api/v1/terminal/workspace")

    @mcp.tool()
    async def list_bots() -> Any:
        """List all trading bots belonging to the authenticated user."""
        return await api.request("GET", "/api/v1/bots")

    @mcp.tool()
    async def get_bot_detail(bot_id: str) -> Any:
        """Get full status, configuration, equity, and execution details for a specific bot."""
        return await api.request("GET", f"/api/v1/bots/{bot_id}")

    @mcp.tool()
    async def launch_autopilot_bot(
        allocated_equity_usdt: str = "200",
        trading_mode: Literal[
            "conservative", "steady", "balanced", "aggressive", "ai_managed"
        ] = "ai_managed",
        market_type: Literal["spot", "linear_perp"] = "linear_perp",
        credential_id: str | None = None,
        auto_start: bool = True,
    ) -> Any:
        """Launch a hands-free AI Autopilot bot powered by local MoE weights and live turbulence news protection."""
        payload: dict[str, Any] = {
            "allocated_equity_usdt": allocated_equity_usdt,
            "trading_mode": trading_mode,
            "market_type": market_type,
            "auto_start": auto_start,
        }
        if credential_id:
            payload["credential_id"] = credential_id
        return await api.request("POST", "/api/v1/bots/autopilot", json_body=payload)

    @mcp.tool()
    async def launch_shadow_demo_bot(
        symbol: str = "BTC/USDT:USDT",
        strategy_code: str = "spot_grid",
        allocated_equity_usdt: str = "500",
        market_type: Literal["spot", "linear_perp"] = "linear_perp",
    ) -> Any:
        """Create and start an instant 10,000 USDT shadow paper-trading bot with real market prices."""
        return await api.request(
            "POST",
            "/api/v1/bots/quick-shadow-demo",
            json_body={
                "symbol": symbol,
                "strategy_code": strategy_code,
                "allocated_equity_usdt": allocated_equity_usdt,
                "market_type": market_type,
            },
        )

    @mcp.tool()
    async def control_bot(
        bot_id: str,
        action: Literal["start", "pause", "stop"],
    ) -> Any:
        """Start, pause, or stop an existing bot."""
        return await api.request("POST", f"/api/v1/bots/{bot_id}/{action}")

    @mcp.tool()
    async def list_strategies_and_modes() -> dict[str, Any]:
        """List all available strategy templates and platform trading mode risk profiles."""
        strats, modes = await asyncio.gather(
            api.request("GET", "/api/v1/strategies/catalog", auth_required=False),
            api.request("GET", "/api/v1/trading-modes/catalog", auth_required=False),
        )
        return {"strategies": strats, "trading_modes": modes}

    @mcp.tool()
    async def place_terminal_order(
        symbol: str,
        side: Literal["buy", "sell"],
        order_type: Literal["market", "limit", "conditional"] = "limit",
        quantity_usdt: str = "100",
        leverage: str = "3",
        limit_price: str | None = None,
        stop_loss_price: str | None = None,
        take_profit_price: str | None = None,
        account_id: str | None = None,
    ) -> Any:
        """Submit a manual trade order through the Lynx Shield risk engine."""
        payload: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "allocated_usdt": quantity_usdt,
            "leverage": leverage,
        }
        if limit_price is not None:
            payload["price"] = limit_price
        if stop_loss_price is not None:
            payload["stop_loss_price"] = stop_loss_price
        if take_profit_price is not None:
            payload["take_profit_price"] = take_profit_price
        if account_id is not None:
            payload["account_ids"] = [account_id]
        return await api.request("POST", "/api/v1/terminal/orders", json_body=payload)

    @mcp.tool()
    async def cancel_terminal_order(order_id: str) -> Any:
        """Cancel an active manual terminal order."""
        return await api.request("DELETE", f"/api/v1/terminal/orders/{order_id}")

    @mcp.tool()
    async def list_risk_events(limit: int = 20) -> Any:
        """Inspect recent Lynx Shield risk audit decisions and circuit-breaker alerts."""
        return await api.request("GET", "/api/v1/risk/events", params={"limit": limit})

    @mcp.tool()
    async def ask_xiaoling_ai(
        message: str,
        symbol: str = "BTC/USDT:USDT",
    ) -> Any:
        """Consult XiaoLing AI assistant with live market context, active bots, and turbulence news injected."""
        return await api.request(
            "POST",
            "/api/v1/ai/assistant/chat",
            json_body={"message": message, "symbol": symbol},
            timeout=60.0,
        )

    @mcp.tool()
    async def run_ai_council_analysis(
        symbol: str = "BTC/USDT:USDT",
        timeframe: str = "1h",
    ) -> Any:
        """Run multi-expert AI Council market regime, risk, and strategy analysis for a symbol."""
        return await api.request(
            "POST",
            "/api/v1/ai/council/analyze",
            json_body={"symbol": symbol, "timeframe": timeframe},
            timeout=60.0,
        )

    @mcp.tool()
    async def submit_backtest(
        symbol: str = "BTC/USDT:USDT",
        strategy_code: str = "trend_following",
        timeframe: str = "1h",
        days: int = 180,
        initial_capital_usdt: str = "10000",
        exchange: Literal["okx", "binance", "bybit"] = "okx",
    ) -> Any:
        """Queue an asynchronous event-driven backtest job in Lynx Lab."""
        return await api.request(
            "POST",
            "/api/v1/backtests",
            json_body={
                "exchange": exchange,
                "symbol": symbol,
                "strategy_code": strategy_code,
                "timeframe": timeframe,
                "days": days,
                "initial_capital_usdt": initial_capital_usdt,
            },
        )

    @mcp.tool()
    async def get_backtest_result(job_id: str) -> Any:
        """Poll status, metrics, equity curve, and trade list for a backtest job."""
        return await api.request("GET", f"/api/v1/backtests/{job_id}")

    @mcp.tool()
    async def update_user_preferences(
        locale: Literal["zh-CN", "en", "zh-TW"] | None = None,
        timezone: str | None = None,
        ai_briefing_enabled: bool | None = None,
    ) -> Any:
        """Update user interface locale, timezone, and daily AI briefing preferences."""
        payload: dict[str, Any] = {}
        if locale is not None:
            payload["locale"] = locale
        if timezone is not None:
            payload["timezone"] = timezone
        if ai_briefing_enabled is not None:
            payload["ai_briefing_enabled"] = ai_briefing_enabled
        return await api.request("PATCH", "/api/v1/users/me/preferences", json_body=payload)

    @mcp.tool()
    async def update_quiet_hours(
        enabled: bool,
        start_hhmm: str = "23:00",
        end_hhmm: str = "08:00",
        timezone: str = "Asia/Shanghai",
    ) -> Any:
        """Configure notification quiet hours (risk circuit-breakers always override quiet hours)."""
        return await api.request(
            "PUT",
            "/api/v1/notifications/quiet-hours",
            json_body={
                "quiet_hours_enabled": enabled,
                "quiet_hours_start": start_hhmm,
                "quiet_hours_end": end_hhmm,
                "quiet_hours_tz": timezone,
            },
        )

    @mcp.tool()
    async def list_notifications(mark_all_read: bool = False) -> Any:
        """Read recent user alerts/notifications and optionally mark all as read."""
        if mark_all_read:
            await api.request("POST", "/api/v1/notifications/read-all")
        return await api.request("GET", "/api/v1/notifications")

    return mcp


def main() -> None:
    transport = os.getenv("ALPHALYNX_MCP_TRANSPORT", "stdio").strip().lower()
    server = create_mcp_server()
    if transport == "streamable-http":
        server.run(transport="streamable-http")
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
