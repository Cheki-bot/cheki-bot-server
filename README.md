# Cheki-Bot Server

Backend of **Checki-bot**, the Chequea Bolivia assistant that answers questions about Bolivian
elections (verified news, candidacies, government plans, electoral calendar and FAQs) using only
the information loaded by the team in the admin panel.

Built with Python 3.12, FastAPI, LangChain and MongoDB Atlas (data + vector search).

## How it works

1. The team loads data in the admin panel (`data-feeder-checkibot-server`), which writes it to
   MongoDB.
2. This server follows MongoDB change streams and indexes every insert/update/delete into the
   `vectors` collection (Atlas Vector Search). The stream position is saved in
   `change_stream_state`, so changes made while the server was asleep or restarting are indexed
   when it starts again; if that position is lost, the affected collection is fully reindexed.
3. For each question the agent rewrites the query, classifies its topics, builds the context
   from the database and asks the chat model to answer **only** with that context.
4. Each answered question is recorded anonymously in `query_logs` (see *Usage statistics*).

## Endpoints

| Endpoint | Description |
|---|---|
| `GET /api/health` | Liveness check. Used to wake the server up and keep it awake. |
| `WS /api/chatbot/ws` | Web chat. Send `{"content": "...", "history": [{"role": "user"\|"assistant", "content": "..."}]}` and receive JSON chunks until `done: true`. |
| `POST /api/chatbot/webhook` | Telegram webhook. Requires the `X-Telegram-Bot-Api-Secret-Token` header. |

Interactive API docs: `/docs` and `/redoc`.

Both chat endpoints are limited to 10 requests per minute per client IP.

## Configuration

Copy `.env.example` to `.env` and fill it in. Main variables:

| Variable | Description |
|---|---|
| `ALLOW_ORIGINS` | Comma-separated CORS origins (the web chat URL). |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_EMB_MODEL`, `LLM_API_KEY` | Chat and embedding models. The topic classifier always uses OpenAI `gpt-5-nano` with the same key. |
| `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_CONTEXT_LENGTH` | Model parameters. |
| `MONGO_URI`, `MONGO_DB_NAME` | MongoDB connection. Change streams require a replica set (any Atlas cluster). |
| `MONGO_COLLECTION_NAME`, `MONGO_INDEX_NAME`, `MONGO_DIMENSIONS` | Vector store collection, index name and embedding size. |
| `TELEGRAM_TOKEN` | Telegram bot token. |
| `TELEGRAM_WEBHOOK_SECRET` | Random string (letters, digits, `_`, `-`). While unset, the Telegram webhook rejects every request. |
| `TRUSTED_PROXY_HOPS` | Reverse proxies that append to `X-Forwarded-For` (default `1`, Render). Used to get the real client IP for rate limiting. |
| `GOOGLE_*`, `CHEKIBOT_API` | Used by the data import scripts. |

### Telegram webhook

After setting `TELEGRAM_WEBHOOK_SECRET`, register the webhook with the same value:

```bash
curl "https://api.telegram.org/bot<TELEGRAM_TOKEN>/setWebhook" \
  -d "url=https://<your-server>/api/chatbot/webhook" \
  -d "secret_token=<TELEGRAM_WEBHOOK_SECRET>"
```

### Keeping the server awake (free hosting)

Free Render services sleep after 15 minutes without traffic and take about a minute to wake up.
The `Keep API awake` GitHub Actions workflow pings `/api/health` every 10 minutes: set the
repository variable `BOT_HEALTH_URL` (Settings → Secrets and variables → Actions → Variables) to
`https://<your-server>/api/health`. GitHub disables scheduled workflows after 60 days without
repository activity; re-enable it from the Actions tab if that happens.

## Usage statistics

Every answered question stores one document in the `query_logs` collection with only:
`created_at` (UTC), `channel` (`web` or `telegram`), `status` (`ok` or `error`), `topics` and
`duration_ms`. The question text, IP addresses and Telegram chat ids are **not** stored.

Monthly report (dates inclusive, Bolivia time):

```bash
uv run python -m scripts.query_stats --desde 2026-03-01 --hasta 2026-05-31 --por mes
```

`--por` accepts `dia`, `semana` or `mes`. Without a terminal, the count is also visible in MongoDB
Atlas → Browse Collections → `query_logs`, filtering for example by
`{"created_at": {"$gte": ISODate("2026-03-01T04:00:00Z"), "$lt": ISODate("2026-06-01T04:00:00Z")}}`.

## Running

```bash
uv sync
cp .env.example .env   # then edit it
uv run uvicorn main:app --reload
```

With Docker (includes a local MongoDB with vector search):

```bash
docker-compose up
```

## Tests and linting

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
```

## Project structure

```text
main.py                     FastAPI entry point
commands.py                 Data scripts: --download, --fill, --create (vector DB)
scripts/                    Data import, vector DB creation and query_stats.py
src/
  agent/
    agent.py                AsyncAgent: classify -> build context -> answer
    commands/               Topic classification and per-topic context builders
    context_managers/       Prompts and context formatting
  api/
    app.py                  FastAPI app factory (CORS, routers)
    lifespan.py             Change stream indexing with saved resume position
    routes/                 /chatbot (WebSocket, Telegram webhook) and /health
    dependencies/           Dependency injection and rate limiting
    services/               Indexing and anonymous query logging
  core/                     Settings, rate limiter, helpers
  mongo/                    MongoDB connection and models
  tests/                    Unit and end-to-end tests
```
