"""GitHub App authentication: a signed JWT is exchanged for a short-lived installation token."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import httpx
import jwt

from app.github_client import GitHubClientError

GITHUB_API_URL = "https://api.github.com"
# GitHub accepts an app JWT for at most 10 minutes; iat is backdated for clock drift.
JWT_LIFETIME_SECONDS = 540
CLOCK_DRIFT_SECONDS = 60
# Installation tokens live 1 hour; renew well before, so a review never starts with a dying token.
TOKEN_RENEW_MARGIN_SECONDS = 300


class GitHubAppAuthError(GitHubClientError):
    """The GitHub App could not get an installation token."""


class GitHubAppAuth:
    def __init__(
        self,
        app_id: str,
        private_key_pem: str,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._app_id = app_id
        self._private_key = private_key_pem
        self._transport = transport
        self._clock = clock
        self._tokens: dict[int, tuple[str, float]] = {}  # installation id: (token, expires at)
        self._lock = threading.Lock()  # reviews run in a thread pool

    def installation_token(self, installation_id: int) -> str:
        """A token for one installation, reused until shortly before it expires."""
        with self._lock:
            cached = self._tokens.get(installation_id)
            if cached and cached[1] - self._clock() > TOKEN_RENEW_MARGIN_SECONDS:
                return cached[0]
            token, expires_at = self._request_token(installation_id)
            self._tokens[installation_id] = (token, expires_at)
            return token

    def app_jwt(self) -> str:
        now = int(self._clock())
        claims = {"iat": now - CLOCK_DRIFT_SECONDS, "exp": now + JWT_LIFETIME_SECONDS,
                  "iss": self._app_id}  # fmt: skip
        return jwt.encode(claims, self._private_key, algorithm="RS256")

    def _request_token(self, installation_id: int) -> tuple[str, float]:
        try:
            with httpx.Client(base_url=GITHUB_API_URL, transport=self._transport,
                              timeout=10.0) as client:  # fmt: skip
                response = client.post(
                    f"/app/installations/{installation_id}/access_tokens",
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {self.app_jwt()}",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                )
        except httpx.HTTPError as exc:
            raise GitHubAppAuthError(f"cannot reach GitHub: {type(exc).__name__}") from exc
        if response.status_code != 201:
            raise GitHubAppAuthError(
                f"installation token request failed ({response.status_code}) "
                f"for installation {installation_id}"
            )
        try:
            body = response.json()
            expires_at = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
            return body["token"], expires_at.timestamp()
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise GitHubAppAuthError("unexpected installation token response") from exc


@lru_cache
def app_auth_from_file(app_id: str, private_key_path: str) -> GitHubAppAuth:
    """One shared instance per app, so installation tokens are cached across reviews."""
    try:
        pem = Path(private_key_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise GitHubAppAuthError(f"cannot read the GitHub App private key: {exc.strerror}") from exc
    return GitHubAppAuth(app_id, pem)
