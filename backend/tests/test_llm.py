"""What the model client keeps from a provider's stream."""

import asyncio
import json

import httpx
from openai import AsyncOpenAI

from twiggy.agent.genie import _assistant_message
from twiggy.agent.llm import Completion, Model


def _stream(*deltas):
    chunks = [
        {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m"}
        | {"choices": [{"index": 0, "delta": d, "finish_reason": None}]}
        for d in deltas
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    reply = httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
    model = Model()
    model._client = AsyncOpenAI(
        base_url="http://model.test/v1",
        api_key="test",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _: reply)),
    )

    async def last():
        return [part async for part in model.complete([], [])][-1]

    done = asyncio.run(last())
    assert isinstance(done, Completion)
    return done


def _call(index, id=None, name=None, arguments="", **extra):
    return {"index": index, "id": id, "function": {"name": name, "arguments": arguments}, **extra}


def test_thought_signatures_go_back_to_the_provider():
    signature = {"google": {"thought_signature": "abc"}}
    done = _stream({"tool_calls": [_call(0, "a", "view_cart", "{}", extra_content=signature)]})
    assert _assistant_message(done)["tool_calls"][0]["extra_content"] == signature


def test_other_providers_get_no_extra_field():
    done = _stream({"tool_calls": [_call(0, "a", "view_cart", "{}")]})
    assert "extra_content" not in _assistant_message(done)["tool_calls"][0]


def test_split_arguments_are_joined():
    done = _stream(
        {"tool_calls": [_call(0, "a", "get_menu", '{"restaurant')]},
        {"tool_calls": [_call(0, None, None, '_id": "R001"}')]},
    )
    assert [c.parsed() for c in done.tool_calls] == [{"restaurant_id": "R001"}]


def test_parallel_calls_that_share_an_index_stay_apart():
    done = _stream(
        {"tool_calls": [_call(0, "a", "view_cart", "{}"), _call(0, "b", "track_order", "{}")]}
    )
    assert [c.name for c in done.tool_calls] == ["view_cart", "track_order"]
