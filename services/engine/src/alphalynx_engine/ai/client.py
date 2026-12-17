"""多模型 OpenAI 兼容 LLM 异步客户端抽象（默认 DeepSeek，支持热切换 Qwen/GPT/Claude/本地模型）。

内置：
- 超时、指数退避重试与断路器（熔断恢复）
- Prompt/Completion Token 统计与纯 Decimal 美元成本计算
- Function Calling / Tool Calling 结构化接口（供小灵只读工具调用）
"""

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx
from alphalynx_shared.logging import get_logger
from alphalynx_shared.resilience import (
    AsyncCircuitBreaker,
    RetryPolicy,
    execute_with_resilience,
)
from alphalynx_shared.types import ZERO

logger = get_logger(__name__)

LLMProviderName = Literal[
    "deepseek",
    "qwen",
    "openai",
    "claude",
    "gemini",
    "glm",
    "kimi",
    "minimax",
    "siliconflow",
    "hunyuan",
    "baidu",
    "mimo",
    "agnes",
    "nvidia",
    "cohere",
    "together",
    "local",
]
_ONE_MILLION = Decimal("1000000")


@dataclass(frozen=True, slots=True)
class LLMProviderConfig:
    """后台可配置的 LLM 服务商与费用参数。"""

    provider: LLMProviderName = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    chat_model: str = "deepseek-chat"
    reasoner_model: str = "deepseek-reasoner"
    api_key: str = ""
    timeout_seconds: float = 20.0
    max_retries: int = 2
    input_cost_per_1m_usd: Decimal = Decimal("0.27")
    output_cost_per_1m_usd: Decimal = Decimal("1.10")
    reasoner_input_cost_per_1m_usd: Decimal = Decimal("0.55")
    reasoner_output_cost_per_1m_usd: Decimal = Decimal("2.19")


