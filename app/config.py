from functools import lru_cache
import os
from typing import Literal


class Settings:
    def __init__(self) -> None:
        self.database_url = os.getenv("DATABASE_URL", "postgresql+psycopg://postgres:postgres@db:5432/transactions")
        self.redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        provider = os.getenv("LLM_PROVIDER", "fallback").lower()
        if provider not in {"fallback", "gemini", "openai", "ollama"}:
            provider = "fallback"
        self.llm_provider: Literal["fallback", "gemini", "openai", "ollama"] = provider
        self.gemini_api_key = os.getenv("GEMINI_API_KEY")
        self.openai_api_key = os.getenv("OPENAI_API_KEY")
        self.ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434")
        self.ollama_model = os.getenv("OLLAMA_MODEL", "llama3.1")
        self.request_timeout_seconds = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "30"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
