"""Client for Google Gemini's generateContent REST API."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE_STATUS_CODES = {429, 500, 503}
BASE_RETRY_DELAY_SECONDS = 2.0
MAX_RETRY_DELAY_SECONDS = 60.0


class LLMClientError(Exception):
    """Base exception for LLM client failures."""


class MissingGeminiApiKeyError(LLMClientError):
    """Raised when GEMINI_API_KEY is not configured."""


class GeminiApiError(LLMClientError):
    """Raised for an error response that retries did not resolve."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"Gemini API error ({status_code}): {message}")


class GeminiNetworkError(LLMClientError):
    """Raised when a request cannot reach Gemini."""


class GeminiTimeoutError(LLMClientError):
    """Raised when a Gemini request exceeds its timeout."""


class GeminiResponseError(LLMClientError):
    """Raised when a successful response has no usable candidate."""


@dataclass(frozen=True)
class GeminiResponse:
    text: str
    # The model turn as returned (thought signatures included), to send back in a follow-up.
    content: dict[str, Any]
    input_tokens: int
    output_tokens: int


@dataclass
class TokenUsage:
    """Running totals over the successful calls of one client."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0


class GeminiClient:
    """Call Gemini with structured JSON output, retrying rate limits with backoff."""

    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout: float = 60.0,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise MissingGeminiApiKeyError("GEMINI_API_KEY environment variable is required")
        self.model = model
        self.max_retries = max_retries
        self.usage = TokenUsage()
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=GEMINI_BASE_URL,
            headers={"x-goog-api-key": api_key},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> GeminiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def generate(
        self,
        system_instruction: str,
        contents: list[dict[str, Any]],
        response_schema: dict[str, Any],
    ) -> GeminiResponse:
        body = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": contents,
            "generationConfig": {
                "responseFormat": {
                    "text": {"mimeType": "APPLICATION_JSON", "schema": response_schema}
                }
            },
        }
        path = f"/models/{self.model}:generateContent"

        for attempt in range(self.max_retries + 1):
            response = self._post(path, body)
            if (
                response.status_code not in RETRYABLE_STATUS_CODES
                or attempt == self.max_retries
            ):
                break
            delay = self._retry_delay(response, attempt)
            logger.warning(
                "Gemini returned %s, retry %d/%d in %.1fs",
                response.status_code,
                attempt + 1,
                self.max_retries,
                delay,
            )
            self._sleep(delay)

        if response.status_code >= 400:
            raise GeminiApiError(response.status_code, self._error_message(response))
        return self._parse(response)

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        try:
            return self._client.post(path, json=body)
        except httpx.TimeoutException as exc:
            raise GeminiTimeoutError("Gemini request timed out") from exc
        except httpx.RequestError as exc:
            raise GeminiNetworkError(f"Gemini network error: {type(exc).__name__}") from exc

    def _parse(self, response: httpx.Response) -> GeminiResponse:
        try:
            payload = response.json()
            candidates = payload.get("candidates") or []
            if not candidates:
                block_reason = (payload.get("promptFeedback") or {}).get("blockReason")
                raise GeminiResponseError(f"No candidates returned (blockReason={block_reason})")
            candidate = candidates[0]
            content = candidate.get("content") or {}
            text = "".join(
                part.get("text", "")
                for part in content.get("parts", [])
                if not part.get("thought")
            )
            usage = payload.get("usageMetadata") or {}
            input_tokens = int(usage.get("promptTokenCount", 0))
            output_tokens = int(usage.get("candidatesTokenCount", 0))
            thinking_tokens = int(usage.get("thoughtsTokenCount", 0))
        except (ValueError, TypeError, AttributeError) as exc:
            raise GeminiResponseError("Unexpected Gemini response") from exc

        self.usage.calls += 1
        self.usage.input_tokens += input_tokens
        self.usage.output_tokens += output_tokens
        self.usage.thinking_tokens += thinking_tokens
        logger.info(
            "Gemini call model=%s input_tokens=%d output_tokens=%d thinking_tokens=%d "
            "finish_reason=%s",
            self.model,
            input_tokens,
            output_tokens,
            thinking_tokens,
            candidate.get("finishReason"),
        )
        return GeminiResponse(
            text=text,
            content={**content, "role": "model"},
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        try:
            delay = float(response.headers["Retry-After"])
        except (KeyError, ValueError):
            delay = BASE_RETRY_DELAY_SECONDS * 2**attempt
        return min(max(delay, 0.0), MAX_RETRY_DELAY_SECONDS)

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            return "Unknown Gemini API error"
        return message if isinstance(message, str) else "Unknown Gemini API error"
