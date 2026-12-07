"""Client for GitHub's REST API: pull request data, file contents and reviews."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

SERVER_ERROR_STATUS_CODES = {500, 502, 503, 504}
BASE_RETRY_DELAY_SECONDS = 1.0
# GitHub: with no retry-after or reset time, wait at least a minute after a secondary limit.
SECONDARY_RATE_LIMIT_DELAY_SECONDS = 60.0
# A primary limit can need up to an hour; fail rather than hold a worker thread that long.
MAX_RATE_LIMIT_WAIT_SECONDS = 300.0


class GitHubClientError(Exception):
    """Base exception for GitHub client failures."""


class MissingGitHubTokenError(GitHubClientError):
    """Raised when GITHUB_TOKEN is not configured."""


class AuthenticationError(GitHubClientError):
    """Raised when GitHub rejects the configured credentials."""


class RepositoryNotFoundError(GitHubClientError):
    """Raised when the requested repository does not exist or is inaccessible."""


class PullRequestNotFoundError(GitHubClientError):
    """Raised when the requested pull request does not exist."""


class GitHubApiError(GitHubClientError):
    """Raised for an unexpected GitHub API response."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"GitHub API error ({status_code}): {message}")


class GitHubRateLimitError(GitHubApiError):
    """Raised when a GitHub rate limit outlasts the retries."""


class GitHubNetworkError(GitHubClientError):
    """Raised when a request cannot reach GitHub."""


