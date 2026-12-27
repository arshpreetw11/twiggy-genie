"""Accounts, tokens and the order lifecycle over REST."""

import json
import secrets
import time
from datetime import timedelta

import httpx
import pytest
from conftest import PLAIN


@pytest.fixture
def signup(base_url):
    def make(**changes):
        body = {
            "email": f"{secrets.token_hex(6)}@example.com",
            "password": "correct horse",
            "name": "Asha",
            "diet": "veg",
            "allergens": ["peanuts"],
            "budget": 400,
            "address": "12 Park Road",
            "city": "Bengaluru",
            "locality": "Indiranagar",
        } | changes
        client = httpx.Client(base_url=base_url, timeout=20, verify=PLAIN)
        return client, client.post("/api/auth/signup", json=body), body

    return make


def test_signup_login_logout(base_url, signup):
    client, response, body = signup()
    assert response.status_code == 201
    assert "httponly" in response.headers["set-cookie"].lower()
    me = client.get("/api/me").json()
    assert me["allergens"] == ["peanut"]
    assert me["address"] == "12 Park Road, Indiranagar, Bengaluru"

    fresh = httpx.Client(base_url=base_url, timeout=20, verify=PLAIN)
    credentials = {"email": body["email"].upper(), "password": body["password"]}
    assert fresh.post("/api/auth/login", json=credentials).status_code == 200
    stolen = fresh.cookies["twiggy_session"]
    assert fresh.post("/api/auth/logout").status_code == 204
    bearer = {"Authorization": f"Bearer {stolen}"}
    assert httpx.get(f"{base_url}/api/me", headers=bearer, verify=PLAIN).status_code == 401


def test_password_is_hashed(signup):
    from sqlalchemy import select

    from twiggy.db import session_scope
    from twiggy.models import ApiToken, User

    client, _, body = signup()
    with session_scope() as db:
        user = db.scalar(select(User).where(User.email == body["email"]))
        assert user.password_hash.startswith("$argon2id$")
        stored = db.scalar(select(ApiToken.token_hash).where(ApiToken.user_id == user.id))
        assert stored != client.cookies["twiggy_session"]


def test_signup_rejects_bad_input(signup):
    _, _, body = signup()
    assert signup(email=body["email"])[1].status_code == 409
    for bad in (
        {"password": "short"},
        {"email": "nope"},
        {"diet": "keto"},
        {"city": "Paris"},
        {"locality": "Bandra West"},
        {"budget": 0},
    ):
        assert signup(**bad)[1].status_code == 422, bad


def test_login_is_throttled(base_url, signup):
    _, _, body = signup()
    wrong = {"email": body["email"], "password": "wrong password"}
    codes = [
        httpx.post(f"{base_url}/api/auth/login", json=wrong, verify=PLAIN).status_code
        for _ in range(9)
    ]
    assert codes == [401] * 8 + [429]


def test_mcp_token_can_order_but_not_change_the_account(base_url, signup):
    client, _, _ = signup()
    made = client.post("/api/tokens", json={"label": "Cursor"}).json()
    headers = {"Authorization": f"Bearer {made['token']}"}
    mcp = httpx.Client(base_url=base_url, headers=headers, timeout=20, verify=PLAIN)
    assert mcp.get("/api/cart").status_code == 200
    profile = {"name": "x", "diet": "nonveg", "address": "221B Baker Street", "city": "Pune"}
    assert mcp.put("/api/me", json=profile).status_code == 403
    assert mcp.post("/api/tokens", json={}).status_code == 403
    assert mcp.post("/api/chat", json={"message": "hi"}).status_code == 403
    assert client.delete(f"/api/tokens/{made['id']}").status_code == 204
    assert mcp.get("/api/cart").status_code == 401


def test_profile_change_voids_a_pending_confirmation(signup):
    client, _, body = signup()
    client.post("/api/cart/items", json={"dish_id": "D0001"}).raise_for_status()
    confirmation = client.post("/api/orders/preview").json()["confirmation_id"]
    profile = {k: body[k] for k in ("name", "diet", "budget", "city")}
    client.put("/api/me", json=profile | {"address": "99 New Street"}).raise_for_status()
    response = client.post("/api/orders", json={"confirmation_id": confirmation})
    assert response.json()["error"]["code"] == "CART_CHANGED"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500}, 200),
        ({"diet": "eggetarian", "allergens": ["Peanuts"], "city": "bangalore"}, 200),
        ({"diet": "non-veg", "allergens": [], "city": "Delhi", "budget": None}, 200),
        ({"diet": "veg", "allergens": [], "city": "Atlantis"}, 422),
        ({"diet": "carnivore", "allergens": [], "city": "Pune"}, 422),
    ],
)
def test_eval_token_contract(base_url, body, status):
    response = httpx.post(f"{base_url}/api/eval/token", json=body, timeout=20, verify=PLAIN)
    assert response.status_code == status
    if status == 200:
        assert set(response.json()) == {"token"}


