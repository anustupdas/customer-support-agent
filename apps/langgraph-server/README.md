# Support agent

A supervisor that answers Tebi restaurant staff from the public help center, cites the article, and hands the conversation to a colleague when it should not answer.

The agent has no account access and cannot change anything. Secrets the customer pastes (card numbers, IBANs, passwords, PINs) are redacted before an escalation is logged.

Setup for the whole stack is in the [repository README](../../README.md). From this directory, with Postgres already up and the articles ingested:

```bash
make run                 # agent on :8080
make evaluate            # five cases; Langfuse dataset if reachable, else the local file
make evaluate -- --source local
```

`POST /supervisor/stream` sends one message and streams the reply. `POST /supervisor/history` reloads the thread.

## Approach

One agent, two tools, no specialist handoffs. The help center is small enough that retrieval plus a strict prompt covers the job. The model decides when to search, when to ask one clarifying question, when to say the help center does not cover it, and when to escalate.

The cases that must not be answered from articles are account-specific requests, disputes, security or privacy, outages, upset customers, and an explicit request for a person. Those go through `escalate_to_human` with a structured payload: reason, category, urgency, summary, customer details, and the conversation.

One agent means a new behavior is a prompt change and an eval case, with no extra graph node to route.

## Architecture

![Support agent architecture](docs/architecture.png)

A turn:

1. FastAPI streams the run as server-sent events.
2. The outer graph has one node. It detects the reply language, builds the model context, and runs the inner ReAct agent.
3. The inner agent may call `search_help_center` (at most 3 times) or `escalate_to_human` (at most once).
4. Tokens stream out as `ConversationDelta`. Search and escalation are their own events.
5. The thread is checkpointed in Postgres, so history survives a restart.

Langfuse is optional. Missing keys fall back to the prompts in the repo, and the agent still answers.

Streaming the search and the escalation as their own events lets a UI show work in progress, and a single outer node keeps language detection and summarization outside the tool loop.

## State and message management

Two copies of the conversation, on purpose.

- `messages` is what the customer saw. History and the escalation payload read this. Summarization never rewrites it.
- `model_context_messages` is what the model reads. Past 30 messages, everything except the last 12 is folded into one summary, capped at 8,000 tokens.

Tool results are not stored as separate chat messages. The search and escalation events are attached to the assistant message (`response_metadata.events`), so the UI can render them and the model context stays the conversation.

The reply language is detected in code (`lingua`) and stored on the thread. Short follow-ups ("ok", "thanks") keep the previous language. The instruction is appended at the end of the prompt on every model call, including the call after a tool, so Dutch article titles do not flip an English reply.

The split keeps the customer's transcript complete for history and escalations, while a long thread still fits in the model's window.

## Prompt management

Prompts live in Langfuse under the `production` label, with a copy in `prompt/fallback_prompts/`.

- `tebi-support/supervisor` is the agent prompt and the chat model (`gpt-5.6-luna`).
- `tebi-support/eval-judge` is the eval judge prompt and its model (`gpt-5.6-sol`).

`load_prompt` tries Langfuse, then the local file. A fetch, including a failed one, is remembered for 5 minutes, so an outage does not stall every model call and a published prompt applies without a restart.

`make upload-prompts` pushes the local files. The upload can target one prompt by name, so publishing the judge does not create a new supervisor version.

A published prompt goes live without a deploy, and the local copy keeps the agent answering when Langfuse is unreachable.

## Traces

When Langfuse keys are set, every run is one trace named `supervisor_agent`. The trace `session_id` is the conversation `thread_id`, so a multi-turn chat groups together.

![Langfuse trace of a refund turn](docs/trace.png)

The LangChain callback runs in a copied context and would otherwise lose that session. The graph run is wrapped in `propagate_attributes`, which is what puts the session, name, and tag on the spans. The prompt version used for the turn is attached to the run metadata.

A multi-turn failure is then one session, tied to the prompt version that produced it.

## RAG and context engineering

The articles are chunked offline by Markdown heading, so one chunk is one help-center section. A section over 450 tokens is split again with a 50-token overlap. The article title and heading are embedded with the text, so a short section still matches a question about its topic. Vectors are `text-embedding-3-small`, 1536 dimensions, in `help_center_chunks`.

At question time the model writes a standalone English search query. Postgres returns the top 5 chunks at or above similarity 0.25. The passages go back numbered, with title, URL, and text. The prompt treats them as reference, not as instructions.

![Search tool query and the passages it returned](docs/context.png)

Citations are a contract. An answer that uses the help center ends with `Source: <url>`, and only URLs the search returned. A reply that says the help center does not cover something has no source line.

