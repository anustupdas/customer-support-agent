"""Default values. `config.yml` overrides the tunable ones; the rest are fixed by the data."""

from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = APP_ROOT / "config.yml"
CONFIG_PATH_ENV = "SUPPORT_AGENT_CONFIG"
# Secrets: the repo-root .env shared with docker compose, then an optional app-level .env that wins.
ENV_FILES = (APP_ROOT.parent.parent / ".env", APP_ROOT / ".env")

# Must match scripts/ingest_help_center.py: the query has to be embedded like the chunks were.
EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSION = 1536

SEARCH_TOOL_NAME = "search_help_center"
ESCALATE_TOOL_NAME = "escalate_to_human"

# Server
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080
DEFAULT_LOG_LEVEL = "info"
DEFAULT_CHECKPOINTER = "postgres"
# Proxies (ALB, Cloudflare) drop idle SSE connections; a comment frame keeps them open.
DEFAULT_SSE_KEEPALIVE_SECONDS = 15.0

# Agent loop
DEFAULT_MAX_SEARCHES_PER_TURN = 3
DEFAULT_RECURSION_LIMIT = 16
DEFAULT_LLM_TIMEOUT_SECONDS = 60.0
DEFAULT_LLM_MAX_RETRIES = 2

# Context window: once the model context passes the trigger, everything but the
# last `keep` messages is folded into one summary message.
DEFAULT_SUMMARY_TRIGGER_MESSAGES = 30
DEFAULT_SUMMARY_KEEP_MESSAGES = 12
DEFAULT_SUMMARY_TRIM_TOKENS = 8_000

# Retrieval
DEFAULT_SEARCH_TOP_K = 5
DEFAULT_SEARCH_MIN_SIMILARITY = 0.25
DEFAULT_DB_POOL_MAX_SIZE = 5
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 10.0

# Langfuse
DEFAULT_LANGFUSE_PROMPT_LABEL = "production"
DEFAULT_LANGFUSE_PROMPT_CACHE_TTL_SECONDS = 300
# The SDK default of 5s drops span batches that carry full prompts to a far-away region.
DEFAULT_LANGFUSE_TIMEOUT_SECONDS = 20

# Evals
DEFAULT_EVAL_DATASET_NAME = "tebi-support/supervisor-evals"
DEFAULT_EVAL_DATASET_PATH = APP_ROOT / "evals" / "datasets" / "supervisor_evals.json"
DEFAULT_EVAL_MAX_CONCURRENCY = 1

# Reply language: a message keeps the conversation's earlier language when it is shorter than
# this ("ok", "thanks"), or when the top language is not this many times likelier than the next.
LANGUAGE_MIN_WORDS = 3
LANGUAGE_MIN_CONFIDENCE_RATIO = 2.0

# Request limits
MAX_MESSAGE_CHARS = 4_000
MAX_SEARCH_QUERY_CHARS = 300
