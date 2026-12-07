from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ReviewMode = Literal["semgrep_only", "llm_only", "hybrid"]


class Settings(BaseSettings):
    app_env: str = "development"
    github_token: SecretStr | None = None
    github_webhook_secret: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.8-flash"
    review_mode: ReviewMode = "hybrid"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