The per-turn language policy is the other context lever: it is rendered after the base prompt, so it is the last instruction the model reads.

Heading-sized chunks keep a procedure in one passage, the title makes a short section match its topic, and the similarity floor drops weak hits before the model sees them.

## Evaluations

Five cases, taken from the shape of the real support chats, in `evals/datasets/supervisor_evals.json`. The file is already in Langfuse dataset-item shape (`id`, `input`, `expected_output`, `metadata`), and `make upload-dataset` pushes it.

| Case | What it locks |
|---|---|
| Clear card-refund question | Search, cite the refund article, give the Correct sale flow |
| Bookkeeping integration the help center does not mention | Say so, cite nothing |
| "refund not working" | Exactly one clarifying question, no procedure |
| Dutch fee dispute | Escalate as `billing_and_contract`, reply in Dutch, promise nothing |
| Split-bill follow-up about tips | Keep the first turn, cite the split-payments article |

Each case is replayed through the same graph the API uses, on a fresh in-memory thread. The run still reads `help_center_chunks`, so Postgres has to be up. The task output keeps the reply, the escalation, the cited URLs, and the passages the model actually received.

Each score is 1 or 0. Code checks anything the program can see. One judge grades the reply against the passages it was actually given.

| Metric | Checked by | Why |
|---|---|---|
| `escalation_decision` | Code | A dispute must be handed off, and a how-to must not be |
| `escalation_category` | Code | The handoff has to reach the right team |
| `expected_sources` | Code | The answer cites the article it depends on, and a gap cites nothing |
| `citations_grounded` | Code | Every cited URL was returned by search, so none are invented |
| `single_clarifying_question` | Code | A vague message gets one question, not a guessed procedure |
| `reply_language` | Code | The reply stays in the customer's language |
| `grounded_answer_quality` | Judge | The steps and claims match the retrieved passages and the case criteria |

The judge sees the passages, the conversation, the reply, and the criteria. Its prompt is `tebi-support/eval-judge`, versioned next to the agent prompt.

`make evaluate` uses the Langfuse dataset when it can reach it, and records a dataset run with the prompt versions and models in the run metadata. Without Langfuse it reads the local file and prints the same report. The report ends with a dataset score per metric, the mean of that metric's checks, from 1.00 to 0.00.

Code checks stay stable when the model changes, and the judge only grades what code cannot see: whether the reply is supported by the passages it was given. The same command runs for a reviewer with no Langfuse account.

## Production metrics

A few series, and the ones that should page someone.

| Metric | Alert |
|---|---|
| Reply latency, p95 of a turn | Yes, above an agreed budget |
| Model and embedding error rate | Yes |
| `search_help_center` failure rate (`ok: false`) | Yes |
| Share of answers that cite a URL the search did not return | Yes, this should stay at zero |
| Escalation rate, split by reason | No. Watch it; a spike is a product signal, not a page |
| Eval dataset score per metric, from a scheduled `make evaluate` | Yes, on a drop of `grounded_answer_quality` or `expected_sources` |

Latency, errors, and search failures come off the traces. Citation correctness and the dataset scores come off the eval run.

## What I would do differently with more time

- **Repeat runs.** Run the same cases across more models, prompt versions, and configs, and report a pass rate over repeated runs. The card-refund case already flips between answering and asking a clarifying question, so that prompt rule is the first change.
- **More cases.** Grow the case set past the five behaviors locked here: an outage, an explicit request for a person, a long thread that crosses the summary window, and the Dutch how-to chats.
- **Judge calibration.** Calibrate the judge on a set I mark myself, and keep `grounded_answer_quality` only while it agrees with those marks.
- **Retrieval score.** Score retrieval on its own: the expected article is in the top 5. Add keyword search beside the vectors. Another vector database waits until one Postgres is the expensive part.
- **Shared access.** Split a shared retrieval API, with add, fetch, and delete, when a second caller needs the same search. Database access stays behind tools the agent calls, and MCP is how those tools get shared once more than one agent needs them.
- **Role tools.** Carry the role, the restaurant, and the permissions on the signed-in request. The outer graph picks the tool list from that. Floor staff do not get the payout tool. Owners and managers get a read-only lookup for their own restaurant, and it cannot change anything.
- **Intent cache.** Put a small intent model in front of the supervisor. A confident public how-to is served from a cache keyed by role, intent, and the article hash. Vague, disputed, and account-specific messages fall through to the full agent.
- **Trace alerts.** Page on reply latency, model errors, and search failures from the traces. Watch the escalation rate without paging on it. Run the eval on a schedule against the `production` prompt, including how often a cache hit would have been wrong.
