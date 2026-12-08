CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS help_center_chunks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    article_id text NOT NULL,
    chunk_index integer NOT NULL CHECK (chunk_index >= 0),
    title text NOT NULL,
    heading text,
    source_url text NOT NULL,
    source_updated_at date,
    content text NOT NULL CHECK (length(trim(content)) > 0),
    embedding vector(1536) NOT NULL,
    model_name text NOT NULL DEFAULT 'text-embedding-3-small',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT help_center_chunks_article_chunk_model_unique
        UNIQUE (article_id, chunk_index, model_name)
);

COMMENT ON TABLE help_center_chunks IS
    'Tebi help-center chunks and their OpenAI text-embedding-3-small vectors.';
