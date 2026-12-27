"""A real server on a real port, so tests cover HTTP, auth and the MCP transport together.

Set TEST_DATABASE_URL to run the same suite against Postgres.
"""

import asyncio
import json
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

DATA = Path(__file__).resolve().parents[2] / "data"
DISHES = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text("utf-8"))}


PLAIN = False  # the test server is plain HTTP, and building a TLS context is slow on Windows


def pick(**want: Any) -> dict[str, Any]:
    """First dish matching the given fields. Restaurant fields: city, is_open, cuisine."""
    for d in DISHES:
        r = RESTAURANTS[d["restaurant_id"]]
        row = {**d, "city": r["city"], "is_open": r["is_open"], "cuisine": r["cuisine"]}
        if all(
            (v in row["allergens"]) if k == "allergen" else row[k] == v for k, v in want.items()
        ):
            return row
    raise LookupError(want)


@pytest.fixture(scope="session")
def base_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    database = f"sqlite:///{(tmp_path_factory.mktemp('db') / 'test.db').as_posix()}"
    os.environ |= {
        "DATABASE_URL": os.environ.get("TEST_DATABASE_URL", database),
        "PORT": str(port),
        "LLM_BASE_URL": "http://127.0.0.1:9/v1",  # tests must never reach a model
        "SIM_ACCEPT_SECONDS": "60",
        "SIM_PREPARE_SECONDS": "120",
    }
    from twiggy.main import create_app

    server = uvicorn.Server(uvicorn.Config(create_app(), port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.05)
    yield url
    server.should_exit = True
    thread.join(timeout=10)


class McpUser:
    """A fresh user driven through the official MCP client."""

    def __init__(self, base_url: str, token: str) -> None:
        self.base_url, self.token = base_url, token
        self.rest = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
            verify=PLAIN,
        )

    def session(self, work: Callable[[Client], Any]) -> Any:
        async def go() -> Any:
            headers = {"Authorization": f"Bearer {self.token}"}
            async with httpx2.AsyncClient(headers=headers, timeout=20, verify=PLAIN) as http:
                transport = streamable_http_client(f"{self.base_url}/mcp", http_client=http)
                async with Client(transport) as client:
                    return await work(client)

        return asyncio.run(go())

    def raw(self, tool: str, **args: Any) -> Any:
        return self.session(lambda c: c.call_tool(tool, args))

    def ok(self, tool: str, **args: Any) -> dict[str, Any]:
        result = self.raw(tool, **args)
        assert not result.is_error, result.content[0].text
        return result.structured_content

    def error(self, tool: str, **args: Any) -> dict[str, Any]:
        result = self.raw(tool, **args)
        assert result.is_error, f"{tool} should have failed: {result.structured_content}"
        return json.loads(result.content[0].text)["error"]


@pytest.fixture
def new_user(base_url: str) -> Callable[..., McpUser]:
    def make(**profile: Any) -> McpUser:
        body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500} | profile
        response = httpx.post(f"{base_url}/api/eval/token", json=body, timeout=20, verify=PLAIN)
        assert response.status_code == 200, response.text
        return McpUser(base_url, response.json()["token"])

    return make