class GitHubTimeoutError(GitHubClientError):
    """Raised when a GitHub request exceeds its timeout."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    state: str
    head_sha: str


@dataclass(frozen=True)
class ChangedFile:
    filename: str
    status: str
    additions: int
    deletions: int
    changes: int
    patch: str | None


class GitHubApiClient:
    """Read pull requests and post reviews through GitHub's REST API.

    Rate-limited requests and GET server errors are retried with backoff.
    """

    def __init__(
        self,
        token: str | None = None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        resolved_token = token or os.getenv("GITHUB_TOKEN")
        if not resolved_token:
            raise MissingGitHubTokenError(
                "GITHUB_TOKEN environment variable is required"
            )

        self.max_retries = max_retries
        self._sleep = sleep
        self._client = httpx.Client(
            base_url="https://api.github.com",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {resolved_token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> GitHubApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def get_pull_request(self, owner: str, repository: str, number: int) -> PullRequest:
        self._ensure_repository(owner, repository)
        response = self._request("GET", f"/repos/{owner}/{repository}/pulls/{number}")
        if response.status_code == 404:
            raise PullRequestNotFoundError(
                f"Pull Request #{number} was not found in {owner}/{repository}"
            )

        payload = self._json_object(response)
        try:
            return PullRequest(
                number=int(payload["number"]),
                title=str(payload["title"]),
                state=str(payload["state"]),
                head_sha=str(payload["head"]["sha"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubApiError(
                response.status_code, "Unexpected pull request response"
            ) from exc

    def get_changed_files(
        self, owner: str, repository: str, number: int
    ) -> list[ChangedFile]:
        # shortcut: first page only (100 files, above DiffProcessor's 50-file cap),
        # follow Link headers if that cap grows
        response = self._request(
            "GET", f"/repos/{owner}/{repository}/pulls/{number}/files?per_page=100"
        )
        if response.status_code == 404:
            raise PullRequestNotFoundError(
                f"Pull Request #{number} was not found in {owner}/{repository}"
            )

        try:
            payload = response.json()
            if not isinstance(payload, list):
                raise ValueError("files response is not a list")
            return [
                ChangedFile(
                    filename=str(file_data["filename"]),
                    status=str(file_data["status"]),
                    additions=int(file_data["additions"]),
                    deletions=int(file_data["deletions"]),
                    changes=int(file_data["changes"]),
                    patch=file_data.get("patch"),
                )
                for file_data in payload
            ]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise GitHubApiError(response.status_code, "Unexpected files response") from exc

    def get_file_content(
        self, owner: str, repository: str, path: str, ref: str
    ) -> str | None:
        """Return a file's text at ref, or None if it is missing or not UTF-8."""
        response = self._request(
            "GET",
            f"/repos/{owner}/{repository}/contents/{quote(path)}",
            params={"ref": ref},
            headers={"Accept": "application/vnd.github.raw+json"},
        )
        if response.status_code == 404:
            return None
        try:
            return response.content.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def create_review(
        self,
        owner: str,
        repository: str,
        number: int,
        commit_id: str,
        body: str,
        comments: list[dict[str, Any]],
    ) -> int:
        """Submit one COMMENT review with inline comments and return its id."""
        response = self._request(
            "POST",
            f"/repos/{owner}/{repository}/pulls/{number}/reviews",
            json={"commit_id": commit_id, "body": body, "event": "COMMENT", "comments": comments},
        )
        if response.status_code == 404:
            raise PullRequestNotFoundError(
                f"Pull Request #{number} was not found in {owner}/{repository}"
            )
        try:
            return int(self._json_object(response)["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubApiError(response.status_code, "Unexpected review response") from exc

    def _ensure_repository(self, owner: str, repository: str) -> None:
        response = self._request("GET", f"/repos/{owner}/{repository}")
        if response.status_code == 404:
            raise RepositoryNotFoundError(
                f"Repository {owner}/{repository} was not found"
            )

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.request(
                    method, path, params=params, headers=headers, json=json
                )
            except httpx.TimeoutException as exc:
                raise GitHubTimeoutError("GitHub request timed out") from exc
            except httpx.RequestError as exc:
                raise GitHubNetworkError(f"GitHub network error: {exc}") from exc

            delay = self._retry_delay(method, response, attempt)
            if delay is None or attempt == self.max_retries:
                break
            logger.warning(
                "GitHub returned %d for %s %s, retry %d/%d in %.0fs",
                response.status_code,
                method,
                path,
                attempt + 1,
                self.max_retries,
                delay,
            )
            self._sleep(delay)

        if response.status_code == 401:
            raise AuthenticationError("GitHub rejected the provided credentials")
        if _is_rate_limited(response):
            raise GitHubRateLimitError(response.status_code, self._error_message(response))
        if response.status_code >= 400 and response.status_code != 404:
            raise GitHubApiError(response.status_code, self._error_message(response))
        return response

    @staticmethod
    def _retry_delay(method: str, response: httpx.Response, attempt: int) -> float | None:
        """Seconds to wait before retrying, or None when the request must not be retried."""
        if _is_rate_limited(response):
            delay = _rate_limit_delay(response, attempt)
            return delay if delay <= MAX_RATE_LIMIT_WAIT_SECONDS else None
        # A POST that hit a server error may have been applied; retrying could post it twice.
        if method == "GET" and response.status_code in SERVER_ERROR_STATUS_CODES:
            return BASE_RETRY_DELAY_SECONDS * 2**attempt
        return None

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise GitHubApiError(response.status_code, "Unexpected pull request response")
        return payload

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return response.text or "Unknown GitHub API error"
        if isinstance(payload, dict) and isinstance(payload.get("message"), str):
            # A 422 gives the reason ("Line could not be resolved") in errors, not in message.
            errors = payload.get("errors")
            return payload["message"] + (f": {errors}" if errors else "")
        return "Unknown GitHub API error"


def _is_rate_limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    return response.status_code == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0"
        or "retry-after" in response.headers
        or "rate limit" in response.text.lower()
    )


def _rate_limit_delay(response: httpx.Response, attempt: int) -> float:
    """GitHub's rule: retry-after, else the reset time if no requests remain, else 1 min and up."""
    retry_after = response.headers.get("retry-after", "")
    if retry_after.isdigit():
        return float(retry_after)
    reset = response.headers.get("x-ratelimit-reset", "")
    if response.headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
        return max(int(reset) - time.time(), 0.0) + 1.0
    return SECONDARY_RATE_LIMIT_DELAY_SECONDS * 2**attempt
