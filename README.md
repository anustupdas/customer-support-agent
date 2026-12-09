# customer-support-agent
A support agent that answers Tebi restaurant staff from the help-center articles, cites the source, and hands off to a person when it should not answer.

This file is how to start the stack, call the agent, and run the evals. The solution itself, the architecture, and what I would do with more time are in the [langgraph-server README](apps/langgraph-server/README.md).

## Quick start

The help-center articles ship in `data/tebi_help_center_articles/help_center`. Then:

```bash
cp .env.example .env        # set OPENAI_API_KEY; Langfuse keys are optional
docker compose up --build
```

This starts three containers in order:

1. `postgres`: PostgreSQL 16 with pgvector. `db/init/001_schema.sql` creates the
   `help_center_chunks` table when the volume is first created.
2. `ingest`: chunks and embeds the articles, then exits. When chunks are already
   stored it skips, so restarts are fast and free.
3. `langgraph`: the support agent on <http://localhost:8080> (`POST /supervisor/stream`,
   `POST /supervisor/history`, `GET /health`). It starts only after `ingest` succeeds.

```bash
curl -N -X POST http://localhost:8080/supervisor/stream \
  -H 'Content-Type: application/json' \
  -d '{"message": "How do I split a bill between guests?", "thread_id": "3f1a8c2e-6b47-4d9a-8e15-2c7b9a0d4f61"}'
```

`thread_id` continues a conversation. Omit it to start one. The new id comes back in the `X-Thread-Id` response header.

```bash
curl -X POST http://localhost:8080/supervisor/history \
  -H 'Content-Type: application/json' \
  -d '{"thread_id": "3f1a8c2e-6b47-4d9a-8e15-2c7b9a0d4f61"}'
```

History needs the `thread_id` from the stream response. It returns the whole conversation, oldest first.

Re-embed after changing the articles: `docker compose run --rm ingest /articles`.

## Layout

```
apps/langgraph-server/     the support agent service (FastAPI + LangGraph)
  src/support_agent/       code: supervisor graph, tools, prompts, HTTP server, evals
  tests/                   unit tests
  evals/datasets/          eval dataset (Langfuse dataset item format)
  config.yml               non-secret tuning
  docker/Dockerfile
scripts/ingest_help_center.py   one-off setup: chunk, embed and store the articles
db/init/                   database schema
docker-compose.yml
.env                       secrets, shared by compose, the ingest script and the service
```

## Embedding the help center

The script splits each article on its Markdown headings, so one chunk is one
help-center section. A section over 450 tokens is split again with a 50-token
overlap. Each chunk is embedded with its article title and heading, using
`text-embedding-3-small`.

A run replaces all stored chunks for that model in one transaction. If a run
fails, the earlier chunks stay in place.

The script declares its own dependencies, so it runs without the service's environment:

```bash
docker compose up -d postgres
uv run scripts/ingest_help_center.py data/tebi_help_center_articles/help_center
```

## Local development

```bash
docker compose up -d postgres          # plus the ingest step above, once
cd apps/langgraph-server
uv sync
make run                               # serves on :8080
make lint
make format
make test                              # unit tests, no network
make test-integration                  # needs Postgres with chunks and an OpenAI key
```

## Evals

Five end-to-end cases in `apps/langgraph-server/evals/datasets/supervisor_evals.json`.
Code checks score escalation, citations, the clarifying question and reply language;
an LLM judge (`tebi-support/eval-judge` prompt) scores grounding in the retrieved
passages and answer quality together.

```bash
cd apps/langgraph-server
make evaluate                             # Langfuse dataset if available, else local
make evaluate -- --source local           # local file only
make evaluate -- --run-name prompt-v3     # name the Langfuse dataset run
make upload-dataset                       # push the dataset to Langfuse
make upload-prompts                       # push the prompts to Langfuse
```
