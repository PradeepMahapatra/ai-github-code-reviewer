from __future__ import annotations

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import Settings
from app.github_app import GitHubAppAuth, GitHubAppAuthError, app_auth_from_file
from app.review_job import github_token
from app.webhook_events import PullRequestEvent, parse_pull_request_event

NOW = 1_800_000_000.0
EXPIRES = "2027-01-15T09:00:00Z"  # 1 h after NOW


@pytest.fixture(scope="module")
def key_pair() -> tuple[str, rsa.RSAPublicKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return pem, key.public_key()


class FakeGitHub:
    def __init__(self, status: int = 201, expires_at: str = EXPIRES) -> None:
        self.requests: list[httpx.Request] = []
        self.status = status
        self.expires_at = expires_at

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        n = len(self.requests)
        return httpx.Response(self.status, json={"token": f"ghs_{n}", "expires_at": self.expires_at})


def make_auth(pem: str, github: FakeGitHub, clock: list[float]) -> GitHubAppAuth:
    return GitHubAppAuth("12345", pem, transport=httpx.MockTransport(github.handler),
                         clock=lambda: clock[0])  # fmt: skip


def test_token_request_is_signed_with_a_short_lived_app_jwt(key_pair) -> None:
    pem, public_key = key_pair
    github = FakeGitHub()

    token = make_auth(pem, github, [NOW]).installation_token(77)

    assert token == "ghs_1"
    (request,) = github.requests
    assert request.method == "POST"
    assert request.url.path == "/app/installations/77/access_tokens"
    scheme, app_jwt = request.headers["Authorization"].split()
    assert scheme == "Bearer"
    claims = jwt.decode(app_jwt, public_key, algorithms=["RS256"],
                        options={"verify_exp": False, "verify_iat": False})  # fmt: skip
    assert claims == {"iss": "12345", "iat": int(NOW) - 60, "exp": int(NOW) + 540}


def test_token_is_cached_until_close_to_expiry(key_pair) -> None:
    pem, _ = key_pair
    github = FakeGitHub()
    clock = [NOW]
    auth = make_auth(pem, github, clock)

    assert auth.installation_token(77) == "ghs_1"
    clock[0] = NOW + 3000  # 10 min left: still reused
    assert auth.installation_token(77) == "ghs_1"
    clock[0] = NOW + 3400  # under 5 min left: renewed
    assert auth.installation_token(77) == "ghs_2"
    assert auth.installation_token(88) == "ghs_3"  # each installation has its own token


@pytest.mark.parametrize(
    ("status", "body_expires"), [(401, EXPIRES), (201, "not a date")]
)
def test_failed_or_malformed_token_response_raises(key_pair, status, body_expires) -> None:
    pem, _ = key_pair
    auth = make_auth(pem, FakeGitHub(status, body_expires), [NOW])

    with pytest.raises(GitHubAppAuthError):
        auth.installation_token(77)


def test_missing_private_key_file_raises(tmp_path) -> None:
    with pytest.raises(GitHubAppAuthError, match="private key"):
        app_auth_from_file("1", str(tmp_path / "missing.pem"))


def event(installation_id: int | None) -> PullRequestEvent:
    return PullRequestEvent(
        repository_owner="o", repository_name="r", pull_request_number=1,
        pull_request_title="t", action="opened", head_commit_sha="abc",
        installation_id=installation_id,
    )  # fmt: skip


def test_installation_id_is_parsed_from_app_webhooks() -> None:
    payload = {
        "action": "opened", "number": 1,
        "repository": {"name": "r", "owner": {"login": "o"}},
        "pull_request": {"title": "t", "head": {"sha": "abc"}},
    }  # fmt: skip
    assert parse_pull_request_event(payload).installation_id is None
    payload["installation"] = {"id": 42}
    assert parse_pull_request_event(payload).installation_id == 42


def test_personal_token_is_used_without_app_settings() -> None:
    settings = Settings(_env_file=None, github_token="ghp_personal")
    assert github_token(event(None), settings) == "ghp_personal"


def test_app_mode_needs_an_installation_id(tmp_path) -> None:
    settings = Settings(_env_file=None, github_app_id="1",
                        github_app_private_key_path=str(tmp_path / "k.pem"))  # fmt: skip
    with pytest.raises(GitHubAppAuthError, match="installation id"):
        github_token(event(None), settings)


def test_app_mode_uses_the_installation_token(monkeypatch, tmp_path, key_pair) -> None:
    pem, _ = key_pair
    github = FakeGitHub()
    auth = make_auth(pem, github, [NOW])
    monkeypatch.setattr("app.review_job.app_auth_from_file", lambda app_id, path: auth)
    settings = Settings(_env_file=None, github_token="ghp_personal", github_app_id="1",
                        github_app_private_key_path=str(tmp_path / "k.pem"))  # fmt: skip

    assert github_token(event(42), settings) == "ghs_1"
    assert github.requests[0].url.path == "/app/installations/42/access_tokens"
