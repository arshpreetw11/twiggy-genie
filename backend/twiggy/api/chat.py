"""Genie over HTTP: one streamed turn per request, with the conversation stored per user."""

import json
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Any

import anyio.to_thread
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from twiggy.agent.genie import Context, State, Turn
from twiggy.agent.llm import shared_model
from twiggy.agent.tools import connect
from twiggy.api.deps import Authed, Caller, CurrentUser, Db
from twiggy.config import get_settings
from twiggy.db import session_scope, utcnow
from twiggy.domain.errors import DomainError
from twiggy.models import ChatSession, User
from twiggy.services import orders, suggestions

router = APIRouter(prefix="/api")

_TURNS_PER_MINUTE = 30
_recent: dict[str, deque[float]] = defaultdict(deque)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    session_id: str | None = None


def _rate_limit(user_id: str) -> None:
    """Each turn costs model tokens, so one account cannot run up an unbounded bill."""
    turns = _recent[user_id]
    now = time.monotonic()
    while turns and turns[0] < now - 60:
        turns.popleft()
    if len(turns) >= _TURNS_PER_MINUTE:
        raise DomainError("SLOW_DOWN", "Too many messages. Wait a minute.", status=429)
    turns.append(now)


def _open(caller: Caller, session_id: str | None) -> tuple[str, State, list[Any], Context]:
    with session_scope() as db:
        user = db.get_one(User, caller.user_id)
        chat = db.get(ChatSession, session_id) if session_id else None
        if chat is None:
            chat = ChatSession(user_id=user.id, state={}, messages=[])
            db.add(chat)
            db.flush()
        elif chat.user_id != user.id:
            raise DomainError("CHAT_NOT_FOUND", "No such chat.", status=404)
        meal, cuisines = suggestions.ideas(db, user)
        usuals = [u for u in orders.history(db, user).usuals if u.orderable]
        context = Context(
            profile={
                "diet": user.diet,
                "allergens": user.allergens,
                "city": user.city,
                "budget": user.budget,
            },
            meal=meal,
            cuisines=cuisines,
            usual=usuals[0].name if usuals else None,
        )
        return chat.id, State.load(chat.state), list(chat.messages), context


def _save(chat_id: str, state: State, messages: list[Any]) -> None:
    with session_scope() as db:
        chat = db.get_one(ChatSession, chat_id)
        chat.state, chat.messages, chat.updated_at = state.dump(), messages[-60:], utcnow()


@router.post("/chat")
async def chat(body: ChatIn, caller: Authed, request: Request) -> StreamingResponse:
    if caller.kind == "mcp":
        raise DomainError("SESSION_REQUIRED", "MCP tokens cannot use Genie.", status=403)
    _rate_limit(caller.user_id)
    chat_id, state, history, context = await anyio.to_thread.run_sync(
        _open, caller, body.session_id
    )

    async def events() -> AsyncIterator[str]:
        def send(event: dict[str, Any]) -> str:
            return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        yield send({"type": "session", "session_id": chat_id})
        app = request.app if get_settings().mcp_in_process else None
        async with connect(caller.token, app) as box:
            turn = Turn(box, shared_model(), state, history, context, body.message)
            async for event in turn.run():
                if event["type"] == "message":  # save before the client can send the next turn
                    said = {"role": "user", "content": body.message}
                    reply = {"role": "assistant", "content": turn.reply, "kind": turn.kind}
                    await anyio.to_thread.run_sync(
                        _save, chat_id, turn.state, [*history, said, reply]
                    )
                yield send(event)

    return StreamingResponse(events(), media_type="text/event-stream")


@router.get("/chat/latest")
def latest(user: CurrentUser, db: Db) -> dict[str, Any]:
    """The most recent conversation, so a page reload does not lose it."""
    chat = db.scalar(
        select(ChatSession)
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc())
        .limit(1)
    )
    return {"session_id": chat.id, "messages": chat.messages} if chat else {"messages": []}
