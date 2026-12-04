import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import config


class FakeRedis:
    def __init__(self):
        self.d = {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.d:
            return None
        self.d[k] = v
        return True

    def delete(self, k):
        self.d.pop(k, None)


class FakeQueue:
    def __init__(self, fail=False):
        self.jobs, self.fail = [], fail

    def enqueue(self, *a, **kw):
        if self.fail:
            raise ConnectionError("redis down")
        self.jobs.append((a, kw))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "s3cret")
    monkeypatch.setattr(main, "_redis", FakeRedis())
    monkeypatch.setattr(main, "queue", FakeQueue())
    monkeypatch.setattr(main.db, "migrate", lambda: None)
    return TestClient(main.app)


def post(client, payload, delivery="d1", event="workflow_run", secret="s3cret"):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhook", content=body, headers={
        "X-GitHub-Event": event, "X-GitHub-Delivery": delivery, "X-Hub-Signature-256": sig})


def test_bad_signature_rejected(client):
    assert post(client, {"action": "completed"}, secret="wrong").status_code == 401


def test_completed_is_queued_once_with_retry(client):
    assert post(client, {"action": "completed"}).json() == {"status": "queued"}
    assert post(client, {"action": "completed"}).json() == {"status": "duplicate"}
    (args, kw), = main.queue.jobs
    assert args[2] == "d1" and kw["retry"].max == 3


def test_other_actions_do_not_consume_delivery_key(client):
    assert post(client, {"action": "requested"}).json()["status"] == "ignored"
    assert main._redis.d == {}


def test_enqueue_failure_releases_key(client, monkeypatch):
    monkeypatch.setattr(main, "queue", FakeQueue(fail=True))
    assert post(client, {"action": "completed"}).status_code == 503
    assert main._redis.d == {}
    monkeypatch.setattr(main, "queue", FakeQueue())
    assert post(client, {"action": "completed"}).json() == {"status": "queued"}


def test_dashboard_disabled_without_password(client, monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "")
    assert client.get("/dashboard").status_code == 503
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "pw")
    assert client.get("/dashboard").status_code == 401
    assert client.get("/dashboard", auth=("admin", "nope")).status_code == 401
