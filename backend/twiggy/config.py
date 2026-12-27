"""Runtime configuration. Every value can be overridden by an environment variable or .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: str = f"sqlite:///{(ROOT / 'twiggy.db').as_posix()}"
    data_dir: Path = ROOT / "data"
    web_dist: Path = ROOT / "web" / "dist"
    port: int = 8000
    public_url: str = Field(
        default="http://localhost:8000",
        validation_alias=AliasChoices(
            "PUBLIC_URL", "RENDER_EXTERNAL_URL", "VERCEL_PROJECT_PRODUCTION_URL"
        ),
    )

    # Auth
    session_ttl_hours: int = 24 * 7
    mcp_token_ttl_hours: int = 24 * 90
    eval_token_enabled: bool = True
    eval_token_ttl_hours: int = 24

    # Commerce rules
    confirmation_ttl_seconds: int = 600
    high_value_threshold: int = 2000
    max_quantity_per_dish: int = 50
    # `is_open` is the dataset's source of truth. Opening hours are shown but only enforced
    # when this is on, so evals and demos do not depend on the time of day.
    enforce_open_hours: bool = False

    # Order simulator, in real seconds. Prep and travel run at `sim_seconds_per_minute`.
    sim_accept_seconds: float = 20
    sim_prepare_seconds: float = 90
    sim_seconds_per_minute: float = 3
    sim_tick_seconds: float = 1
    # End order-tracking streams after this long, 0 for never. The browser reconnects and resumes.
    # Serverless hosts bill open requests and may not notice that a client has left.
    stream_seconds: float = 0

    # Genie. Any OpenAI-compatible endpoint works: Gemini, Groq, OpenRouter, Ollama.
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen3.5:4b"
    llm_fallback_models: str = ""  # tried in order when the model is busy, comma-separated
    llm_reasoning_effort: str | None = None
    llm_timeout_seconds: float = 45
    llm_max_tokens: int = 2000  # reasoning models spend part of this on thinking
    llm_price_in_per_million: float = 0
    llm_price_out_per_million: float = 0
    agent_max_steps: int = 8
    # Genie reaches the tools through the same MCP endpoint as any other client.
    mcp_url: str | None = None
    # Serverless hosts have no local port to call, so there the same requests go to the app
    # object directly. Vercel sets VERCEL=1.
    mcp_in_process: bool = Field(
        default=False, validation_alias=AliasChoices("MCP_IN_PROCESS", "VERCEL")
    )

    @field_validator("public_url")
    @classmethod
    def _add_scheme(cls, url: str) -> str:
        """Vercel gives the bare host name."""
        return url if "://" in url else f"https://{url}"

    @property
    def genie_mcp_url(self) -> str:
        return self.mcp_url or f"http://127.0.0.1:{self.port}/mcp"

    @property
    def sqlalchemy_url(self) -> str:
        """Hosts hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver named."""
        for prefix in ("postgres://", "postgresql://"):
            if self.database_url.startswith(prefix):
                return "postgresql+psycopg://" + self.database_url.removeprefix(prefix)
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
