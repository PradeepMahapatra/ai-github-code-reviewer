import json
import logging
from json import JSONDecodeError

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError

from app.config import get_settings
from app.review_job import process_review
from app.review_store import ReviewStore
from app.webhook_events import parse_pull_request_event
from app.webhook_security import is_valid_signature

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/webhook")
async def receive_webhook(
    request: Request, response: Response, background_tasks: BackgroundTasks
) -> dict[str, object]:
    payload = await request.body()
    settings = get_settings()
    if not is_valid_signature(
        payload,
        request.headers.get("X-Hub-Signature-256"),
        settings.github_webhook_secret,
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    event_type = request.headers.get("X-GitHub-Event")
    delivery_id = request.headers.get("X-GitHub-Delivery")

    if not event_type:
        raise HTTPException(status_code=400, detail="Missing X-GitHub-Event header")
    if not delivery_id:
        raise HTTPException(status_code=400, detail="Missing X-GitHub-Delivery header")

    try:
        decoded_payload = json.loads(payload)
    except (JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Malformed JSON body") from exc

    if event_type != "pull_request":
        return {
            "status": "ignored",
            "event": event_type,
            "delivery_id": delivery_id,
            "reason": "unsupported event type",
        }

    if not isinstance(decoded_payload, dict):
        raise HTTPException(status_code=400, detail="Malformed webhook payload")
    action = decoded_payload.get("action")
    if action is not None and action not in {"opened", "synchronize", "reopened"}:
        return {
            "status": "ignored",
            "event": event_type,
            "delivery_id": delivery_id,
            "reason": "unsupported pull request action",
        }

    try:
        pull_request_event = parse_pull_request_event(decoded_payload)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Malformed pull request payload",
        ) from exc

    logger.info(
        "Received supported Pull Request event %s for %s/%s#%s",
        delivery_id,
        pull_request_event.repository_owner,
        pull_request_event.repository_name,
        pull_request_event.pull_request_number,
    )

    def claim() -> int | None:
        return ReviewStore(settings.database_path).claim(
            f"{pull_request_event.repository_owner}/{pull_request_event.repository_name}",
            pull_request_event.pull_request_number,
            pull_request_event.head_commit_sha,
            delivery_id,
            settings.review_mode,
        )

    # The cache key is the commit: a redelivery, or a reopen without new commits, is not reviewed.
    review_id = await run_in_threadpool(claim)
    if review_id is None:
        return {
            "status": "duplicate",
            "delivery_id": delivery_id,
            "reason": "commit already reviewed or in progress",
        }

    # GitHub waits about 10 s for a response; the review takes longer, so it runs after it.
    # shortcut: in-process BackgroundTasks are lost on restart (a redelivery can reclaim the
    # commit after 30 min); move to a queue such as SQS if reviews must survive deploys.
    background_tasks.add_task(process_review, pull_request_event, review_id, settings)
    response.status_code = 202
    return {"status": "accepted", "delivery_id": delivery_id, "review_id": review_id}
