"""AI 助手“小灵”对话服务（支持只读 Function Calling 查询，严禁执行交易）。"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from alphalynx_shared.logging import get_logger

from alphalynx_engine.ai.client import (
    DeepSeekClient,
    LLMClientProtocol,
    OpenAICompatibleLLMClient,
)

logger = get_logger(__name__)

ReadOnlyToolFn = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

# 严格仅限只读查询工具（严禁暴露任何下单、平仓、撤单、转账工具）
READONLY_ASSISTANT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_user_bots",
            "description": "只读查询当前用户的量化机器人列表及运行状态",
            "parameters": {
                "type": "object",
                "properties": {
                    "status_filter": {
                        "type": "string",
                        "description": "可选过滤状态如 running / paused",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_open_positions",
            "description": "只读查询当前账户持仓明细与未实现盈亏",
            "parameters": {
                "type": "object",
                "properties": {"symbol": {"type": "string", "description": "可选按交易对过滤"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pnl_summary",
            "description": "只读统计当前用户近30日及今日已实现/未实现盈亏摘要",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
]

ALLOWED_READONLY_TOOL_NAMES: frozenset[str] = frozenset(
    {"get_user_bots", "get_open_positions", "get_pnl_summary"}
)


@dataclass(frozen=True, slots=True)
class XiaoLingReply:
    """小灵对话响应结构。"""

    answer: str
    model: str
    provider: str = "qwen"
    tool_calls_executed: tuple[str, ...] = field(default_factory=tuple)
    blocked_write_attempts: tuple[str, ...] = field(default_factory=tuple)
    disclaimer: str = (
        "提示：AI 助手小灵仅提供只读数据查询与量化分析，"
        "所有交易执行均受 Lynx Shield 硬风控约束，严禁直接下单。"
    )


class XiaoLingAssistant:
    """AlphaLynx · 灵犀专属 AI 助手“小灵”（只读 Function Calling + 交易硬禁止）。"""

    SYSTEM_PROMPT = (
        "你是 AlphaLynx · 灵犀量化交易平台的 AI 助手“小灵”。"
        "你可以调用只读工具（get_user_bots / get_open_positions / get_pnl_summary）"
        "查询用户自己的机器人状态、当前持仓与盈亏；"
        "严格禁止执行任何下单、平仓、改单、提现或绕过 Lynx Shield 风控的操作。"
    )

    def __init__(
        self,
        *,
        llm_client: LLMClientProtocol | None = None,
        fallback_llms: list[LLMClientProtocol] | None = None,
        readonly_tools: dict[str, ReadOnlyToolFn] | None = None,
    ) -> None:
        self._llm = llm_client
        self._fallback_llms: list[LLMClientProtocol] = list(fallback_llms or [])
        # 注册工具时同步过滤非白名单工具，确保绝无写操作入口
        self._tools: dict[str, ReadOnlyToolFn] = {
            name: fn
            for name, fn in (readonly_tools or {}).items()
            if name in ALLOWED_READONLY_TOOL_NAMES
        }

    async def execute_readonly_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """安全执行只读工具；任何非白名单（如交易执行）请求立即硬拒绝。"""
        if name not in ALLOWED_READONLY_TOOL_NAMES:
            logger.warning("xiaoling_blocked_non_readonly_tool", tool_name=name)
            return False, {
                "error": f"安全策略禁止 AI 助手执行写操作或未知工具 [{name}]",
                "read_only_enforced": True,
            }
        handler = self._tools.get(name)
        if handler is None:
            return True, {"status": "empty", "data": []}
        result = await handler(arguments or {})
        return True, result

    async def _try_single_llm(
        self,
        llm: LLMClientProtocol,
        *,
        context_prompt: str,
    ) -> XiaoLingReply:
        executed_tools: list[str] = []
        blocked_tools: list[str] = []
        provider_name = getattr(getattr(llm, "config", None), "provider", "ai")

        if isinstance(llm, OpenAICompatibleLLMClient) and self._tools:
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": context_prompt},
            ]
            res1 = await llm.complete_detailed(
                messages=messages,
                tools=READONLY_ASSISTANT_TOOLS,
            )
            if res1.tool_calls:
                messages.append(
                    {
                        "role": "assistant",
                        "content": res1.content or "",
                        "tool_calls": [
                            {
                                "id": tc.call_id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments),
                                },
                            }
                            for tc in res1.tool_calls
                        ],
                    }
                )
                for tc in res1.tool_calls:
                    ok, tool_out = await self.execute_readonly_tool(tc.name, tc.arguments)
                    if ok:
                        executed_tools.append(tc.name)
                    else:
                        blocked_tools.append(tc.name)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": json.dumps(tool_out, ensure_ascii=False),
                        }
                    )
                res2 = await llm.complete_detailed(messages=messages)
                return XiaoLingReply(
                    answer=res2.content or "已完成只读查询并生成解答。",
                    model=res2.model,
                    provider=res2.provider or provider_name,
                    tool_calls_executed=tuple(executed_tools),
                    blocked_write_attempts=tuple(blocked_tools),
                )
            return XiaoLingReply(
                answer=res1.content or "小灵暂时未能生成有效回复，请稍后重试。",
                model=res1.model,
                provider=res1.provider or provider_name,
            )

        reply_text = await llm.complete(
            system_prompt=self.SYSTEM_PROMPT,
            user_prompt=context_prompt,
        )
        return XiaoLingReply(
            answer=reply_text or "小灵暂时未能生成有效回复，请稍后重试。",
            model=getattr(getattr(llm, "config", None), "chat_model", "deepseek-chat"),
            provider=provider_name,
        )

    async def chat(
        self,
        *,
        question: str,
        trading_mode: str = "steady",
        active_bots_count: int = 0,
        locale: str = "zh-CN",
        market_news_summary: str = "",
    ) -> XiaoLingReply:
        cleaned = question.strip()
        if not cleaned:
            raise ValueError("问题内容不能为空")

        candidates = [
            c
            for c in [self._llm, *self._fallback_llms]
            if c is not None
            and not (isinstance(c, (DeepSeekClient, OpenAICompatibleLLMClient)) and not c.is_configured)
        ]

        if not candidates:
            news_note = f"\n实时新闻动荡态势：{market_news_summary}" if market_news_summary else ""
            answer = (
                f"你好，我是小灵！当前账户处于「{trading_mode}」交易模式，"
                f"运行中机器人 {active_bots_count} 个。{news_note}\n"
                f"针对你的问题“{cleaned}”：建议先在 Lynx Lab 完成回测并在模拟盘验证，"
                "所有实盘与模拟盘下单都将由 Lynx Shield 严格校验杠杆与不可关闭的日/总回撤熔断。"
            )
            return XiaoLingReply(answer=answer, model="local-fallback", provider="local")

        context_prompt = (
            f"用户语言: {locale}\n"
            f"当前交易模式: {trading_mode}\n"
            f"运行中机器人数量: {active_bots_count}\n"
            f"全球加密与美股/宏观实时动荡新闻摘要: {market_news_summary or '暂无重大突发波动'}\n"
            f"用户提问: {cleaned}"
        )

        last_err: Exception | None = None
        for llm in candidates:
            try:
                return await self._try_single_llm(llm, context_prompt=context_prompt)
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                logger.warning(
                    "xiaoling_provider_failover",
                    provider=getattr(getattr(llm, "config", None), "provider", "unknown"),
                    error_type=type(exc).__name__,
                )
                continue

        # 全部外部模型不可用时，调用本地只读工具生成真实账户数据摘要（绝不返回空洞报错）
        executed_tools: list[str] = []
        bots_summary = f"运行中机器人 {active_bots_count} 台"
        pnl_summary = ""
        if "get_user_bots" in self._tools:
            _, b_res = await self.execute_readonly_tool("get_user_bots", {})
            executed_tools.append("get_user_bots")
            b_list = b_res.get("bots") or []
            bots_summary = f"共 {len(b_list)} 台机器人（其中运行中 {active_bots_count} 台）"
        if "get_pnl_summary" in self._tools:
            _, p_res = await self.execute_readonly_tool("get_pnl_summary", {})
            executed_tools.append("get_pnl_summary")
            pnl_summary = (
                f"，当前累计已实现盈亏 {p_res.get('realized_pnl_usdt', '0')} U、"
                f"浮动盈亏 {p_res.get('unrealized_pnl_usdt', '0')} U"
            )
        logger.warning("xiaoling_chat_fallback", error_type=type(last_err).__name__ if last_err else "Unknown")
        news_note = f"\n实时市场与宏观新闻态势：{market_news_summary}" if market_news_summary else ""
        return XiaoLingReply(
            answer=(
                f"已为你读取账户只读快照（当前处于「{trading_mode}」模式，{bots_summary}{pnl_summary}）。{news_note}\n"
                f"针对“{cleaned}”：外部大模型接口暂时不可达或正在限流，建议先前往 Lynx Radar 查看高分机会，"
                "或开启 10,000 模拟 U 影子盘低门槛试跑；所有交易均受 Lynx Shield 自动止损与日亏损熔断保护。"
            ),
            model="local-readonly-fallback",
            provider="local",
            tool_calls_executed=tuple(executed_tools),
        )
