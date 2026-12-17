"""AI 助手“小灵”对话服务（支持只读 Function Calling 查询，严禁执行交易）。"""

import json
import time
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
    provider: str = "alphalynx_local"
    llm_tokens_used: int = 0
    latency_ms: float = 0.0
    tokens_per_sec: float = 0.0
    tool_calls_executed: tuple[str, ...] = field(default_factory=tuple)
    blocked_write_attempts: tuple[str, ...] = field(default_factory=tuple)
    disclaimer: str = (
        "提示：AI 助手小灵默认由自研本地轻量模型极速响应（0 外部 Token），仅提供只读数据查询与量化分析，"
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
        local_quant_fn: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._llm = llm_client
        self._fallback_llms: list[LLMClientProtocol] = list(fallback_llms or [])
        self._local_quant_fn = local_quant_fn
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
                tok_used = int(getattr(res1, "total_tokens", 0) or 0) + int(
                    getattr(res2, "total_tokens", 0) or 0
                )
                return XiaoLingReply(
                    answer=res2.content or "已完成只读查询并生成解答。",
                    model=res2.model,
                    provider=res2.provider or provider_name,
                    llm_tokens_used=tok_used,
                    tool_calls_executed=tuple(executed_tools),
                    blocked_write_attempts=tuple(blocked_tools),
                )
            return XiaoLingReply(
                answer=res1.content or "小灵暂时未能生成有效回复，请稍后重试。",
                model=res1.model,
                provider=res1.provider or provider_name,
                llm_tokens_used=int(getattr(res1, "total_tokens", 0) or 0),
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

    async def _build_local_self_reply(
        self,
        *,
        question: str,
        trading_mode: str,
        active_bots_count: int,
        market_news_summary: str,
    ) -> XiaoLingReply:
        """默认路径：自研本地模型 + 实时只读账本毫秒级直答（0 外部 LLM Token）。"""
        t0 = time.perf_counter()
        executed_tools: list[str] = []
        bots_list: list[dict[str, Any]] = []
        positions_list: list[dict[str, Any]] = []
        pnl_data: dict[str, Any] = {}
        quant_snap: dict[str, Any] = {}

        if "get_user_bots" in self._tools:
            _, b_res = await self.execute_readonly_tool("get_user_bots", {})
            executed_tools.append("get_user_bots")
            bots_list = list(b_res.get("bots") or [])
        if "get_open_positions" in self._tools:
            _, pos_res = await self.execute_readonly_tool("get_open_positions", {})
            executed_tools.append("get_open_positions")
            positions_list = list(pos_res.get("positions") or [])
        if "get_pnl_summary" in self._tools:
            _, pnl_data = await self.execute_readonly_tool("get_pnl_summary", {})
            executed_tools.append("get_pnl_summary")
        if self._local_quant_fn is not None:
            try:
                quant_snap = await self._local_quant_fn(question)
            except Exception:
                quant_snap = {}

        lines: list[str] = []
        running_names = [b.get("name", "机器人") for b in bots_list if b.get("status") == "running"]
        total_bots = len(bots_list)
        realized_s = str(pnl_data.get("realized_pnl_usdt", "0"))
        unrealized_s = str(pnl_data.get("unrealized_pnl_usdt", "0"))
        lines.append(
            f"**小灵 · 自研模型极速直答**（当前模式 `{trading_mode}` · 机器人共 {total_bots} 台 / 运行中 {active_bots_count} 台）"
        )
        if bots_list:
            lines.append(
                f"- **账户盈亏快照**：累计已实现 `{realized_s} U` · 当前持仓浮盈 `{unrealized_s} U`"
                + (f" · 运行中示例：`{'、'.join(running_names[:3])}`" if running_names else "")
            )
        active_pos = [p for p in positions_list if str(p.get("side", "flat")) != "flat"]
        if active_pos:
            top_pos = ", ".join(
                f"{p.get('symbol')}({p.get('side')} 浮盈 {p.get('unrealized_pnl')} U)"
                for p in active_pos[:3]
            )
            lines.append(f"- **当前持仓**：{top_pos}")

        if quant_snap and quant_snap.get("ready"):
            sym_q = quant_snap.get("symbol", "BTC/USDT:USDT")
            dir_zh = quant_snap.get("direction_zh", "中性观望")
            score_q = quant_snap.get("signal_score", 0)
            prob_q = round(float(quant_snap.get("prob_up", 0.5)) * 100, 1)
            inf_ms = quant_snap.get("inference_ms", 0)
            live_ready = bool(quant_snap.get("live_ready", False))
            lines.append(
                f"- **自研 MoE 量化研判（{sym_q} · 推理 {inf_ms}ms）**：`{dir_zh}`（信号分 `{score_q}` · 上涨概率 `{prob_q}%` · "
                + ("已认证可辅助实盘" if live_ready else "目前仅作模拟盘训练与实盘辅助，实盘主决策由 DeepSeek 守护")
                + "）"
            )
        if market_news_summary:
            lines.append(f"- **全网动荡与宏观新闻**：{market_news_summary}")

        q_lower = question.lower()
        if any(k in q_lower for k in ("亏", "手续费", "回撤", "稳", "止损", "赚钱")):
            lines.append(
                "- **策略与风控建议**：小资金优先选 `1h / smart` 周期与高盈亏比低换手策略，开启扣费边际门控（`>= 24 bps`）防止高频磨手续费；实盘资金由 DeepSeek 主决策 + Lynx Shield 强制止损/熔断护航。"
            )
        elif any(k in q_lower for k in ("实盘", "10u", "合约", "开单")):
            lines.append(
                "- **实盘提示**：实盘已开启「DeepSeek 主决策 + 自研 MoE 预过滤辅助」双脑机制，只有满足预期边际与置信度才会开仓；可在总览按「今天 / 昨天 / 自定义日期」核对每笔成交与扣费净利。"
            )
        else:
            lines.append(
                f"- **针对你的提问「{question}」**：如需更深入的长文推演或跨事件解读，可开启聊天框「DeepSeek Flash 深度分析」开关；日常盯盘查询默认由本地自研引擎毫秒级免费响应。"
            )

        answer_text = "\n".join(lines)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        est_out_tokens = max(20.0, len(answer_text) / 1.8)
        tps = round(est_out_tokens / max(latency_ms / 1000.0, 0.001), 1)
        return XiaoLingReply(
            answer=answer_text,
            model="alphalynx-moe-local-v2",
            provider="alphalynx_local",
            llm_tokens_used=0,
            latency_ms=latency_ms,
            tokens_per_sec=tps,
            tool_calls_executed=tuple(executed_tools),
        )

    async def chat(
        self,
        *,
        question: str,
        trading_mode: str = "steady",
        active_bots_count: int = 0,
        locale: str = "zh-CN",
        market_news_summary: str = "",
        use_cloud_llm: bool = False,
    ) -> XiaoLingReply:
        cleaned = question.strip()
        if not cleaned:
            raise ValueError("问题内容不能为空")

        if not use_cloud_llm:
            return await self._build_local_self_reply(
                question=cleaned,
                trading_mode=trading_mode,
                active_bots_count=active_bots_count,
                market_news_summary=market_news_summary,
            )

        t0 = time.perf_counter()
        candidates = [
            c
            for c in [self._llm, *self._fallback_llms]
            if c is not None
            and not (isinstance(c, (DeepSeekClient, OpenAICompatibleLLMClient)) and not c.is_configured)
        ]

        if not candidates:
            return await self._build_local_self_reply(
                question=cleaned,
                trading_mode=trading_mode,
                active_bots_count=active_bots_count,
                market_news_summary=market_news_summary,
            )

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
                res = await self._try_single_llm(llm, context_prompt=context_prompt)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                est_tokens = max(10.0, len(res.answer) / 1.8)
                tps = round(est_tokens / max(elapsed_ms / 1000.0, 0.001), 1)
                return XiaoLingReply(
                    answer=res.answer,
                    model=res.model,
                    provider=res.provider,
                    llm_tokens_used=res.llm_tokens_used,
                    latency_ms=elapsed_ms,
                    tokens_per_sec=tps,
                    tool_calls_executed=res.tool_calls_executed,
                    blocked_write_attempts=res.blocked_write_attempts,
                    disclaimer=res.disclaimer,
                )
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                logger.warning(
                    "xiaoling_provider_failover",
                    provider=getattr(getattr(llm, "config", None), "provider", "unknown"),
                    error_type=type(exc).__name__,
                )
                continue

        logger.warning("xiaoling_chat_fallback", error_type=type(last_err).__name__ if last_err else "Unknown")
        return await self._build_local_self_reply(
            question=cleaned,
            trading_mode=trading_mode,
            active_bots_count=active_bots_count,
            market_news_summary=market_news_summary,
        )
