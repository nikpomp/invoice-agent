from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://invoices:invoices@localhost:5432/invoices"
    reviewer_keys: str = ""
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_api_key: str = ""
    llm_model: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def reviewers(self) -> dict[str, str]:
        """Map each API key to the reviewer's name."""
        pairs = (p.split(":", 1) for p in self.reviewer_keys.split(",") if ":" in p)
        return {key.strip(): name.strip() for name, key in pairs if key.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
