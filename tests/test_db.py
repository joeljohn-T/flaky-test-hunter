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


def _outage_history(cur, repo):
    """c1: an outage on attempt 1 fails o1..o4 (and the flake), all pass on attempt 2.
    c2..c4: the flake fails once more on its own and recovers; nothing else fails."""
    tests = ["m::o1", "m::o2", "m::o3", "m::o4", "m::flake", "m::stable"]
    plan = {  # (run_id, attempt, sha) -> failing tests
        (1, 1, "c1"): {"m::o1", "m::o2", "m::o3", "m::o4", "m::flake"}, (1, 2, "c1"): set(),
        (2, 1, "c2"): {"m::flake"}, (2, 2, "c2"): set(),
        (3, 1, "c3"): set(), (4, 1, "c4"): set(),
    }
    for (run_id, att, sha), failing in plan.items():
        db.insert_results(cur, repo, run_id, att, sha, "main",
                          [TestCase(t, "failed" if t in failing else "passed", 1.0) for t in tests])


def test_outage_burst_is_excluded_but_real_flake_still_found(repo, monkeypatch):
    monkeypatch.setattr(config, "MIN_RUNS_FOR_FLAKE", 2)
    monkeypatch.setattr(config, "OUTAGE_MIN_FAILURES", 3)
    with db.connect() as conn, conn.cursor() as cur:
        _outage_history(cur, repo)
        cur.execute(db.BURST_COUNT_QUERY, {"repo": repo, "burst_min": 3})
        assert cur.fetchone()[0] == 1
    (f,) = flaky_tests(repo)
    # The outage attempt is excluded entirely, so the flake has 5 runs with 1 failure.
    assert (f["test_id"], f["runs"], f["failures"], f["flip_commits"]) == ("m::flake", 5, 1, 1)


def test_outage_filter_disabled_reports_old_behaviour(repo, monkeypatch):
    monkeypatch.setattr(config, "MIN_RUNS_FOR_FLAKE", 2)
    monkeypatch.setattr(config, "OUTAGE_MIN_FAILURES", 0)
    with db.connect() as conn, conn.cursor() as cur:
        _outage_history(cur, repo)
    assert {f["test_id"] for f in flaky_tests(repo)} == {"m::o1", "m::o2", "m::o3", "m::o4", "m::flake"}


def test_failures_that_do_not_recover_are_not_an_outage(repo, monkeypatch):
    monkeypatch.setattr(config, "MIN_RUNS_FOR_FLAKE", 2)
    with db.connect() as conn, conn.cursor() as cur:
        for att in (1, 2):  # a real regression: 3 tests fail on both attempts
            db.insert_results(cur, repo, 1, att, "c1", "main",
                              [TestCase(f"m::r{i}", "failed", 1.0) for i in range(3)])
        cur.execute(db.BURST_COUNT_QUERY, {"repo": repo, "burst_min": 3})
        assert cur.fetchone()[0] == 0
