from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_default_non_secret_configuration() -> None:
    settings = Settings(_env_file=None)

    assert settings.app_env == "development"
    assert settings.gemini_model == "gemini-3.8-flash"
    assert settings.gemini_api_key is None
    assert settings.review_mode == "hybrid"
    assert settings.github_token is None
    assert settings.github_webhook_secret is None
    assert settings.database_path == "reviews.db"
    assert (settings.gemini_input_usd_per_mtok, settings.gemini_output_usd_per_mtok) == (0.75, 3.75)


def test_environment_variables_override_defaults(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-webhook-secret")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")

    settings = Settings(_env_file=None)

    assert settings.app_env == "testing"
    assert settings.github_token is not None
    assert settings.github_token.get_secret_value() == "test-token"
    assert settings.github_webhook_secret is not None
    assert settings.github_webhook_secret.get_secret_value() == "test-webhook-secret"
    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "test-gemini-key"
    assert settings.gemini_model == "test-model"


def test_secret_values_are_masked_in_string_and_logging(caplog) -> None:
    settings = Settings(
        _env_file=None,
        github_token="test-token",
        github_webhook_secret="test-webhook-secret",
        gemini_api_key="test-gemini-key",
    )

    with caplog.at_level(logging.INFO):
        logging.getLogger(__name__).info("settings=%s", settings)

    output = f"{settings} {settings!r} {caplog.text}"
    assert "test-token" not in output
    assert "test-webhook-secret" not in output
    assert "test-gemini-key" not in output
    assert "**********" in output


def test_settings_load_from_dotenv_file(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_ENV=local\n"
        "GEMINI_MODEL=local-model\n",
        encoding="utf-8",
    )

    settings = Settings(_env_file=env_file)

    assert settings.app_env == "local"
    assert settings.gemini_model == "local-model"


def test_review_mode_accepts_known_modes_only(monkeypatch) -> None:
    monkeypatch.setenv("REVIEW_MODE", "semgrep_only")
    assert Settings(_env_file=None).review_mode == "semgrep_only"

    monkeypatch.setenv("REVIEW_MODE", "llm-only")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