PROVIDER_PRESETS: dict[LLMProviderName, dict[str, Any]] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "chat_model": "deepseek-chat",
        "reasoner_model": "deepseek-reasoner",
        "input_cost_per_1m_usd": Decimal("0.27"),
        "output_cost_per_1m_usd": Decimal("1.10"),
        "reasoner_input_cost_per_1m_usd": Decimal("0.55"),
        "reasoner_output_cost_per_1m_usd": Decimal("2.19"),
    },
    "qwen": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "chat_model": "qwen-plus",
        "reasoner_model": "qwq-plus",
        "input_cost_per_1m_usd": Decimal("0.40"),
        "output_cost_per_1m_usd": Decimal("1.20"),
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "chat_model": "gpt-4o-mini",
        "reasoner_model": "o3-mini",
        "input_cost_per_1m_usd": Decimal("0.15"),
        "output_cost_per_1m_usd": Decimal("0.60"),
    },
    "claude": {
        "base_url": "https://api.anthropic.com/v1",
        "chat_model": "claude-3-7-sonnet-latest",
        "reasoner_model": "claude-3-7-sonnet-latest",
        "input_cost_per_1m_usd": Decimal("3.00"),
        "output_cost_per_1m_usd": Decimal("15.00"),
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "chat_model": "gemini-2.5-flash",
        "reasoner_model": "gemini-2.5-pro",
        "input_cost_per_1m_usd": Decimal("0.15"),
        "output_cost_per_1m_usd": Decimal("0.60"),
    },
    "glm": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "chat_model": "glm-4-plus",
        "reasoner_model": "glm-z1-air",
        "input_cost_per_1m_usd": Decimal("0.50"),
        "output_cost_per_1m_usd": Decimal("0.50"),
    },
    "kimi": {
        "base_url": "https://api.moonshot.cn/v1",
        "chat_model": "moonshot-v1-32k",
        "reasoner_model": "kimi-k2-0711-preview",
        "input_cost_per_1m_usd": Decimal("0.50"),
        "output_cost_per_1m_usd": Decimal("2.00"),
    },
    "minimax": {
        "base_url": "https://api.minimax.chat/v1",
        "chat_model": "MiniMax-Text-01",
        "reasoner_model": "MiniMax-M1",
        "input_cost_per_1m_usd": Decimal("0.20"),
        "output_cost_per_1m_usd": Decimal("1.10"),
    },
    "siliconflow": {
        "base_url": "https://api.siliconflow.cn/v1",
        "chat_model": "Qwen/Qwen2.5-72B-Instruct",
        "reasoner_model": "deepseek-ai/DeepSeek-R1",
        "input_cost_per_1m_usd": Decimal("0.20"),
        "output_cost_per_1m_usd": Decimal("0.80"),
    },
    "hunyuan": {
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "chat_model": "hunyuan-turbo",
        "reasoner_model": "hunyuan-t1",
        "input_cost_per_1m_usd": Decimal("0.30"),
        "output_cost_per_1m_usd": Decimal("0.90"),
    },
    "baidu": {
        "base_url": "https://qianfan.baidubce.com/v2",
        "chat_model": "ernie-4.0-turbo-8k",
        "reasoner_model": "deepseek-r1",
        "input_cost_per_1m_usd": Decimal("0.30"),
        "output_cost_per_1m_usd": Decimal("0.90"),
    },
    "mimo": {
        "base_url": "https://token-plan-cn.xiaomimimo.com/v1",
        "chat_model": "mimo-v2-flash",
        "reasoner_model": "mimo-v2-flash",
        "input_cost_per_1m_usd": Decimal("0.10"),
        "output_cost_per_1m_usd": Decimal("0.30"),
    },
    "agnes": {
        "base_url": "https://api.agnes.ai/v1",
        "chat_model": "agnes-chat",
        "reasoner_model": "agnes-reasoner",
        "input_cost_per_1m_usd": Decimal("0.20"),
        "output_cost_per_1m_usd": Decimal("0.80"),
    },
    "nvidia": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "chat_model": "meta/llama-3.3-70b-instruct",
        "reasoner_model": "deepseek-ai/deepseek-r1",
        "input_cost_per_1m_usd": Decimal("0.20"),
        "output_cost_per_1m_usd": Decimal("0.60"),
    },
    "cohere": {
        "base_url": "https://api.cohere.ai/compatibility/v1",
        "chat_model": "command-a-03-2025",
        "reasoner_model": "command-a-reasoning-08-2025",
        "input_cost_per_1m_usd": Decimal("0.50"),
        "output_cost_per_1m_usd": Decimal("1.50"),
    },
    "together": {
        "base_url": "https://api.together.xyz/v1",
        "chat_model": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "reasoner_model": "deepseek-ai/DeepSeek-R1",
        "input_cost_per_1m_usd": Decimal("0.30"),
        "output_cost_per_1m_usd": Decimal("0.90"),
    },
    "local": {
        "base_url": "http://localhost:11434/v1",
        "chat_model": "qwen3.5",
        "reasoner_model": "qwen3.5",
        "input_cost_per_1m_usd": ZERO,
        "output_cost_per_1m_usd": ZERO,
    },
}


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    """模型返回的单个只读工具调用请求。"""

    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LLMCompletionResult:
    """单次 LLM 调用完整回执（含文本、Token 消耗、美元成本、延迟与工具调用）。"""

    content: str
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: Decimal = ZERO
    latency_ms: int = 0
    tool_calls: tuple[LLMToolCall, ...] = ()


class LLMClientProtocol(Protocol):
    """LLM 对话接口协议，便于多模型切换与离线确定性测试。"""

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str: ...


