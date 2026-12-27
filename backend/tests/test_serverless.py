"""The Vercel entry point: no fixed port, and settings that come from Vercel's own variables."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def deployed(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ | {
        "VERCEL": "1",
        "VERCEL_PROJECT_PRODUCTION_URL": "twiggy.test",
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'vercel.db').as_posix()}",
        "PORT": "9",  # nothing listens here, so Genie cannot be calling a local port
        "LLM_BASE_URL": "http://127.0.0.1:9/v1",
        "LLM_API_KEY": "",
        "STREAM_SECONDS": "1",
    }
    command = [sys.executable, "-m", "uvicorn", "app:app", "--port", str(port)]
    server = subprocess.Popen(command, cwd=ROOT, env=env, stderr=subprocess.DEVNULL)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20, verify=False)
    try:
        for _ in range(100):
            try:
                client.get("/healthz").raise_for_status()
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        yield client
    finally:
        client.close()
        server.terminate()
        server.wait()


def test_genie_reaches_its_tools_without_a_port(deployed):
    token = deployed.post("/api/eval/token", json={"diet": "veg"}).json()["token"]
    reply = deployed.post(
        "/api/chat",
        json={"message": "something nice"},  # answered in code, after reading the cart over MCP
        headers={"Authorization": f"Bearer {token}"},
    )
    assert '"kind": "question"' in reply.text


def test_session_cookie_is_secure_behind_vercels_https(deployed):
    signup = {
        "email": "vercel@example.com",
        "password": "local-test-only",
        "name": "Asha",
        "diet": "veg",
        "address": "12 Test Street",
        "city": "Pune",
    }
    reply = deployed.post("/api/auth/signup", json=signup)
    assert reply.status_code == 201
    assert "Secure" in reply.headers["set-cookie"]


def test_an_empty_model_key_is_an_answer_not_a_dropped_stream(deployed):
    token = deployed.post("/api/eval/token", json={}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    reply = deployed.post("/api/chat", json={"message": "a masala dosa"}, headers=headers)
    assert '"kind": "error"' in reply.text


def test_tracking_streams_end_before_the_host_cuts_them(deployed):
    token = deployed.post("/api/eval/token", json={}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    reply = deployed.get("/api/orders/stream", headers=headers)  # returns only if it ends
    assert reply.text.startswith("id: ")


def test_a_missing_database_is_named_at_startup():
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    run = subprocess.run(
        [sys.executable, "-c", "import app"], cwd=ROOT, env=env, capture_output=True, text=True
    )
    assert "DATABASE_URL is not set" in run.stderr
