"""What the model client keeps from a provider's stream."""

import asyncio
import json

import httpx
import pytest
from openai import AsyncOpenAI, OpenAIError

from twiggy.agent.genie import _assistant_message
from twiggy.agent.llm import Completion, Model
from twiggy.config import get_settings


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


@pytest.fixture
def two_models(monkeypatch):
    """A client with a fallback. `busy` holds the status each model fails with."""
    monkeypatch.setattr(get_settings(), "llm_model", "first")
    monkeypatch.setattr(get_settings(), "llm_fallback_models", "second")
    monkeypatch.setattr("twiggy.agent.llm._PAUSE_SECONDS", 0)
    model, busy, asked = Model(), {}, []
    chunk = {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m"}
    chunk["choices"] = [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]

    def answer(request):
        name = json.loads(request.content)["model"]
        asked.append(name)
        if name in busy:
            return httpx.Response(busy[name], json={"error": {"message": "busy"}})
        body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    async def ask():
        model._client = AsyncOpenAI(
            base_url="http://model.test/v1",
            api_key="test",
            max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
        )
        return [part async for part in model.complete([], [])]

    return lambda: asyncio.run(ask()), busy, asked


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_busy_model_hands_over_and_rests(two_models, status):
    ask, busy, asked = two_models
    busy["first"] = status
    assert ask()[-1].text == "hi"
    assert asked == ["first", "second"]
    ask()
    assert asked == ["first", "second", "second"]  # the busy one is not asked again yet


def test_a_rejected_request_is_not_retried_elsewhere(two_models):
    ask, busy, asked = two_models
    busy["first"] = 400
    with pytest.raises(OpenAIError):
        ask()
    assert asked == ["first"]


def test_all_models_busy_is_an_error(two_models):
    ask, busy, asked = two_models
    busy |= {"first": 503, "second": 503}
    with pytest.raises(OpenAIError):
        ask()
    assert asked == ["first", "second"]


def test_a_rate_limit_gets_a_second_round(two_models):
    ask, busy, asked = two_models
    busy |= {"first": 429, "second": 429}
    with pytest.raises(OpenAIError):
        ask()
    assert asked == ["first", "second"] * 2
