"""Repo-level numbers for the dashboard. Everything is computed from stored CI history."""
from . import config, db
from .worker import flaky_tests


def repos() -> list[str]:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT repo FROM ci_runs UNION SELECT repo FROM test_results ORDER BY 1")
        return [r[0] for r in cur.fetchall()]


def summary(repo: str) -> dict:
    flaky = flaky_tests(repo)
    flaky_ids = {f["test_id"] for f in flaky}
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*), COALESCE(SUM(duration_s),0), COUNT(DISTINCT commit_sha) "
                    "FROM ci_runs WHERE repo=%s", (repo,))
        attempts, ci_seconds, commits = cur.fetchone()
        cur.execute(db.RUN_FAILURES_QUERY, {"repo": repo})
        failed_runs = cur.fetchall()
        cur.execute("SELECT test_id, pr_url FROM quarantine WHERE repo=%s", (repo,))
        quarantined = dict(cur.fetchall())
        cur.execute("SELECT COUNT(DISTINCT test_id) FROM test_results WHERE repo=%s", (repo,))
        (tests_seen,) = cur.fetchone()
        cur.execute(db.BURST_COUNT_QUERY, {"repo": repo, "burst_min": config.OUTAGE_MIN_FAILURES})
        (outage_attempts,) = cur.fetchone()

    # A failed run attempt is "flaky-only" when every test that failed in it is a known flake:
    # the time it took was wasted, because a re-run is what fixes it.
    flaky_only = [r for r in failed_runs if r[3] and set(r[3]) <= flaky_ids]
    for f in flaky:
        f["failure_rate"] = f["failures"] / f["runs"] if f["runs"] else 0.0
        f["quarantine_pr"] = quarantined.get(f["test_id"])
    return {
        "repo": repo,
        "run_attempts": attempts,
        "commits": commits,
        "tests_seen": tests_seen,
        "ci_seconds_total": float(ci_seconds),
        "failed_run_attempts": len(failed_runs),
        "flaky_only_failed_attempts": len(flaky_only),
        "flake_rate": len(flaky_only) / attempts if attempts else 0.0,
        "ci_seconds_wasted": float(sum(r[2] or 0 for r in flaky_only)),
        "flaky_tests": flaky,
        "quarantined": len(quarantined),
        "outage_attempts_excluded": outage_attempts,
    }
