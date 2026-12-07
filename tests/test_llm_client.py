from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.llm_client import (
    GeminiApiError,
    GeminiClient,
    GeminiResponseError,
    GeminiTimeoutError,
    MissingGeminiApiKeyError,
)

SCHEMA = {"type": "object"}


def ok_response(text: str = '{"findings": []}') -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {"text": "thinking...", "thought": True},
                            {"text": text, "thoughtSignature": "sig"},
                        ],
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 120,
                "candidatesTokenCount": 15,
                "thoughtsTokenCount": 40,
            },
        },
    )


def make_client(responses: list[httpx.Response], sleeps: list[float] | None = None):
    requests: list[httpx.Request] = []
    iterator = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return next(iterator)

    client = GeminiClient(
        api_key="test-gemini-key",
        model="gemini-test",
        transport=httpx.MockTransport(handler),
        sleep=(sleeps.append if sleeps is not None else lambda _: None),
    )
    return client, requests


def generate(client: GeminiClient):
    with client:
        return client.generate("system", [{"role": "user", "parts": [{"text": "diff"}]}], SCHEMA)


def test_successful_call_sends_structured_request_and_logs_tokens(caplog) -> None:
    client, requests = make_client([ok_response()])

    with caplog.at_level(logging.INFO):
        response = generate(client)

    assert response.text == '{"findings": []}'
    assert response.content["role"] == "model"
    assert response.content["parts"][1]["thoughtSignature"] == "sig"
    assert (response.input_tokens, response.output_tokens) == (120, 15)

    request = requests[0]
    assert request.url.path == "/v1beta/models/gemini-test:generateContent"
    assert request.headers["x-goog-api-key"] == "test-gemini-key"
    assert "test-gemini-key" not in str(request.url)
    body = json.loads(request.content)
    assert body["systemInstruction"] == {"parts": [{"text": "system"}]}
    assert body["generationConfig"]["responseFormat"]["text"] == {
        "mimeType": "APPLICATION_JSON",
        "schema": SCHEMA,
    }

    assert "input_tokens=120 output_tokens=15 thinking_tokens=40" in caplog.text
    assert "test-gemini-key" not in caplog.text


def test_usage_totals_add_up_over_calls() -> None:
    client, _ = make_client([ok_response(), ok_response()])

    with client:
        for _ in range(2):
            client.generate("system", [{"role": "user", "parts": [{"text": "diff"}]}], SCHEMA)

    usage = client.usage
    assert (usage.calls, usage.input_tokens, usage.output_tokens, usage.thinking_tokens) == (
        2, 240, 30, 80,
    )  # fmt: skip


def test_rate_limit_retries_with_retry_after_then_succeeds() -> None:
    sleeps: list[float] = []
    client, requests = make_client(
        [httpx.Response(429, headers={"Retry-After": "7"}), ok_response()], sleeps
    )

    response = generate(client)

    assert response.input_tokens == 120
    assert len(requests) == 2
    assert sleeps == [7.0]


def test_rate_limit_exhausts_retries_with_exponential_backoff() -> None:
    sleeps: list[float] = []
    error = {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}
    client, requests = make_client([httpx.Response(429, json=error)] * 4, sleeps)

    with pytest.raises(GeminiApiError) as exc_info:
        generate(client)

    assert exc_info.value.status_code == 429
    assert exc_info.value.message == "Quota exceeded"
    assert len(requests) == 4
    assert sleeps == [2.0, 4.0, 8.0]


def test_client_error_is_not_retried() -> None:
    client, requests = make_client([httpx.Response(400, json={"error": {"message": "bad"}})])

    with pytest.raises(GeminiApiError):
        generate(client)

    assert len(requests) == 1


def test_timeout_raises_typed_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = GeminiClient(api_key="k", model="m", transport=httpx.MockTransport(handler))

    with pytest.raises(GeminiTimeoutError):
        generate(client)


@pytest.mark.parametrize(
    "payload",
    [{"promptFeedback": {"blockReason": "SAFETY"}}, {"candidates": "oops"}, ["not", "a", "dict"]],
)
def test_unusable_response_raises_response_error(payload: object) -> None:
    client, _ = make_client([httpx.Response(200, json=payload)])

    with pytest.raises(GeminiResponseError):
        generate(client)


def test_missing_api_key() -> None:
    with pytest.raises(MissingGeminiApiKeyError):
        GeminiClient(api_key="", model="m")
