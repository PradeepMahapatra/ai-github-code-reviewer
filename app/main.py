import logging

from fastapi import FastAPI

from app.routers.health import router as health_router
from app.routers.webhook import router as webhook_router

# uvicorn configures only its own loggers; without this the review job's INFO lines (findings,
# tokens, cost) are dropped.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per HTTP request is noise

app = FastAPI(title="AI GitHub Code Reviewer")
app.include_router(health_router)
app.include_router(webhook_router)
