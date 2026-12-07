from __future__ import annotations

import json
import time
import unittest
from collections.abc import Iterator

import httpx

from app.github_client import (
    AuthenticationError,
    GitHubApiClient,
    GitHubApiError,
    GitHubNetworkError,
    GitHubRateLimitError,
    GitHubTimeoutError,
    MissingGitHubTokenError,
    PullRequestNotFoundError,
    RepositoryNotFoundError,
)

PULL_REQUEST = {"number": 42, "title": "t", "state": "open", "head": {"sha": "abc123"}}


class GitHubApiClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sleeps: list[float] = []
        self.requests: list[httpx.Request] = []

    def make_client(self, responses: list[httpx.Response]) -> GitHubApiClient:
        response_iterator: Iterator[httpx.Response] = iter(responses)

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            response = next(response_iterator)
            response.request = request
            return response

        return GitHubApiClient(
            token="test-token", transport=httpx.MockTransport(handler), sleep=self.sleeps.append
        )

    def test_successful_pull_request_retrieval(self) -> None:
        client = self.make_client(
            [
                httpx.Response(200, json={"full_name": "octo/demo"}),
                httpx.Response(
                    200,
                    json={
                        "number": 42,
                        "title": "Improve review output",
                        "state": "open",
                        "head": {"sha": "abc123"},
                    },
                ),
            ]
        )
        with client:
            pull_request = client.get_pull_request("octo", "demo", 42)

        self.assertEqual(pull_request.number, 42)
        self.assertEqual(pull_request.title, "Improve review output")
        self.assertEqual(pull_request.head_sha, "abc123")

    def test_successful_changed_files_retrieval(self) -> None:
        client = self.make_client(
            [
                httpx.Response(
                    200,
                    json=[
                        {
                            "filename": "app/reviewer.py",
                            "status": "modified",
                            "additions": 4,
                            "deletions": 1,
                            "changes": 5,
                            "patch": "@@ -1 +1,4 @@",
                        },
                        {
                            "filename": "docs.md",
                            "status": "added",
                            "additions": 2,
                            "deletions": 0,
                            "changes": 2,
                        },
                    ],
                ),
            ]
        )
        with client:
            changed_files = client.get_changed_files("octo", "demo", 42)

        self.assertEqual(len(changed_files), 2)
        self.assertEqual(changed_files[0].filename, "app/reviewer.py")
        self.assertEqual(changed_files[0].patch, "@@ -1 +1,4 @@")
        self.assertIsNone(changed_files[1].patch)

    def test_authentication_failure(self) -> None:
        client = self.make_client([httpx.Response(401, json={"message": "Bad credentials"})])
        with client:
            with self.assertRaises(AuthenticationError):
                client.get_pull_request("octo", "demo", 42)

    def test_missing_token(self) -> None:
        with self.assertRaises(MissingGitHubTokenError):
            GitHubApiClient(token="")

    def test_repository_not_found(self) -> None:
        client = self.make_client([httpx.Response(404, json={"message": "Not Found"})])
        with client:
            with self.assertRaises(RepositoryNotFoundError):
                client.get_pull_request("octo", "demo", 42)

    def test_pull_request_not_found(self) -> None:
        client = self.make_client(
            [
                httpx.Response(200, json={"full_name": "octo/demo"}),
                httpx.Response(404, json={"message": "Not Found"}),
            ]
        )
        with client:
            with self.assertRaises(PullRequestNotFoundError):
                client.get_pull_request("octo", "demo", 42)

    def test_github_api_error_after_server_error_retries(self) -> None:
        client = self.make_client(
            [httpx.Response(200, json={"full_name": "octo/demo"})]
            + [httpx.Response(500, json={"message": "Server Error"}) for _ in range(4)]
        )
        with client:
            with self.assertRaises(GitHubApiError):
                client.get_pull_request("octo", "demo", 42)

        self.assertEqual(self.sleeps, [1.0, 2.0, 4.0])

    def test_get_server_error_is_retried_then_succeeds(self) -> None:
        client = self.make_client(
            [
                httpx.Response(200, json={"full_name": "octo/demo"}),
                httpx.Response(502),
                httpx.Response(503),
                httpx.Response(200, json=PULL_REQUEST),
            ]
        )
        with client:
            pull_request = client.get_pull_request("octo", "demo", 42)

        self.assertEqual(pull_request.head_sha, "abc123")
        self.assertEqual(self.sleeps, [1.0, 2.0])

    def test_rate_limit_waits_for_retry_after(self) -> None:
        client = self.make_client(
            [
                httpx.Response(429, headers={"retry-after": "7"}),
                httpx.Response(200, json={"full_name": "octo/demo"}),
                httpx.Response(200, json=PULL_REQUEST),
            ]
        )
        with client:
            client.get_pull_request("octo", "demo", 42)

        self.assertEqual(self.sleeps, [7.0])

    def test_primary_rate_limit_waits_until_reset(self) -> None:
        reset = str(int(time.time()) + 30)
        headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}
        client = self.make_client(
            [
                httpx.Response(403, headers=headers, json={"message": "API rate limit exceeded"}),
                httpx.Response(200, json={"full_name": "octo/demo"}),
                httpx.Response(200, json=PULL_REQUEST),
            ]
        )
        with client:
            client.get_pull_request("octo", "demo", 42)

        self.assertEqual(len(self.sleeps), 1)
        self.assertTrue(29 <= self.sleeps[0] <= 32, self.sleeps)

    def test_rate_limit_too_far_away_fails_without_waiting(self) -> None:
        reset = str(int(time.time()) + 3600)
        headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}
        client = self.make_client([httpx.Response(403, headers=headers)])
        with client:
            with self.assertRaises(GitHubRateLimitError):
                client.get_pull_request("octo", "demo", 42)

        self.assertEqual(self.sleeps, [])

    def test_secondary_rate_limit_backs_off_from_one_minute(self) -> None:
        message = {"message": "You have exceeded a secondary rate limit."}
        client = self.make_client([httpx.Response(403, json=message) for _ in range(4)])
        with client:
            with self.assertRaises(GitHubRateLimitError):
                client.get_pull_request("octo", "demo", 42)

        self.assertEqual(self.sleeps, [60.0, 120.0, 240.0])

    def test_forbidden_without_rate_limit_is_not_retried(self) -> None:
        message = {"message": "Resource not accessible by integration"}
        client = self.make_client([httpx.Response(403, json=message)])
        with client:
            with self.assertRaises(GitHubApiError) as caught:
                client.get_pull_request("octo", "demo", 42)

        self.assertNotIsInstance(caught.exception, GitHubRateLimitError)
        self.assertEqual(self.sleeps, [])

    def test_create_review_posts_one_comment_review(self) -> None:
        client = self.make_client([httpx.Response(200, json={"id": 99})])
        comments = [{"path": "app/a.py", "line": 2, "side": "RIGHT", "body": "problem"}]
        with client:
            review_id = client.create_review("octo", "demo", 42, "abc123", "summary", comments)

        self.assertEqual(review_id, 99)
        request = self.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url.path, "/repos/octo/demo/pulls/42/reviews")
        self.assertEqual(
            json.loads(request.content),
            {"commit_id": "abc123", "body": "summary", "event": "COMMENT", "comments": comments},
        )

    def test_create_review_server_error_is_not_retried(self) -> None:
        client = self.make_client([httpx.Response(502)])
        with client:
            with self.assertRaises(GitHubApiError):
                client.create_review("octo", "demo", 42, "abc123", "summary", [])

        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.sleeps, [])

    def test_validation_error_message_includes_github_reasons(self) -> None:
        body = {"message": "Unprocessable Entity", "errors": ["Line could not be resolved"]}
        client = self.make_client([httpx.Response(422, json=body)])
        with client:
            with self.assertRaises(GitHubApiError) as caught:
                client.create_review("octo", "demo", 42, "abc123", "summary", [])

        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("Line could not be resolved", caught.exception.message)

    def test_network_error(self) -> None:
        request = httpx.Request("GET", "https://api.github.com/repos/octo/demo")

        def handler(_: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection failed", request=request)

        client = GitHubApiClient(token="test-token", transport=httpx.MockTransport(handler))
        with client:
            with self.assertRaises(GitHubNetworkError):
                client.get_pull_request("octo", "demo", 42)

    def test_timeout_error(self) -> None:
        request = httpx.Request("GET", "https://api.github.com/repos/octo/demo")

        def handler(_: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("request timed out", request=request)

        client = GitHubApiClient(token="test-token", transport=httpx.MockTransport(handler))
        with client:
            with self.assertRaises(GitHubTimeoutError):
                client.get_pull_request("octo", "demo", 42)

    def test_file_content_fetches_raw_text_at_ref(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, content="print('hi')\n".encode())

        client = GitHubApiClient(token="test-token", transport=httpx.MockTransport(handler))
        with client:
            text = client.get_file_content("octo", "demo", "src/my file.py", "abc123")

        self.assertEqual(text, "print('hi')\n")
        self.assertEqual(
            requests[0].url.raw_path, b"/repos/octo/demo/contents/src/my%20file.py?ref=abc123"
        )
        self.assertEqual(requests[0].headers["Accept"], "application/vnd.github.raw+json")

    def test_file_content_missing_or_binary_returns_none(self) -> None:
        for response in (httpx.Response(404), httpx.Response(200, content=b"\xff\xfe\x00")):
            client = self.make_client([response])
            with client, self.subTest(status=response.status_code):
                self.assertIsNone(client.get_file_content("octo", "demo", "a.bin", "abc123"))

    def test_changed_files_requests_full_page(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(str(request.url))
            return httpx.Response(200, json=[] if "/files" in request.url.path else {})

        client = GitHubApiClient(token="test-token", transport=httpx.MockTransport(handler))
        with client:
            client.get_changed_files("octo", "demo", 42)

        self.assertIn("per_page=100", paths[-1])

    def test_pull_request_missing_fields_raises_api_error(self) -> None:
        client = self.make_client(
            [
                httpx.Response(200, json={"full_name": "octo/demo"}),
                httpx.Response(200, json={"number": 42, "title": "t", "state": "open"}),
            ]
        )
        with client:
            with self.assertRaises(GitHubApiError):
                client.get_pull_request("octo", "demo", 42)

    def test_changed_files_malformed_response_raises_api_error(self) -> None:
        for body in (b"not json", b'[{"filename": "a.py"}]', b'["a.py"]'):
            client = self.make_client([httpx.Response(200, content=body)])
            with client, self.subTest(body=body):
                with self.assertRaises(GitHubApiError):
                    client.get_changed_files("octo", "demo", 42)


if __name__ == "__main__":
    unittest.main()