def _place(user):
    user.ok("add_to_cart", dish_id="D0001")
    return user.ok("place_order", confirmation_id=user.ok("preview_order")["confirmation_id"])


def _age(order_id, seconds):
    """Pretend the order was placed earlier by shifting its schedule."""
    from datetime import datetime

    from twiggy.db import session_scope
    from twiggy.models import Order

    with session_scope() as db:
        order = db.get_one(Order, order_id)
        order.schedule = {
            status: (datetime.fromisoformat(at) - timedelta(seconds=seconds)).isoformat()
            for status, at in order.schedule.items()
        }


def test_simulator_drives_the_whole_lifecycle(new_user):
    user = new_user()
    order_id = _place(user)["order_id"]
    assert user.ok("track_order")["status"] == "PLACED"
    _age(order_id, 61)
    assert user.ok("track_order")["status"] == "ACCEPTED"
    _age(order_id, 60)
    assert user.ok("track_order")["status"] == "PREPARING"
    assert user.error("cancel_order")["code"] == "NOT_CANCELLABLE"
    _age(order_id, 100_000)
    done = user.ok("track_order")
    assert [e["status"] for e in done["events"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]


def test_a_read_that_loses_the_race_to_the_ticker_is_still_current(new_user):
    from twiggy.db import session_scope, utcnow
    from twiggy.models import Order, OrderEvent
    from twiggy.services import orders

    order_id = _place(new_user())["order_id"]
    with session_scope() as db:
        order = db.get_one(Order, order_id)
        assert len(order.events) == 1
        # Behind this session's back, as another process would.
        table = Order.__table__
        db.connection().execute(
            table.update().where(table.c.id == order_id).values(status="ACCEPTED")
        )
        db.add(OrderEvent(order_id=order_id, status="ACCEPTED", at=utcnow()))
        db.flush()
        orders.advance(db, order, utcnow() + timedelta(seconds=61))
        assert order.status == "ACCEPTED"
        assert [e.status for e in orders.render(order).events] == ["PLACED", "ACCEPTED"]


def test_status_changes_are_pushed(new_user):
    user = new_user()
    order_id = _place(user)["order_id"]
    with user.rest.stream("GET", "/api/orders/stream") as stream:
        lines = stream.iter_lines()
        assert next(line for line in lines if not line.startswith("id: ")) == ": connected"
        _age(order_id, 61)  # only the background simulator can move it from here
        started = time.monotonic()
        data = next(line for line in lines if line.startswith("data: "))
    assert '"status": "ACCEPTED"' in data
    assert time.monotonic() - started < 10
    assert user.rest.get(f"/api/orders/{order_id}").json()["status"] == "ACCEPTED"


def test_usuals_come_from_past_orders(new_user):
    user = new_user()
    _place(user)
    _place(user)
    usual = user.ok("get_order_history", restaurant="Chaat Hub")["usuals"][0]
    assert (usual["dish_id"], usual["times_ordered"], usual["orderable"]) == ("D0001", 2, True)
    assert user.ok("get_order_history", restaurant="Nowhere")["usuals"] == []


def test_rest_filters_match_mcp(new_user):
    user = new_user()
    params = {"cuisine": "Chinese", "veg": True, "max_price": 300, "limit": 5}
    assert user.rest.get("/api/restaurants", params=params).json() == user.ok(
        "search_restaurants", **params
    )


def test_tracking_resumes_after_a_dropped_connection(new_user):
    """Serverless hosts cut long streams. Events from the gap must still arrive."""
    user = new_user()
    order_id = _place(user)["order_id"]
    with user.rest.stream("GET", "/api/orders/stream", headers={"Last-Event-ID": "0"}) as stream:
        blocks = []
        for line in stream.iter_lines():
            blocks.append(line)
            if line.startswith("data: "):
                break
    assert json.loads(blocks[-1][6:])["order"]["order_id"] == order_id
    assert blocks[-2].startswith("id: ")
