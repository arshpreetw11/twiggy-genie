FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/ backend/
COPY data/ data/
RUN uv sync --locked --no-dev
COPY --from=web /web/dist web/dist
RUN useradd --create-home app && chown app /app
USER app
ENV PORT=8000
EXPOSE 8000
# The platform's proxy terminates TLS, so trust its forwarded headers.
CMD ["sh", "-c", "exec .venv/bin/uvicorn twiggy.main:create_app --factory --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'"]
