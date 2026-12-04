"""Run Flaky Test Hunter over the existing CI history of any public GitHub repository.

The live app learns from webhooks as runs finish. This script feeds it the past instead: it lists
completed workflow runs, downloads the JUnit artifacts of every run attempt, and stores them with
exactly the same code the worker uses (artifact selection, attempt attribution, JUnit parsing,
`db.insert_results`). It then prints what `flaky_tests()` reports for that repository.

It only reads: it never comments, opens PRs or writes to the scanned repository.

    GH_TOKEN=... python -m scripts.backfill dask/distributed --workflow tests.yaml \
        --since 2026-09-05 --artifact-pattern 'ci1$' --out scan.json

The token only needs public read access (e.g. `gh auth token`). It is never printed. Runs that
are already stored are skipped, so an interrupted backfill can simply be started again.
"""
import argparse
import json
import logging
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

from app import config, db, github
from app.junit import parse_junit
from app.worker import _run_duration, flaky_tests

log = logging.getLogger("backfill")


class GitHub:
    """Read-only REST client that waits out rate limits and retries transient errors."""

    def __init__(self, token: str, workers: int):
        self.c = httpx.Client(timeout=120, limits=httpx.Limits(max_connections=workers + 2))
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28"}
        self.requests = 0
        self._lock = threading.Lock()

    def get(self, url: str, **kw) -> httpx.Response:
        if url.startswith("/"):
            url = config.GITHUB_API + url
        for attempt in range(8):
            try:
                r = self.c.get(url, headers=self.h, follow_redirects=True, **kw)
            except httpx.TransportError as e:
                log.warning("transport error %s, retrying", e.__class__.__name__)
                time.sleep(2 ** attempt)
                continue
            with self._lock:
                self.requests += 1
            if r.status_code in (403, 429) and (r.headers.get("x-ratelimit-remaining") == "0"
                                                or "retry-after" in r.headers):
                wait = int(r.headers.get("retry-after") or 0) or \
                    max(0, int(r.headers.get("x-ratelimit-reset", time.time() + 60)) - int(time.time()))
                log.warning("rate limited; sleeping %ds", wait + 5)
                time.sleep(wait + 5)
                continue
            if r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            return r
        r.raise_for_status()
        return r

    def json(self, url: str, **kw) -> dict:
        r = self.get(url, **kw)
        r.raise_for_status()
        return r.json()


def list_runs(gh: GitHub, repo: str, workflow: str | None, since: str | None, limit: int) -> list[dict]:
    base = f"/repos/{repo}/actions/workflows/{workflow}/runs" if workflow else f"/repos/{repo}/actions/runs"
    params = {"status": "completed", "per_page": 100}
    if since:
        params["created"] = f">={since}"
    runs: list[dict] = []
    for page in range(1, 11):  # the API serves at most 1000 results per query
        d = gh.json(base, params={**params, "page": page})
        runs += d.get("workflow_runs", [])
        if len(runs) >= limit or len(runs) >= d.get("total_count", 0) or not d.get("workflow_runs"):
            break
    return runs[:limit]


def list_artifacts(gh: GitHub, repo: str, run_id: int) -> list[dict]:
    arts: list[dict] = []
    for page in range(1, 11):
        d = gh.json(f"/repos/{repo}/actions/runs/{run_id}/artifacts", params={"per_page": 100, "page": page})
        arts += d.get("artifacts", [])
        if len(arts) >= d.get("total_count", 0) or not d.get("artifacts"):
            break
    return arts


def attempts_of(gh: GitHub, repo: str, run: dict) -> list[dict]:
    """One dict per attempt of a run, each with its own run_started_at / conclusion."""
    n = run.get("run_attempt", 1)
    if n == 1:
        return [run]
    return [gh.json(f"/repos/{repo}/actions/runs/{run['id']}/attempts/{i}") for i in range(1, n + 1)]


def stored(repo: str) -> set[tuple[int, int]]:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT run_id, run_attempt FROM ci_runs WHERE repo=%s", (repo,))
        return {(r, a) for r, a in cur.fetchall()}


def backfill_attempt(gh: GitHub, pool: ThreadPoolExecutor, repo: str, att: dict,
                     artifacts: list[dict], next_started_at: str | None) -> tuple[int, int]:
    attempt = att.get("run_attempt", 1)
    chosen = [a for a in github.select_artifacts(artifacts, att.get("run_started_at"))
              # artifacts made after the NEXT attempt started belong to that attempt
              if not (next_started_at and a.get("created_at", "") >= next_started_at)]

    def fetch(art):
        r = gh.get(art["archive_download_url"])
        if r.status_code in (404, 410):  # expired or deleted meanwhile
            return []
        r.raise_for_status()
        return github.reports_from_zip(r.content, art["name"], attempt)

    reports = [rep for reps in pool.map(fetch, chosen) for rep in reps]
    cases = [tc for variant, blob in reports for tc in parse_junit(blob, variant)]
    with db.connect() as conn, conn.cursor() as cur:  # one transaction: results + run marker
        inserted = db.insert_results(cur, repo, att["id"], attempt, att["head_sha"],
                                     att.get("head_branch"), cases)
        cur.execute(
            """INSERT INTO ci_runs (repo, run_id, run_attempt, commit_sha, branch, event,
                                    conclusion, duration_s, html_url)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (repo, run_id, run_attempt) DO UPDATE
               SET conclusion = EXCLUDED.conclusion, duration_s = EXCLUDED.duration_s""",
            (repo, att["id"], attempt, att["head_sha"], att.get("head_branch"), att.get("event"),
             att.get("conclusion"), _run_duration(att), att.get("html_url")))
    return len(chosen), inserted


