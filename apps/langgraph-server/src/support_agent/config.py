"""Settings: secrets from the environment or `.env`, tuning from `config.yml`.

Precedence: environment variables > `.env` > `config.yml` > defaults in `constants.py`.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from psycopg.conninfo import make_conninfo
from pydantic import AliasChoices, BaseModel, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from support_agent import constants as c


class ServerSettings(BaseModel):
    host: str = c.DEFAULT_HOST
    port: int = Field(default=c.DEFAULT_PORT, ge=1, le=65535)
    log_level: str = c.DEFAULT_LOG_LEVEL
    checkpointer: Literal["postgres", "memory"] = c.DEFAULT_CHECKPOINTER
    sse_keepalive_seconds: float = Field(default=c.DEFAULT_SSE_KEEPALIVE_SECONDS, gt=0)
    cors_origins: list[str] = Field(default_factory=list)


class AgentSettings(BaseModel):
    max_searches_per_turn: int = Field(default=c.DEFAULT_MAX_SEARCHES_PER_TURN, ge=1, le=10)
    recursion_limit: int = Field(default=c.DEFAULT_RECURSION_LIMIT, ge=4, le=100)
    llm_timeout_seconds: float = Field(default=c.DEFAULT_LLM_TIMEOUT_SECONDS, gt=0)
    llm_max_retries: int = Field(default=c.DEFAULT_LLM_MAX_RETRIES, ge=0, le=5)


class SummarizationSettings(BaseModel):
    enabled: bool = True
    trigger_messages: int = Field(default=c.DEFAULT_SUMMARY_TRIGGER_MESSAGES, ge=4)
    keep_messages: int = Field(default=c.DEFAULT_SUMMARY_KEEP_MESSAGES, ge=2)
    trim_tokens: int = Field(default=c.DEFAULT_SUMMARY_TRIM_TOKENS, ge=500)


class RetrievalSettings(BaseModel):
    top_k: int = Field(default=c.DEFAULT_SEARCH_TOP_K, ge=1, le=20)
    min_similarity: float = Field(default=c.DEFAULT_SEARCH_MIN_SIMILARITY, ge=0, le=1)
    pool_max_size: int = Field(default=c.DEFAULT_DB_POOL_MAX_SIZE, ge=1)
    pool_timeout_seconds: float = Field(default=c.DEFAULT_DB_POOL_TIMEOUT_SECONDS, gt=0)


class LangfuseSettings(BaseModel):
    enabled: bool = False
    prompt_label: str = c.DEFAULT_LANGFUSE_PROMPT_LABEL
    prompt_cache_ttl_seconds: int = Field(default=c.DEFAULT_LANGFUSE_PROMPT_CACHE_TTL_SECONDS, ge=0)
    timeout_seconds: int = Field(default=c.DEFAULT_LANGFUSE_TIMEOUT_SECONDS, ge=1)


class EvalSettings(BaseModel):
    dataset_name: str = c.DEFAULT_EVAL_DATASET_NAME
    dataset_path: Path = c.DEFAULT_EVAL_DATASET_PATH
    max_concurrency: int = Field(default=c.DEFAULT_EVAL_MAX_CONCURRENCY, ge=1, le=10)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=c.ENV_FILES,
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    environment: str = "development"

    openai_api_key: SecretStr = SecretStr("")

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "tebi_support"
    postgres_user: str = "tebi"
    postgres_password: SecretStr = SecretStr("tebi")

    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_base_url: str = Field(
        default="https://cloud.langfuse.com",
        validation_alias=AliasChoices("langfuse_base_url", "langfuse_host"),
    )

    server: ServerSettings = Field(default_factory=ServerSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    summarization: SummarizationSettings = Field(default_factory=SummarizationSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    langfuse: LangfuseSettings = Field(default_factory=LangfuseSettings)
    evals: EvalSettings = Field(default_factory=EvalSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        yaml_settings = YamlConfigSettingsSource(settings_cls, yaml_file=config_path())
        return init_settings, env_settings, dotenv_settings, yaml_settings

    @property
    def database_conninfo(self) -> str:
        return make_conninfo(
            host=self.postgres_host,
            port=self.postgres_port,
            dbname=self.postgres_db,
            user=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
        )

    @property
    def langfuse_configured(self) -> bool:
        return bool(self.langfuse.enabled and self.langfuse_public_key and self.langfuse_secret_key.get_secret_value())


def config_path() -> Path:
    raw = os.getenv(c.CONFIG_PATH_ENV)
    return Path(raw).expanduser() if raw else c.DEFAULT_CONFIG_PATH


@lru_cache
def get_settings() -> Settings:
    return Settings()
