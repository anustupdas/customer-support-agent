# Build context: apps/langgraph-server
FROM python:3.12-slim AS builder

RUN pip install --no-cache-dir uv==0.11.18

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Dependencies first, so code changes do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable


FROM python:3.12-slim

RUN useradd -u 1001 -m -s /bin/bash app

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY config.yml ./config.yml

# The package is installed into the venv, so point it at config.yml explicitly.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    SUPPORT_AGENT_CONFIG=/app/config.yml

USER app
EXPOSE 8080

CMD ["support-agent"]
