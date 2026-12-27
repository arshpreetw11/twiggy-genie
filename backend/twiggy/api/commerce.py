"""REST view of the commerce services: search, menus, cart, orders and live order updates."""

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator
from typing import Annotated

import anyio.to_thread
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from twiggy.api.deps import Authed, CurrentUser, Db
from twiggy.config import get_settings
from twiggy.db import session_scope
from twiggy.domain.errors import DomainError
from twiggy.domain.guardrails import Diet
from twiggy.models import Order, OrderEvent, User
from twiggy.schemas import CartOut, HistoryOut, MenuResult, OrderOut, PreviewOut, SearchResult
from twiggy.services import carts, catalog, orders, suggestions

router = APIRouter(prefix="/api")


@router.get("/restaurants")
def search(
    user: CurrentUser,
    db: Db,
    query: str | None = None,
    cuisine: str | None = None,
    veg: bool = False,
    diet: Diet | None = None,
    max_price: Annotated[int | None, Query(ge=1)] = None,
    min_rating: Annotated[float | None, Query(ge=0, le=5)] = None,
    max_eta_minutes: Annotated[int | None, Query(ge=1)] = None,
    min_spice: Annotated[int | None, Query(ge=0, le=5)] = None,
    max_spice: Annotated[int | None, Query(ge=0, le=5)] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 20,
) -> SearchResult:
    wanted = catalog.SearchQuery(
        query=query,
        cuisine=cuisine,
        diet="veg" if veg and diet != "jain" else diet,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        min_spice=min_spice,
        max_spice=max_spice,
        limit=limit,
    )
    return catalog.search(db, user, wanted, carts.load(db, user))


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user: CurrentUser, db: Db) -> MenuResult:
    return catalog.menu(db, user, restaurant_id, cart=carts.load(db, user))


@router.get("/suggestions")
def suggest(user: CurrentUser, db: Db) -> dict[str, str | list[str]]:
    meal, cuisines = suggestions.ideas(db, user)
    usuals = [u.name for u in orders.history(db, user).usuals if u.orderable]
    return {"meal": meal, "cuisines": cuisines, "usuals": usuals[:2]}


class CartAdd(BaseModel):
    dish_id: str
    quantity: int = Field(1, ge=1, le=50)
    replace_cart: bool = False


class CartSet(BaseModel):
    quantity: int = Field(ge=0, le=50)


@router.get("/cart")
def view_cart(user: CurrentUser, db: Db) -> CartOut:
    return carts.render(user, carts.load(db, user))


@router.post("/cart/items")
def add_item(body: CartAdd, user: CurrentUser, db: Db) -> CartOut:
    cart = carts.add(db, user, body.dish_id, body.quantity, replace_cart=body.replace_cart)
    return carts.render(user, cart)


@router.put("/cart/items/{dish_id}")
def set_item(dish_id: str, body: CartSet, user: CurrentUser, db: Db) -> CartOut:
    return carts.render(user, carts.set_quantity(db, user, dish_id, body.quantity))


@router.post("/orders/preview")
def preview(user: CurrentUser, db: Db) -> PreviewOut:
    return orders.preview(db, user)


class PlaceIn(BaseModel):
    confirmation_id: str = Field(max_length=80)


@router.post("/orders", status_code=201)
def place(body: PlaceIn, caller: Authed) -> OrderOut:
    with session_scope() as db:
        outcome = orders.place(db, db.get_one(User, caller.user_id), body.confirmation_id)
    if isinstance(outcome, DomainError):  # raised only after its second confirmation is saved
        raise outcome
    return outcome


@router.get("/orders")
def order_history(user: CurrentUser, db: Db) -> HistoryOut:
    return orders.history(db, user)


@router.get("/orders/stream")
async def stream(request: Request, caller: Authed) -> StreamingResponse:
    """Server-sent events: one message per order status change, from now on.

    A host may cut long requests. The browser then reconnects with the id of the last event it
    saw, so nothing that happened in between is lost.

    It reads the events table instead of an in-process bus, so it also works when the simulator
    runs in another replica.
    """

    def newest() -> int:
        with session_scope() as db:
            return db.scalar(select(func.max(OrderEvent.id))) or 0

    def since(last: int) -> tuple[int, list[str]]:
        with session_scope() as db:
            rows = db.scalars(
                select(OrderEvent)
                .join(Order, Order.id == OrderEvent.order_id)
                .where(Order.user_id == caller.user_id, OrderEvent.id > last)
                .order_by(OrderEvent.id)
            ).all()
            user = db.get_one(User, caller.user_id)
            out = []
            for row in rows:
                order = orders.render(orders.find(db, user, row.order_id))
                data = {"status": row.status, "order": order.model_dump(mode="json")}
                out.append(f"id: {row.id}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n")
            return (rows[-1].id if rows else last), out

    async def events() -> AsyncIterator[str]:
        seen = request.headers.get("last-event-id", "")
        last = int(seen) if seen.isdecimal() else await anyio.to_thread.run_sync(newest)
        yield f"id: {last}\n: connected\n\n"
        quiet = 0
        limit = get_settings().stream_seconds
        ends = time.monotonic() + limit if limit else math.inf
        while time.monotonic() < ends and not await request.is_disconnected():
            last, messages = await anyio.to_thread.run_sync(since, last)
            for message in messages:
                yield message
            quiet = 0 if messages else quiet + 1
            if quiet and quiet % 15 == 0:
                yield ": keep-alive\n\n"  # stops proxies closing an idle connection
            await asyncio.sleep(1)

    return StreamingResponse(events(), media_type="text/event-stream")


@router.get("/orders/{order_id}")
def track(order_id: str, user: CurrentUser, db: Db) -> OrderOut:
    return orders.render(orders.find(db, user, order_id))


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user: CurrentUser, db: Db) -> OrderOut:
    return orders.cancel(db, user, order_id)
