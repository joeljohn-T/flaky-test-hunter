import pytest

import app.worker as worker


class Job:
    def __init__(self, retries_left):
        self.retries_left = retries_left


class R:
    deleted = []

    @classmethod
    def from_url(cls, url):
        return cls()

    def delete(self, k):
        R.deleted.append(k)


@pytest.mark.parametrize("retries_left,cleared", [(2, False), (0, True), (None, True)])
def test_final_failure_clears_dedupe_key(monkeypatch, retries_left, cleared):
    R.deleted = []
    monkeypatch.setattr(worker.redis, "Redis", R)
    monkeypatch.setattr(worker, "get_current_job", lambda: Job(retries_left))
    monkeypatch.setattr(worker, "_process", lambda p: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        worker.process_workflow_run({}, "abc")
    assert R.deleted == (["delivery:abc"] if cleared else [])


def test_comment_body_all_known_flakes():
    run = {"run_attempt": 2, "html_url": "u", "head_sha": "abcdef123"}
    flaky = {"t::a": {"failures": 3, "runs": 10, "flip_commits": 2, "severity": 0.11}}
    body = worker.comment_body(run, ["t::a"], flaky)
    assert body.startswith(worker.COMMENT_MARKER)
    assert "Every failure in this run is a known flake" in body
    assert "| `t::a` | 3/10 | 2 | 0.110 |" in body
    body = worker.comment_body(run, ["t::a", "t::b"], flaky)
    assert "1 failure(s) are *not* known flakes" in body and "`t::b`" in body
