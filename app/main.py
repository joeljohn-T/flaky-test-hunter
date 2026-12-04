import json
import logging
import secrets
from contextlib import asynccontextmanager

import redis
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from rq import Queue, Retry

from . import config, dashboard, db, metrics
from .security import verify_signature
from .worker import delivery_key

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs full URLs at INFO, including pre-signed artifact download URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("fth.api")

DEDUPE_TTL_S = 7 * 24 * 3600
_redis = redis.Redis.from_url(config.REDIS_URL)
queue = Queue(config.QUEUE_NAME, connection=_redis)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.migrate()
    yield


app = FastAPI(title="Flaky Test Hunter", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    try:
        _redis.ping()
        with db.connect() as conn:
            conn.execute("SELECT 1")
    except Exception as e:  # surface which dependency is down, not the error text
        raise HTTPException(503, detail=f"unhealthy: {e.__class__.__name__}")
    return {"ok": True}


@app.post("/webhook")
async def webhook(
    request: Request,
    x_github_event: str = Header(default=""),
    x_github_delivery: str = Header(default=""),
    x_hub_signature_256: str | None = Header(default=None),
):
    body = await request.body()
    if not verify_signature(config.WEBHOOK_SECRET, body, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="bad signature")
    if not x_github_delivery:
        raise HTTPException(status_code=400, detail="missing delivery id")

    payload = json.loads(body)
    if x_github_event == "ping":
        return {"status": "pong"}
    if not (x_github_event == "workflow_run" and payload.get("action") == "completed"):
        return {"status": "ignored", "event": x_github_event}

    # Idempotency: GitHub may deliver twice. SET NX makes the first one win. The key is
    # removed again if enqueueing fails here, or if the job fails for the last time
    # (see worker.process_workflow_run), so a redelivery after a failure is processed.
    key = delivery_key(x_github_delivery)
    if not _redis.set(key, 1, nx=True, ex=DEDUPE_TTL_S):
        return {"status": "duplicate"}
    try:
        queue.enqueue("app.worker.process_workflow_run", payload, x_github_delivery,
                      job_timeout=600, retry=Retry(max=3, interval=[10, 60, 300]))
    except Exception:
        _redis.delete(key)
        log.exception("enqueue failed for delivery %s", x_github_delivery)
        raise HTTPException(status_code=503, detail="could not enqueue")
    return {"status": "queued"}


# --- Dashboard ---------------------------------------------------------------------------
_basic = HTTPBasic(auto_error=False)


def require_dashboard_auth(creds: HTTPBasicCredentials | None = Depends(_basic)) -> None:
    if not config.DASHBOARD_PASSWORD:
        raise HTTPException(503, detail="dashboard disabled: set DASHBOARD_PASSWORD")
    ok = creds is not None and \
        secrets.compare_digest(creds.username.encode(), config.DASHBOARD_USER.encode()) and \
        secrets.compare_digest(creds.password.encode(), config.DASHBOARD_PASSWORD.encode())
    if not ok:
        raise HTTPException(401, detail="unauthorized", headers={"WWW-Authenticate": "Basic"})


@app.get("/", include_in_schema=False)
def root():
    return {"service": "flaky-test-hunter", "dashboard": "/dashboard", "health": "/healthz"}


@app.get("/api/repos", dependencies=[Depends(require_dashboard_auth)])
def api_repos():
    return metrics.repos()


@app.get("/api/summary", dependencies=[Depends(require_dashboard_auth)])
def api_summary(repo: str):
    return metrics.summary(repo)


@app.get("/dashboard", response_class=HTMLResponse, dependencies=[Depends(require_dashboard_auth)])
def dashboard_page(repo: str | None = None):
    repos = metrics.repos()
    if repo is None and repos:
        repo = repos[0]
    if repo is not None and repo not in repos:
        raise HTTPException(404, detail="unknown repo")
    return dashboard.render(repos, metrics.summary(repo) if repo else None)
