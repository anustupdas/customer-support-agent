# Build context: scripts/. One-shot job that embeds the help center into pgvector.
FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.11.18

WORKDIR /app
COPY ingest_help_center.py ./

# Install the dependencies declared in the script's inline metadata.
RUN uv export --script ingest_help_center.py --no-hashes --quiet > requirements.txt \
    && uv pip install --system --no-cache -r requirements.txt

RUN useradd -u 1001 -m -s /bin/bash app
USER app

ENTRYPOINT ["python", "ingest_help_center.py"]
