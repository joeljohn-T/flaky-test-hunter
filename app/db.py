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
               (repo, run_id, run_attempt, commit_sha, branch, variant, test_id, status, duration_s)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (repo, run_id, run_attempt, variant, test_id) DO NOTHING""",
            (repo, run_id, attempt, sha, branch, tc.variant, tc.test_id, tc.status, tc.duration_s),
        )
        inserted += cur.rowcount
    return inserted


# Outage bursts: a run attempt (of one variant) in which at least %(burst_min)s tests failed and
# EVERY one of them passed on another run of the same commit. That pattern is what an
# infrastructure problem (network, runner, service down) looks like, so those attempts are left
# out of the flaky-test statistics entirely. A real flaky test is still found through its
# other, independent failures. burst_min = 0 disables the filter.
BURSTS_CTE = """
failed AS (
    SELECT f.run_id, f.run_attempt, f.variant,
           EXISTS (SELECT 1 FROM test_results p
                   WHERE p.repo = f.repo AND p.commit_sha = f.commit_sha AND p.variant = f.variant
                     AND p.test_id = f.test_id AND p.status = 'passed') AS recovered
    FROM test_results f
    WHERE f.repo = %(repo)s AND f.status = 'failed'
),
bursts AS (
    SELECT run_id, run_attempt, variant
    FROM failed
    GROUP BY run_id, run_attempt, variant
    HAVING %(burst_min)s > 0 AND COUNT(*) >= %(burst_min)s AND BOOL_AND(recovered)
),
clean AS (
    SELECT t.* FROM test_results t
    WHERE t.repo = %(repo)s
      AND NOT EXISTS (SELECT 1 FROM bursts b WHERE b.run_id = t.run_id
                      AND b.run_attempt = t.run_attempt AND b.variant = t.variant)
)"""

# A test is a flake candidate when, within ONE variant (e.g. one matrix leg), it both passed
# and failed on the same commit. Its runs and failures are then counted only in the variants
# where it flipped, so a leg where it fails deterministically (a platform bug) does not
# inflate its failure rate.
FLAKY_QUERY = "WITH" + BURSTS_CTE + """,
flip_groups AS (
    SELECT test_id, variant, commit_sha
    FROM clean
    WHERE status <> 'skipped'
    GROUP BY test_id, variant, commit_sha
    HAVING COUNT(*) FILTER (WHERE status = 'passed') > 0
       AND COUNT(*) FILTER (WHERE status = 'failed') > 0
),
flaky_variants AS (SELECT DISTINCT test_id, variant FROM flip_groups),
per_test AS (
    SELECT t.test_id,
           COUNT(*) FILTER (WHERE t.status <> 'skipped')          AS runs,
           COUNT(*) FILTER (WHERE t.status = 'failed')            AS failures,
           SUM(t.duration_s) FILTER (WHERE t.status = 'failed')   AS failed_seconds
    FROM clean t JOIN flaky_variants v USING (test_id, variant)
    GROUP BY t.test_id
),
flips AS (
    SELECT test_id, COUNT(DISTINCT commit_sha) AS flip_commits,
           ARRAY_AGG(DISTINCT variant) AS variants
    FROM flip_groups GROUP BY test_id
)
SELECT p.test_id, p.runs, p.failures, f.flip_commits, COALESCE(p.failed_seconds, 0), f.variants
FROM per_test p JOIN flips f USING (test_id)
"""

BURST_COUNT_QUERY = "WITH" + BURSTS_CTE + " SELECT COUNT(*) FROM bursts"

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
