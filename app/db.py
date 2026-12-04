import logging
import time
from pathlib import Path

import psycopg

from . import config

log = logging.getLogger(__name__)
SCHEMA = Path(__file__).with_name("schema.sql")
_MIGRATE_LOCK = 0x46544801  # arbitrary advisory-lock id


def connect() -> psycopg.Connection:
    return psycopg.connect(config.DATABASE_URL)


def migrate(retries: int = 30, delay_s: float = 2.0) -> None:
    """Apply schema.sql (idempotent). Waits for the database to come up."""
    for attempt in range(1, retries + 1):
        try:
            with connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATE_LOCK,))
                cur.execute(SCHEMA.read_text())
            log.info("schema applied")
            return
        except psycopg.OperationalError as e:
            if attempt == retries:
                raise
            log.warning("database not ready (%s), retry %d/%d", e.__class__.__name__, attempt, retries)
            time.sleep(delay_s)


def insert_results(cur, repo, run_id, attempt, sha, branch, cases) -> int:
    inserted = 0
    for tc in cases:
        cur.execute(
            """INSERT INTO test_results
               (repo, run_id, run_attempt, commit_sha, branch, test_id, status, duration_s)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (repo, run_id, run_attempt, test_id) DO NOTHING""",
            (repo, run_id, attempt, sha, branch, tc.test_id, tc.status, tc.duration_s),
        )
        inserted += cur.rowcount
    return inserted


# A test is a flake candidate when it both passed and failed on the same commit.
FLAKY_QUERY = """
WITH per_test AS (
    SELECT test_id,
           COUNT(*) FILTER (WHERE status <> 'skipped')            AS runs,
           COUNT(*) FILTER (WHERE status = 'failed')              AS failures,
           SUM(duration_s) FILTER (WHERE status = 'failed')       AS failed_seconds
    FROM test_results WHERE repo = %(repo)s GROUP BY test_id
),
flips AS (
    SELECT test_id, COUNT(*) AS flip_commits FROM (
        SELECT test_id, commit_sha
        FROM test_results
        WHERE repo = %(repo)s AND status <> 'skipped'
        GROUP BY test_id, commit_sha
        HAVING COUNT(*) FILTER (WHERE status='passed') > 0
           AND COUNT(*) FILTER (WHERE status='failed') > 0
    ) s GROUP BY test_id
)
SELECT p.test_id, p.runs, p.failures, COALESCE(f.flip_commits, 0) AS flip_commits,
       COALESCE(p.failed_seconds, 0) AS failed_seconds
FROM per_test p LEFT JOIN flips f USING (test_id)
WHERE COALESCE(f.flip_commits, 0) > 0
"""

# Run attempts that failed, and whether every failed test in them is a known flake.
RUN_FAILURES_QUERY = """
SELECT r.run_id, r.run_attempt, r.duration_s,
       ARRAY_AGG(t.test_id) FILTER (WHERE t.status = 'failed') AS failed_tests
FROM ci_runs r
LEFT JOIN test_results t
       ON t.repo = r.repo AND t.run_id = r.run_id AND t.run_attempt = r.run_attempt
WHERE r.repo = %(repo)s
GROUP BY r.run_id, r.run_attempt, r.duration_s, r.conclusion
HAVING r.conclusion = 'failure'
"""
