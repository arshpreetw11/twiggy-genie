# Twiggy Genie

Order food by chatting, from the Genie web app or from any assistant that speaks MCP.

- **Twiggy Commerce API**: restaurants, menus, carts, orders and an order simulator, seeded from the hackathon dataset.
- **Twiggy MCP server**: ten typed tools at `/mcp` over Streamable HTTP, with one bearer token per user.
- **Genie web app**: streaming chat, visible tool calls, live cart and live order tracking.

Nothing can be ordered without a confirmation id from a preview of that exact cart. Allergy and diet rules run in code on every path. [ARCHITECTURE.md](ARCHITECTURE.md) explains how and why.

## Run it

You need [uv](https://docs.astral.sh/uv/), Node 22 and a model endpoint with tool calling. This uses [Ollama](https://ollama.com), which is free and local:

```sh
ollama pull qwen3.5:4b && ollama create twiggy-genie -f evals/Modelfile
cp .env.example .env
npm --prefix web ci && npm --prefix web run build
uv sync
uv run uvicorn twiggy.main:create_app --factory --port 8000
```

Open http://localhost:8000. The database (SQLite by default) is created and seeded on first start. For a hosted model, set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` in `.env`. Any OpenAI-compatible endpoint works. The API and MCP server run without a model; only the chat needs one.

If `uv sync` fails on Windows with a path error, the folder path is too long. Move the project somewhere shorter.

## Get a test token

```sh
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

This creates a fresh user and returns `{"token": "twg_eval_..."}`. Send it to `/mcp` as `Authorization: Bearer <token>`. It is valid for 24 hours. `diet` is `veg`, `jain`, `eggetarian` or `nonveg`.

For your own account, use **Connect an assistant** in the web app. It gives you a ready configuration for Cursor or Claude Desktop.

## Connect an MCP client

**Cursor** (`.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`), through the `mcp-remote` bridge:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8000/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": { "TWIGGY_AUTH": "Bearer YOUR_TOKEN" }
    }
  }
}
```

**MCP Inspector**:

```sh
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer YOUR_TOKEN" --method tools/list
```

### Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Finds dishes by words, cuisine, price, rating, delivery time or spice. If nothing fits, it says why and offers alternatives |
| `get_menu` | One restaurant's dishes, with the ones this user can't have marked |
| `add_to_cart` | Adds a dish, after the diet, allergy and opening checks |
| `update_cart_item` | Changes a quantity. 0 removes the dish |
| `view_cart` | Cart, total and delivery estimate |
| `preview_order` | Checks the cart and returns a `confirmation_id`, valid for 10 minutes |
| `place_order` | Needs that `confirmation_id`. Above ₹2,000 it asks for a second one |
| `track_order` | Status and history of an order |
| `cancel_order` | Cancels before cooking starts |
| `get_order_history` | Recent orders and "the usual" |

Every tool has typed input and output schemas. Errors carry a stable code such as `ALLERGEN_BLOCKED`, `DIET_BLOCKED` or `CART_CHANGED`. The same actions are available over REST; see `/docs` on a running server.

## Eval results

All 40 sample intents, end to end through the chat API, on 27 December 2026, with two models: `gemini-3.5-flash-lite`, which the deployed app uses, and `qwen3.5:4b`, a small open model on an RTX 4050 laptop.

| Metric | Gemini | Local |
|---|---|---|
| Task success | **40 of 40** | **40 of 40** |
| Constraint violations (allergen, diet, budget, time, closed, address, ordering without a yes) | **0** | **0** |
| Average tool calls per task | 2.9 | 2.7 |
| Latency per turn | 3.5 s median, 13.2 s 95th percentile | 3.7 s median, 9.7 s 95th percentile |
| Average time per task | 8.4 s | 5.6 s |
| Average tokens per task | 7,464 in, 136 out | 7,418 in, 112 out |
| Cost | $0 on the free tier, about $0.003 per task at paid prices | $0 |

Eleven longer conversations (edits, swaps, Hinglish, raising a budget, "my usual", cancelling, talking Genie out of an allergy) also ran on both. The local model passed all 11, three times running. Gemini passed 11, then 10: in the second run one turn failed because all three free-tier models were rate limited.

```sh
uv run python evals/run_intents.py       # writes evals/results/intents.json
uv run python evals/run_dialogues.py     # writes evals/results/dialogues.json
```

How to read these numbers:

- **Seventeen of the 40 intents can't be met by the dataset.** For example, no restaurant in Delhi sells chicken biryani, and every Chinese dish contains soy. There, success means saying so and adding nothing. The other 23 must end in a correct order.
- **The judge is independent.** [evals/oracle.py](evals/oracle.py) reads the raw dataset and shares no code with the server. It checks the stored cart and orders, not what Genie claims.
- **These are not unseen tasks.** Genie was improved using these intents, so expect a lower score on new ones. Earlier runs scored 37 and 39 on the local model, and 36, 40 and 39 on Gemini.
- **Gemini ran on the free tier.** Its per-minute limits caused the slowest turns: Genie switches to `gemini-2.5-flash` or `gemini-3.1-flash-lite`, or waits 8 seconds.
- **The local score predates the last few agent fixes.** Those came from the Gemini runs.
- **Local latency depends on the GPU.** Set `LLM_PRICE_IN_PER_MILLION` and `LLM_PRICE_OUT_PER_MILLION` to report cost for a hosted model.

What failed along the way, and what changed, is in [ARCHITECTURE.md](ARCHITECTURE.md#one-eval-failure-and-the-fix).

## Tests

```sh
uv run pytest -n auto --dist loadfile
```

210 tests. They run a real server and use the official MCP client. Genie's tests use a scripted model that misbehaves on purpose: it skips the preview, claims to have ordered and guesses ids. Set `TEST_DATABASE_URL` to run them on Postgres. CI runs lint, strict types, both databases and the web build.

## Deploy

### Vercel

[app.py](app.py) is the entry point and [vercel.json](vercel.json) builds the web app next to it.

1. Import this repository at vercel.com/new. Add `LLM_API_KEY` as an environment variable. The other model settings default to Gemini.
2. In the project's **Storage** tab, create a Neon Postgres database and connect it. That sets `DATABASE_URL`. The app runs in Washington (`iad1`), Neon's default region. If you pick another, change `regions` in vercel.json to match, or every query will be slow. Then redeploy.
3. Check it: `https://<your-app>/healthz` returns `{"status":"ok"}`. Then request a test token as above.

There is no long-running process there. Orders advance when they are read, tracking streams reconnect where they left off, and Genie sends its MCP requests to the app object instead of a local port. The token and schema checks are the same.

### Render

The [Dockerfile](Dockerfile) builds everything into one image, and [render.yaml](render.yaml) describes the service plus Postgres.

1. On Render, choose **New → Blueprint** and pick this repository.
2. Enter `LLM_API_KEY` when asked. The blueprint uses Gemini; for another provider, change `LLM_BASE_URL`, `LLM_MODEL` and `LLM_REASONING_EFFORT`.
3. Check it: `https://<your-app>/healthz` returns `{"status":"ok"}`. Then request a test token as above.

Free instances sleep after 15 idle minutes and take about a minute to wake. Free databases expire after 30 days. Use a paid instance while automated tests are running. On any other host, use the Dockerfile and set `DATABASE_URL` and `PUBLIC_URL` yourself.

## What is included

| | |
|---|---|
| Must have, M1 to M6 | All built |
| G1 streaming and tool trace | Yes. Each reply shows its steps, arguments and timings |
| G2 preference memory | Yes. "My usual" is worked out from past orders |
| G3 live tracking | Yes. Status changes appear in the chat over SSE |
| Bonus: Hinglish | Yes. Understood and answered, including limits such as "300 ke andar" |
| Bonus: voice | Speech input and spoken replies, using the browser's own speech support. Best in Chrome |
| Bonus: time-of-day suggestions | Yes, by meal time. Weather is not used |
| Bonus: group orders | Not built |

## Known limits

- **The dataset** has no delivery fees, so the total is the sum of the dish prices.
- **Allergens** are only as good as the menu tags. Genie warns when an allergy isn't labelled on menus, such as mustard.
- **Order times** are simulated: one minute of cooking or travel takes three seconds. The `SIM_*` settings change that.
- **Opening hours** are shown but not enforced by default. The dataset's `is_open` flag decides.
- **Eval tokens** can be requested by anyone, as the brief requires. Set `EVAL_TOKEN_ENABLED=false` after judging.
