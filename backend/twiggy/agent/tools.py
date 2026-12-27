"""Genie's connection to the Twiggy MCP server, as an ordinary MCP client."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import TextContent

from twiggy.config import get_settings


@dataclass
class ToolResult:
    ok: bool
    data: dict[str, Any]  # the structured result, or the error's {code, message, details}


class Toolbox:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def specs(self, *, exclude: set[str]) -> list[dict[str, Any]]:
        """The server's own tool schemas in function-calling format."""
        listed = await self._client.list_tools()
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description or "",
                    "parameters": t.input_schema,
                },
            }
            for t in listed.tools
            if t.name not in exclude
        ]

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        result = await self._client.call_tool(name, args)
        if not result.is_error:
            return ToolResult(True, result.structured_content or {})
        text = "".join(c.text for c in result.content if isinstance(c, TextContent))
        try:
            return ToolResult(False, json.loads(text)["error"])
        except (json.JSONDecodeError, KeyError, TypeError):  # e.g. arguments failed the schema
            return ToolResult(False, {"code": "INVALID_ARGUMENTS", "message": text, "details": {}})


@asynccontextmanager
async def connect(token: str, app: Any = None) -> AsyncIterator[Toolbox]:
    """Open an MCP session as this user. With `app`, requests skip the network but not the checks:
    the token, the schemas and the protocol are the same."""
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
        transport=httpx2.ASGITransport(app) if app else None,
    ) as http:
        transport = streamable_http_client(get_settings().genie_mcp_url, http_client=http)
        async with Client(transport) as client:
            yield Toolbox(client)
