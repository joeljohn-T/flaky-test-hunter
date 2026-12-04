"""Integration test for the detector SQL. Skipped when no database is reachable."""
import uuid

import psycopg
import pytest

from app import config, db
from app.junit import TestCase
from app.worker import flaky_tests


@pytest.fixture
def repo():
    try:
        db.migrate(retries=1)
    except psycopg.OperationalError:
        pytest.skip("no database")
    name = f"test/{uuid.uuid4().hex[:8]}"
    yield name
    with db.connect() as conn:
        conn.execute("DELETE FROM test_results WHERE repo=%s", (name,))


def test_flip_on_same_commit_is_flaky_but_consistent_failure_is_not(repo, monkeypatch):
    monkeypatch.setattr(config, "MIN_RUNS_FOR_FLAKE", 2)
    rows = [  # (run_id, attempt, sha, flaky_status, regression_status)
        (1, 1, "c1", "failed", "failed"), (1, 2, "c1", "passed", "failed"),
        (2, 1, "c2", "passed", "passed"), (3, 1, "c3", "passed", "passed"),
    ]
    with db.connect() as conn, conn.cursor() as cur:
        for run_id, att, sha, f, r in rows:
            n = db.insert_results(cur, repo, run_id, att, sha, "main",
                                  [TestCase("m::flaky", f, 1.0), TestCase("m::regr", r, 1.0)])
            assert n == 2
        # re-ingesting the same report is a no-op
        assert db.insert_results(cur, repo, 1, 1, "c1", "main", [TestCase("m::flaky", "failed", 1.0)]) == 0
    (f,) = flaky_tests(repo)
    assert (f["test_id"], f["runs"], f["failures"], f["flip_commits"]) == ("m::flaky", 4, 1, 1)


def test_matrix_platform_bug_is_not_flaky_and_only_flaky_legs_are_counted(repo, monkeypatch):
    monkeypatch.setattr(config, "MIN_RUNS_FOR_FLAKE", 2)
    with db.connect() as conn, conn.cursor() as cur:
        for run_id, att, sha in [(1, 1, "c1"), (1, 2, "c1"), (2, 1, "c2")]:
            linux_status = "failed" if (run_id, att) == (1, 1) else "passed"
            db.insert_results(cur, repo, run_id, att, sha, "main", [
                # fails on every Windows run: a platform bug, never a flake
                TestCase("m::winbug", "failed", 1.0, "junit-windows"),
                TestCase("m::winbug", "passed", 1.0, "junit-linux"),
                # flips on Linux only; Windows always passes
                TestCase("m::flaky", linux_status, 1.0, "junit-linux"),
                TestCase("m::flaky", "passed", 1.0, "junit-windows"),
            ])
    (f,) = flaky_tests(repo)
    assert f["test_id"] == "m::flaky"
    assert (f["runs"], f["failures"], f["variants"]) == (3, 1, ["junit-linux"])
