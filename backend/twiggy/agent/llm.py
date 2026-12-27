"""Streaming chat completions from any OpenAI-compatible provider."""

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from openai import APIConnectionError, AsyncOpenAI, InternalServerError, RateLimitError

from twiggy.config import get_settings

log = logging.getLogger("uvicorn.error")

# Worth trying another model for: overloaded, rate limited, unreachable or timed out.
_BUSY = (APIConnectionError, InternalServerError, RateLimitError)
_REST_SECONDS = 60  # how long a busy model is tried last
_PAUSE_SECONDS = 8  # wait before asking again when a per-minute limit was hit


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""
    # Provider data to send back as it came. Gemini rejects a tool call without its signature.
    extra_content: dict[str, Any] | None = None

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
        self._models = [s.llm_model, *s.llm_fallback_models.replace(",", " ").split()]
        self._busy_until = dict.fromkeys(self._models, 0.0)
        if not s.llm_api_key:
            log.error("LLM_API_KEY is empty, so Genie cannot answer. The MCP tools still work.")
        self._client = AsyncOpenAI(
            base_url=s.llm_base_url,
            api_key=s.llm_api_key or "missing",  # the client refuses to start without one
            timeout=s.llm_timeout_seconds,
            max_retries=2 if len(self._models) == 1 else 0,
        )

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[str | Completion]:
        """Yield text as it arrives, then one Completion with the whole result.

        If a model is busy, the next one takes over, unless the user has already seen some text.
        If none could answer and a rate limit was the reason, all are tried once more after a pause.
        """
        order = self._in_order()
        limited = False
        for attempt, model in enumerate([*order, *order], start=1):
            if attempt == len(order) + 1:
                await asyncio.sleep(_PAUSE_SECONDS)
            started = False
            try:
                async for part in self._stream(model, messages, tools):
                    started = True
                    yield part
                return
            except _BUSY as exc:
                self._busy_until[model] = time.monotonic() + _REST_SECONDS
                log.warning("Model %s is unavailable: %s", model, type(exc).__name__)
                limited = limited or isinstance(exc, RateLimitError)
                out_of_options = attempt == 2 * len(order) or (
                    attempt == len(order) and not limited
                )
                if started or out_of_options:
                    raise

    def _in_order(self) -> list[str]:
        """The configured order, with models that were busy a moment ago last."""
        now = time.monotonic()
        return sorted(self._models, key=lambda m: self._busy_until[m] > now)

    async def _stream(
        self, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[str | Completion]:
        s = get_settings()
        extra: dict[str, Any] = {}
        if s.llm_reasoning_effort:
            extra["reasoning_effort"] = s.llm_reasoning_effort
        stream = await self._client.chat.completions.create(  # type: ignore[call-overload]
            model=model,
            messages=messages,
            tools=tools,
            temperature=0.1,
            max_tokens=s.llm_max_tokens,
            stream=True,
            stream_options={"include_usage": True},
            **extra,
        )
        done = Completion()
        calls: list[ToolCall] = []
        open_calls: dict[int, ToolCall] = {}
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
                call = open_calls.get(part.index)
                # Some providers give every parallel call index 0, so a new id is a new call.
                if call is None or (part.id and part.id != call.id):
                    call = ToolCall(id=part.id or f"call_{len(calls)}", name="")
                    open_calls[part.index] = call
                    calls.append(call)
                if kept := (part.model_extra or {}).get("extra_content"):
                    call.extra_content = kept
                if part.function:
                    call.name += part.function.name or ""
                    call.arguments += part.function.arguments or ""
        done.text = re.sub(r"<think>.*?(</think>|$)", "", done.text, flags=re.DOTALL).strip()
        done.tool_calls = calls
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
