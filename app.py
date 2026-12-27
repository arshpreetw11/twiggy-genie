"""Entry point for Vercel, which looks for `app` here. Elsewhere, run twiggy.main:create_app."""

import os
import sys
from pathlib import Path

# The same defaults render.yaml sets. Project settings on Vercel override them.
DEFAULTS = {
    "LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "LLM_MODEL": "gemini-3.5-flash-lite",
    "LLM_FALLBACK_MODELS": "gemini-2.5-flash,gemini-3.1-flash-lite",
    "LLM_REASONING_EFFORT": "low",
    "LLM_TIMEOUT_SECONDS": "15",
    "STREAM_SECONDS": "55",
}
for name, value in DEFAULTS.items():
    os.environ.setdefault(name, value)

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError("DATABASE_URL is not set. Connect a Postgres database to this project.")

sys.path.insert(0, str(Path(__file__).parent / "backend"))

from twiggy.main import create_app  # noqa: E402

app = create_app()
