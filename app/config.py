from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ReviewMode = Literal["semgrep_only", "llm_only", "hybrid"]


class Settings(BaseSettings):
    app_env: str = "development"
    github_token: SecretStr | None = None
    github_webhook_secret: SecretStr | None = None
    # GitHub App mode: both set. Otherwise GITHUB_TOKEN (a personal token) is used.
    github_app_id: str | None = None
    github_app_private_key_path: str | None = None
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.8-flash"
    # Paid-tier list prices (USD per 1M tokens), used only for the cost estimate. Gemini 3.8 Flash
    # until 2026-12-31; from 2027-01-01 they are 1.50 and 7.50. Output includes thinking tokens.
    gemini_input_usd_per_mtok: float = Field(default=0.75, ge=0)
    gemini_output_usd_per_mtok: float = Field(default=3.75, ge=0)
    review_mode: ReviewMode = "hybrid"
    database_path: str = "reviews.db"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
