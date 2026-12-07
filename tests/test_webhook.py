import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import app
from app.review_store import ReviewMetrics, ReviewStore
import app.routers.webhook as webhook_router


client = TestClient(app)
TEST_SECRET = "test-webhook-secret"


@pytest.fixture
def jobs(monkeypatch, tmp_path) -> list[tuple[object, int]]:
    """Configure a test secret and a temp database; record review jobs instead of running them."""
    settings = Settings(
        _env_file=None,
        github_webhook_secret=SecretStr(TEST_SECRET),
        database_path=str(tmp_path / "reviews.db"),
    )
    monkeypatch.setattr(webhook_router, "get_settings", lambda: settings)
    scheduled: list[tuple[object, int]] = []
    monkeypatch.setattr(
        webhook_router,
        "process_review",
        lambda event, review_id, _settings: scheduled.append((event, review_id)),
    )
    return scheduled


def webhook_headers(signature: str | None = None, event: str = "pull_request") -> dict[str, str]:
    headers = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": "delivery-123",
    }
    if signature is not None:
        headers["X-Hub-Signature-256"] = signature
    return headers


def sign_payload(payload: bytes, secret: str = TEST_SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def pull_request_payload(action: str = "opened", sha: str = "abc123def456") -> dict[str, object]:
    return {
        "action": action,
        "number": 42,
        "repository": {
            "name": "review-target",
            "owner": {"login": "octo-owner"},
        },
        "pull_request": {
            "title": "Improve reviewer output",
            "head": {"sha": sha},
        },
    }


def post_signed_webhook(payload: object, event: str = "pull_request"):
    raw_payload = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return client.post(
        "/webhook",
        headers=webhook_headers(sign_payload(raw_payload), event),
        content=raw_payload,
    )


def test_supported_actions_are_accepted_and_reviewed_in_background(jobs) -> None:
    for number, action in enumerate(("opened", "synchronize", "reopened")):
        response = post_signed_webhook(pull_request_payload(action, sha=f"sha-{number}"))

        assert response.status_code == 202
        # Only an id comes back: the response is stored in GitHub's delivery log.
        assert response.json() == {
            "status": "accepted",
            "delivery_id": "delivery-123",
            "review_id": number + 1,
        }

    assert [(event.action, event.head_commit_sha) for event, _ in jobs] == [
        ("opened", "sha-0"),
        ("synchronize", "sha-1"),
        ("reopened", "sha-2"),
    ]
    assert jobs[0][0].repository_owner == "octo-owner"
    assert jobs[0][0].pull_request_number == 42


def test_redelivered_webhook_is_not_reviewed_twice(jobs) -> None:
    first = post_signed_webhook(pull_request_payload())
    again = post_signed_webhook(pull_request_payload("reopened"))

    assert first.status_code == 202
    assert again.status_code == 200
    assert again.json()["status"] == "duplicate"
    assert len(jobs) == 1


def test_failed_review_is_retried_on_redelivery(jobs, tmp_path) -> None:
    review_id = post_signed_webhook(pull_request_payload()).json()["review_id"]
    ReviewStore(str(tmp_path / "reviews.db")).finish(review_id, "failed", ReviewMetrics())

    response = post_signed_webhook(pull_request_payload())

    assert response.status_code == 202
    assert response.json()["review_id"] == review_id
    assert len(jobs) == 2


def test_unsupported_pull_request_action_is_ignored(jobs) -> None:
    response = post_signed_webhook(pull_request_payload("closed"))

    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    assert response.json()["reason"] == "unsupported pull request action"
    assert jobs == []


def test_unrelated_event_is_ignored(jobs) -> None:
    response = post_signed_webhook({"action": "created", "ignored": "payload"}, event="issues")

    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    assert response.json()["reason"] == "unsupported event type"
    assert jobs == []


def test_missing_required_pull_request_field_returns_bad_request(jobs) -> None:
    payload = pull_request_payload()
    del payload["pull_request"]["head"]

    response = post_signed_webhook(payload)

    assert response.status_code == 400
    assert response.json()["detail"] == "Malformed pull request payload"
    assert jobs == []


def test_missing_pull_request_action_returns_bad_request(jobs) -> None:
    payload = pull_request_payload()
    del payload["action"]

    response = post_signed_webhook(payload)

    assert response.status_code == 400
    assert response.json()["detail"] == "Malformed pull request payload"


def test_signature_is_verified_before_event_processing(jobs, monkeypatch) -> None:
    raw_payload = json.dumps(pull_request_payload(), separators=(",", ":")).encode("utf-8")
    calls = 0

    def fail_if_parsed(_: object) -> object:
        nonlocal calls
        calls += 1
        raise AssertionError("payload parser must not run for an invalid signature")

    monkeypatch.setattr(webhook_router, "parse_pull_request_event", fail_if_parsed)
    response = client.post(
        "/webhook",
        headers=webhook_headers("sha256=" + "0" * 64),
        content=raw_payload,
    )

    assert response.status_code == 401
    assert calls == 0
    assert jobs == []


def test_valid_signature() -> None:
    payload = b'{"action":"opened"}'
    signature = sign_payload(payload)

    from app.webhook_security import is_valid_signature

    assert is_valid_signature(payload, signature, SecretStr(TEST_SECRET))


def test_modified_request_body_is_rejected(jobs) -> None:
    signed_payload = b'{"action":"opened"}'

    response = client.post(
        "/webhook",
        headers=webhook_headers(sign_payload(signed_payload)),
        content=b'{"action":"closed"}',
    )

    assert response.status_code == 401


def test_missing_signature(jobs) -> None:
    response = client.post(
        "/webhook",
        headers=webhook_headers(),
        content=b'{"action":"opened"}',
    )

    assert response.status_code == 401


def test_malformed_signature(jobs) -> None:
    response = client.post(
        "/webhook",
        headers=webhook_headers("sha256=not-a-hex-digest"),
        content=b'{"action":"opened"}',
    )

    assert response.status_code == 401
