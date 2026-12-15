"""Unit tests for AlphaLynx MCP server tool registration and API delegation."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from alphalynx_mcp.client import AlphaLynxHttpClient, AlphaLynxMcpConfig
from alphalynx_mcp.server import create_mcp_server


@pytest.mark.asyncio
async def test_mcp_server_registers_tools_and_dispatches_api() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "ok",
                    "data": {"access_token": "tok-1", "refresh_token": "rt-1"},
                },
            )
        if request.url.path == "/api/v1/bots/autopilot":
            return httpx.Response(
                200,
                json={"code": 0, "message": "ok", "data": {"bot": {"id": "bot-auto-1"}}},
            )
        if request.url.path == "/api/v1/datahub/news":
            return httpx.Response(
                200,
                json={"code": 0, "message": "ok", "data": {"total_deduped": 12, "items": []}},
            )
        return httpx.Response(200, json={"code": 0, "message": "ok", "data": []})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(base_url="http://test.local", transport=transport) as async_cli:
        client = AlphaLynxHttpClient(
            AlphaLynxMcpConfig(
                api_url="http://test.local",
                email="trader@example.com",
                password="secret",
            ),
            http_client=async_cli,
        )
        server = create_mcp_server(client)
        tools = await server.list_tools()
        tool_names = {t.name for t in tools}
        assert "get_market_briefing" in tool_names
        assert "launch_autopilot_bot" in tool_names
        assert "place_terminal_order" in tool_names
        assert "update_user_preferences" in tool_names

        res_news = await server.call_tool("get_turbulence_news", {"limit": 5})
        assert res_news is not None
        res_bot = await server.call_tool("launch_autopilot_bot", {"allocated_equity_usdt": "150"})
        assert res_bot is not None

        called_paths = {p for _, p in calls}
        assert "/api/v1/datahub/news" in called_paths
        assert "/api/v1/auth/login" in called_paths
        assert "/api/v1/bots/autopilot" in called_paths