class OpenAICompatibleLLMClient:
    """统一 OpenAI 兼容多模型客户端（支持 DeepSeek/Qwen/GPT/Claude 网关/Ollama/vLLM）。"""

    def __init__(
        self,
        config: LLMProviderConfig | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config or LLMProviderConfig()
        self._external_client = http_client
        self._breaker = AsyncCircuitBreaker(
            f"llm-{self._config.provider}",
            failure_threshold=5,
            recovery_timeout_seconds=30.0,
        )
        self._retry_policy = RetryPolicy(
            max_retries=self._config.max_retries,
            base_delay_seconds=0.3,
        )
        self.total_prompt_tokens: int = 0
        self.total_completion_tokens: int = 0
        self.total_cost_usd: Decimal = ZERO
        self._billing_blocked_until: float = 0.0

    @property
    def config(self) -> LLMProviderConfig:
        return self._config

    @property
    def is_configured(self) -> bool:
        return self._config.provider == "local" or bool(self._config.api_key.strip())

    def switch_provider(self, config: LLMProviderConfig) -> None:
        """后台热切换 LLM 提供商与模型参数（无需重启服务）。"""
        self._config = config
        self._breaker = AsyncCircuitBreaker(
            f"llm-{config.provider}",
            failure_threshold=5,
            recovery_timeout_seconds=30.0,
        )
        self._retry_policy = RetryPolicy(
            max_retries=config.max_retries,
            base_delay_seconds=0.3,
        )

    def estimate_cost(
        self,
        *,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> Decimal:
        """基于 Decimal 计算模型调用精确美元费用。"""
        is_reasoner = model == self._config.reasoner_model and (
            self._config.reasoner_model != self._config.chat_model
        )
        in_rate = (
            self._config.reasoner_input_cost_per_1m_usd
            if is_reasoner
            else self._config.input_cost_per_1m_usd
        )
        out_rate = (
            self._config.reasoner_output_cost_per_1m_usd
            if is_reasoner
            else self._config.output_cost_per_1m_usd
        )
        cost = (
            (Decimal(prompt_tokens) * in_rate) + (Decimal(completion_tokens) * out_rate)
        ) / _ONE_MILLION
        return cost.quantize(Decimal("0.00000001"))

    async def complete_detailed(
        self,
        *,
        messages: list[dict[str, Any]],
        temperature: float = 0.2,
        model_override: str | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMCompletionResult:
        """执行完整 Chat Completions 调用，统计 Token/成本并解析 tool_calls。"""
        if not self.is_configured:
            raise RuntimeError(f"{self._config.provider} API Key 未配置")
        if time.monotonic() < self._billing_blocked_until:
            raise RuntimeError(f"{self._config.provider} 余额/权限不足，已开启本地零消耗熔断冷却")

        chosen_model = model_override or self._config.chat_model
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self._config.api_key.strip():
            headers["Authorization"] = f"Bearer {self._config.api_key.strip()}"

        payload: dict[str, Any] = {
            "model": chosen_model,
            "temperature": temperature,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        t0 = time.perf_counter()

        async def _post() -> httpx.Response:
            if self._external_client is not None:
                resp = await self._external_client.post(url, headers=headers, json=payload)
            else:
                async with httpx.AsyncClient(timeout=self._config.timeout_seconds) as client:
                    resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code in (401, 402, 403):
                # 余额不足或密钥失效立即进入 1 小时本地熔断冷却，避免任何调用继续重连损耗
                self._billing_blocked_until = time.monotonic() + 3600.0
            resp.raise_for_status()
            return resp

        resp = await execute_with_resilience(
            _post,
            timeout_seconds=self._config.timeout_seconds,
            retry_policy=self._retry_policy,
            circuit_breaker=self._breaker,
            retry_exceptions=(httpx.TimeoutException, httpx.TransportError, OSError),
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        data = resp.json()

        usage = data.get("usage") or {}
        p_tok = int(usage.get("prompt_tokens") or 0)
        c_tok = int(usage.get("completion_tokens") or 0)
        t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
        cost = self.estimate_cost(model=chosen_model, prompt_tokens=p_tok, completion_tokens=c_tok)
        self.total_prompt_tokens += p_tok
        self.total_completion_tokens += c_tok
        self.total_cost_usd += cost

        choices = data.get("choices") or []
        msg = choices[0].get("message", {}) if choices else {}
        content = str(msg.get("content") or "").strip()

        parsed_tools: list[LLMToolCall] = []
        import json

        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args_dict = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                args_dict = {}
            parsed_tools.append(
                LLMToolCall(
                    call_id=str(tc.get("id") or ""),
                    name=str(fn.get("name") or ""),
                    arguments=args_dict,
                )
            )

        return LLMCompletionResult(
            content=content,
            provider=self._config.provider,
            model=chosen_model,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            cost_usd=cost,
            latency_ms=latency_ms,
            tool_calls=tuple(parsed_tools),
        )

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        """兼容 LLMClientProtocol 的简化纯文本对话接口。"""
        res = await self.complete_detailed(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
        return res.content


class DeepSeekClient(OpenAICompatibleLLMClient):
    """DeepSeek 默认客户端（保持原有构造函数参数向后兼容，内含 chat + reasoner 双模型）。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.deepseek.com/v1",
        model: str = "deepseek-chat",
        reasoner_model: str = "deepseek-reasoner",
        timeout_seconds: float = 20.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            LLMProviderConfig(
                provider="deepseek",
                base_url=base_url,
                chat_model=model,
                reasoner_model=reasoner_model,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
            ),
            http_client=http_client,
        )
