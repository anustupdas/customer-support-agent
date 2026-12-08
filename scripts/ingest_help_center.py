# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "langchain-text-splitters>=1.2",
#     "openai>=2",
#     "pgvector>=0.5.1",
#     "psycopg[binary]>=3.2",
#     "python-dotenv>=1",
#     "pyyaml>=6",
#     "tiktoken>=0.9",
# ]
# ///
"""Chunk the Tebi help-center articles, embed them with OpenAI, and store them in pgvector.

Usage: uv run scripts/ingest_help_center.py data/tebi_help_center_articles/help_center [--skip-if-present]
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg
import yaml
from dotenv import load_dotenv
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from openai import OpenAI, OpenAIError
from pgvector import Vector
from pgvector.psycopg import register_vector

logger = logging.getLogger("ingest")

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSION = 1536
# Below the API limits of 2048 inputs and 300k tokens per request.
EMBEDDING_BATCH_SIZE = 256
# Most sections are under 300 tokens, so only an oversized section is split again.
MAX_CHUNK_TOKENS = 450
CHUNK_OVERLAP_TOKENS = 50
MARKDOWN_HEADERS = [("#", "h1"), ("##", "h2"), ("###", "h3")]
REQUIRED_FRONT_MATTER = ("article_id", "title", "url")

INSERT_SQL = """
    INSERT INTO help_center_chunks (
        article_id, chunk_index, title, heading, source_url,
        source_updated_at, content, embedding, model_name
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
COUNT_SQL = "SELECT count(*) FROM help_center_chunks WHERE model_name = %s"


class IngestError(Exception):
    """The articles or the embedding response cannot be ingested."""


@dataclass(frozen=True)
class Chunk:
    article_id: str
    chunk_index: int
    title: str
    heading: str
    source_url: str
    source_updated_at: date | None
    content: str

    @property
    def embedding_input(self) -> str:
        # The title and heading are embedded with the text, so a short section still
        # matches questions about its article.
        return f"Article: {self.title}\nSection: {self.heading}\n\n{self.content}"


def read_article(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise IngestError(f"{path.name}: missing front matter")
    front_matter, separator, body = text[4:].partition("\n---\n")
    if not separator:
        raise IngestError(f"{path.name}: front matter is not closed")

    try:
        metadata = yaml.safe_load(front_matter) or {}
    except yaml.YAMLError as exc:
        raise IngestError(f"{path.name}: invalid front matter: {exc}") from exc

    missing = [field for field in REQUIRED_FRONT_MATTER if not metadata.get(field)]
    if missing:
        raise IngestError(f"{path.name}: front matter is missing {', '.join(missing)}")
    return metadata, body


def chunk_article(
    metadata: dict,
    body: str,
    header_splitter: MarkdownHeaderTextSplitter,
    size_splitter: RecursiveCharacterTextSplitter,
) -> list[Chunk]:
    title = str(metadata["title"])
    updated_at = metadata.get("updated_at")
    chunks: list[Chunk] = []

    for section in size_splitter.split_documents(header_splitter.split_text(body)):
        content = section.page_content.strip()
        if not content:
            continue
        heading_path = [section.metadata[key] for key in ("h2", "h3") if section.metadata.get(key)]
        chunks.append(
            Chunk(
                article_id=str(metadata["article_id"]),
                chunk_index=len(chunks),
                title=title,
                heading=" > ".join(heading_path) or title,
                source_url=str(metadata["url"]),
                source_updated_at=updated_at if isinstance(updated_at, date) else None,
                content=content,
            )
        )
    return chunks


def load_chunks(articles_dir: Path) -> list[Chunk]:
    paths = sorted(articles_dir.glob("*.md"))
    if not paths:
        raise IngestError(f"No Markdown files found in {articles_dir}")

    header_splitter = MarkdownHeaderTextSplitter(MARKDOWN_HEADERS)
    # text-embedding-3-small uses the cl100k_base tokenizer.
    size_splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name="cl100k_base",
        chunk_size=MAX_CHUNK_TOKENS,
        chunk_overlap=CHUNK_OVERLAP_TOKENS,
    )

    chunks: list[Chunk] = []
    for path in paths:
        metadata, body = read_article(path)
        chunks.extend(chunk_article(metadata, body, header_splitter, size_splitter))
    logger.info("Chunked %d articles into %d chunks", len(paths), len(chunks))
    return chunks


def embed(client: OpenAI, texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[start : start + EMBEDDING_BATCH_SIZE]
        response = client.embeddings.create(model=EMBEDDING_MODEL, input=batch)
        if len(response.data) != len(batch):
            raise IngestError(f"OpenAI returned {len(response.data)} embeddings for {len(batch)} inputs")
        for row in sorted(response.data, key=lambda item: item.index):
            if len(row.embedding) != EMBEDDING_DIMENSION:
                raise IngestError(f"Expected {EMBEDDING_DIMENSION} dimensions, got {len(row.embedding)}")
            vectors.append(row.embedding)
        logger.info("Embedded %d of %d chunks", len(vectors), len(texts))
    return vectors


def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.getenv("POSTGRES_DB", "tebi_support"),
        user=os.getenv("POSTGRES_USER", "tebi"),
        password=os.getenv("POSTGRES_PASSWORD", "tebi"),
    )


def stored_chunk_count() -> int:
    with connect() as conn:
        row = conn.execute(COUNT_SQL, (EMBEDDING_MODEL,)).fetchone()
    return int(row[0]) if row else 0


def store(chunks: list[Chunk], vectors: list[list[float]]) -> None:
    rows = [
        (
            chunk.article_id,
            chunk.chunk_index,
            chunk.title,
            chunk.heading,
            chunk.source_url,
            chunk.source_updated_at,
            chunk.content,
            Vector(vector),
            EMBEDDING_MODEL,
        )
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]
    # One transaction: a failed run keeps the previously stored chunks.
    with connect() as conn:
        register_vector(conn)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM help_center_chunks WHERE model_name = %s", (EMBEDDING_MODEL,))
            cur.executemany(INSERT_SQL, rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Embed the Tebi help-center articles into pgvector.")
    parser.add_argument("articles_dir", type=Path, help="Folder with the help-center Markdown files")
    parser.add_argument(
        "--skip-if-present",
        action="store_true",
        help="Do nothing when chunks for this embedding model are already stored (used by docker compose)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    load_dotenv()

    try:
        if args.skip_if_present and (count := stored_chunk_count()):
            logger.info("%d chunks already stored; skipping ingest", count)
            return 0
        chunks = load_chunks(args.articles_dir)
        vectors = embed(OpenAI(max_retries=3, timeout=60), [chunk.embedding_input for chunk in chunks])
        store(chunks, vectors)
    except (IngestError, OSError, OpenAIError, psycopg.Error) as exc:
        logger.error("Ingest failed: %s", exc)
        return 1

    logger.info("Stored %d chunks in help_center_chunks", len(chunks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