def summary(repo: str) -> dict:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*), COUNT(DISTINCT commit_sha) FROM ci_runs WHERE repo=%s", (repo,))
        attempts, commits = cur.fetchone()
        cur.execute("""SELECT COUNT(*), COUNT(DISTINCT test_id), COUNT(DISTINCT variant),
                              COUNT(*) FILTER (WHERE status='failed')
                       FROM test_results WHERE repo=%s""", (repo,))
        results, tests, variants, failed = cur.fetchone()
        cur.execute(db.BURST_COUNT_QUERY, {"repo": repo, "burst_min": config.OUTAGE_MIN_FAILURES})
        bursts = cur.fetchone()[0]
    return {"run_attempts": attempts, "commits": commits, "test_results": results,
            "distinct_tests": tests, "variants": variants, "failed_results": failed,
            "outage_bursts_excluded": bursts}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repo", help="owner/name")
    p.add_argument("--workflow", help="workflow file name or id, e.g. tests.yaml (default: all)")
    p.add_argument("--since", help="only runs created on or after this date (YYYY-MM-DD)")
    p.add_argument("--max-runs", type=int, default=400)
    p.add_argument("--repeated-only", action="store_true",
                   help="only runs of commits that CI tested more than once (the only runs in "
                        "which a same-commit flip can appear); saves disk and API quota")
    p.add_argument("--artifact-pattern", help="regex on artifact names (default: ARTIFACT_NAME_PATTERN)")
    p.add_argument("--workers", type=int, default=6, help="parallel artifact downloads")
    p.add_argument("--out", help="write the summary and flaky tests to this JSON file")
    p.add_argument("--report-only", action="store_true", help="skip downloading, just report")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its URLs carry signed download links
    if a.artifact_pattern:
        config.ARTIFACT_NAME_PATTERN = a.artifact_pattern
    db.migrate()

    meta = {"repo": a.repo, "workflow": a.workflow, "since": a.since, "repeated_only": a.repeated_only,
            "artifact_pattern": config.ARTIFACT_NAME_PATTERN,
            "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if not a.report_only:
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            sys.exit("set GH_TOKEN (read-only access is enough)")
        gh = GitHub(token, a.workers)
        runs = list_runs(gh, a.repo, a.workflow, a.since, a.max_runs)
        if a.repeated_only:
            per_sha = Counter(r["head_sha"] for r in runs)
            runs = [r for r in runs if per_sha[r["head_sha"]] > 1 or r.get("run_attempt", 1) > 1]
        done = stored(a.repo)
        log.info("%d completed runs listed, %d attempts already stored", len(runs), len(done))
        meta["runs_listed"] = len(runs)
        if runs:
            meta["first_run"] = min(r["created_at"] for r in runs)
            meta["last_run"] = max(r["created_at"] for r in runs)
        with ThreadPoolExecutor(a.workers) as pool:
            for i, run in enumerate(runs, 1):
                n = run.get("run_attempt", 1)
                if all((run["id"], k) in done for k in range(1, n + 1)):
                    continue
                artifacts = list_artifacts(gh, a.repo, run["id"])
                atts = attempts_of(gh, a.repo, run)
                for k, att in enumerate(atts):
                    if (run["id"], att.get("run_attempt", 1)) in done:
                        continue
                    nxt = atts[k + 1].get("run_started_at") if k + 1 < len(atts) else None
                    files, inserted = backfill_attempt(gh, pool, a.repo, att, artifacts, nxt)
                    log.info("[%d/%d] run %s attempt %s (%s, %s): %d artifacts, %d results; %d requests",
                             i, len(runs), run["id"], att.get("run_attempt", 1), run.get("event"),
                             att.get("conclusion"), files, inserted, gh.requests)

    flaky = flaky_tests(a.repo)
    out = {**meta, **summary(a.repo), "flaky_tests": flaky}
    print(json.dumps({k: v for k, v in out.items() if k != "flaky_tests"}, indent=2))
    print(f"\n{len(flaky)} flaky tests (min runs {config.MIN_RUNS_FOR_FLAKE}, "
          f"outage filter >= {config.OUTAGE_MIN_FAILURES})")
    print(f"{'severity':>8} {'failed/runs':>12} {'flips':>5}  test")
    for f in flaky:
        print(f"{f['severity']:8.3f} {f['failures']:>5}/{f['runs']:<6} {f['flip_commits']:>5}  {f['test_id']}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2, default=str)


if __name__ == "__main__":
    main()
