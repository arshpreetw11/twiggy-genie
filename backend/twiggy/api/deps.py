"""Shared request dependencies: who is calling, and with what kind of token."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from twiggy.db import session_scope
from twiggy.domain.errors import DomainError
from twiggy.models import User
from twiggy.services import auth

SESSION_COOKIE = "twiggy_session"


def _db() -> Iterator[Session]:
    with session_scope() as db:
        yield db


# scope="function" commits before the response is sent, so a client that has its answer can
# rely on the write being visible to its next request.
Db = Annotated[Session, Depends(_db, scope="function")]


@dataclass(frozen=True)
class Caller:
    user_id: str
    token: str
    token_id: str
    kind: str


def caller_from(request: Request) -> Caller:
    """Accept the browser's session cookie or an Authorization: Bearer header."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    token = value.strip() if scheme.lower() == "bearer" else request.cookies.get(SESSION_COOKIE)
    if token:
        with session_scope() as db:
            row = auth.authenticate(db, token)
            if row is not None:
                return Caller(row.user_id, token, row.id, row.kind)
    raise DomainError("UNAUTHENTICATED", "Log in first.", status=401)


Authed = Annotated[Caller, Depends(caller_from)]


def current_user(caller: Authed, db: Db) -> User:
    return db.get_one(User, caller.user_id)


CurrentUser = Annotated[User, Depends(current_user)]


def account_owner(caller: Authed, db: Db) -> User:
    """Only a signed-in browser may change the profile or mint tokens.

    MCP tokens live in third-party assistants. A misled assistant must not be able to remove an
    allergen, change the address or create more tokens.
    """
    if caller.kind != "session":
        raise DomainError("SESSION_REQUIRED", "Do this from the Twiggy web app.", status=403)
    return db.get_one(User, caller.user_id)


AccountOwner = Annotated[User, Depends(account_owner)]
