"""Streaming chat completions from any OpenAI-compatible provider."""

import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from openai import AsyncOpenAI

from twiggy.config import get_settings


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""

    def parsed(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self.arguments or "{}")
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None


@dataclass
class Completion:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


class Model:
    def __init__(self) -> None:
        s = get_settings()
        self._client = AsyncOpenAI(
            base_url=s.llm_base_url,
            api_key=s.llm_api_key,
            timeout=s.llm_timeout_seconds,
            max_retries=1,
        )

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[str | Completion]:
        """Yield text as it arrives, then one Completion with the whole result."""
        s = get_settings()
        extra: dict[str, Any] = {}
        if s.llm_reasoning_effort:
            extra["reasoning_effort"] = s.llm_reasoning_effort
        stream = await self._client.chat.completions.create(  # type: ignore[call-overload]
            model=s.llm_model,
            messages=messages,
            tools=tools,
            temperature=0.1,
            max_tokens=s.llm_max_tokens,
            stream=True,
            stream_options={"include_usage": True},
            **extra,
        )
        done = Completion()
        calls: dict[int, ToolCall] = {}
        async for chunk in stream:
            if chunk.usage:
                done.tokens_in = chunk.usage.prompt_tokens
                done.tokens_out = chunk.usage.completion_tokens
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                done.text += delta.content
                yield delta.content
            for part in delta.tool_calls or []:
                call = calls.setdefault(part.index, ToolCall(id=part.id or "", name=""))
                call.id = part.id or call.id or f"call_{part.index}"
                if part.function:
                    call.name += part.function.name or ""
                    call.arguments += part.function.arguments or ""
        done.text = re.sub(r"<think>.*?(</think>|$)", "", done.text, flags=re.DOTALL).strip()
        done.tool_calls = [calls[i] for i in sorted(calls)]
        yield done


@lru_cache
def shared_model() -> Model:
    """One client per process: it pools connections, and TLS setup alone can take a second."""
    return Model()


def cost_of(tokens_in: int, tokens_out: int) -> float:
    s = get_settings()
    return (
        tokens_in * s.llm_price_in_per_million + tokens_out * s.llm_price_out_per_million
    ) / 1_000_000
