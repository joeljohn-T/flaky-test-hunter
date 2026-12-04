import logging
from datetime import datetime

import httpx
import redis
from rq import get_current_job

from . import config, db, github, quarantine
from .junit import parse_junit
from .stats import wilson_lower

log = logging.getLogger(__name__)
COMMENT_MARKER = "<!-- flaky-test-hunter -->"


def delivery_key(delivery_id: str) -> str:
    return f"delivery:{delivery_id}"


def process_workflow_run(payload: dict, delivery_id: str | None = None) -> dict:
    """RQ job. Safe to run more than once for the same run: every write is idempotent.

    If the job fails for the last time, the delivery's dedupe key is cleared so that a
    redelivery from GitHub is processed again instead of being dropped as a duplicate."""
    try:
        return _process(payload)
    except Exception:
        job = get_current_job()
        if delivery_id and (job is None or not job.retries_left):
            redis.Redis.from_url(config.REDIS_URL).delete(delivery_key(delivery_id))
            log.warning("delivery %s failed permanently; dedupe key cleared", delivery_id)
        raise


def _ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def _run_duration(run: dict) -> float:
    start, end = _ts(run.get("run_started_at")), _ts(run.get("updated_at"))
    return max(0.0, (end - start).total_seconds()) if start and end else 0.0


def _process(payload: dict) -> dict:
    run = payload["workflow_run"]
    repo = payload["repository"]["full_name"]
    default_branch = payload["repository"].get("default_branch", "main")
    installation_id = payload["installation"]["id"]
    run_id, attempt = run["id"], run.get("run_attempt", 1)
    sha, branch = run["head_sha"], run.get("head_branch")

    with httpx.Client(timeout=60) as client:
        api = github.RepoAPI(client, github.installation_token(client, installation_id), repo)
        reports = api.junit_reports_for_run(run_id, attempt, run.get("run_started_at"))
        cases = [tc for variant, blob in reports for tc in parse_junit(blob, variant)]

        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO ci_runs (repo, run_id, run_attempt, commit_sha, branch, event,
                                        conclusion, duration_s, html_url)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (repo, run_id, run_attempt) DO UPDATE
                   SET conclusion = EXCLUDED.conclusion, duration_s = EXCLUDED.duration_s""",
                (repo, run_id, attempt, sha, branch, run.get("event"), run.get("conclusion"),
                 _run_duration(run), run.get("html_url")),
            )
            inserted = db.insert_results(cur, repo, run_id, attempt, sha, branch, cases)

        result = {"repo": repo, "run_id": run_id, "attempt": attempt,
                  "parsed": len(cases), "inserted": inserted}
        if not cases:
            return result

        flaky = {f["test_id"]: f for f in flaky_tests(repo)}
        failed = sorted({tc.test_id for tc in cases if tc.status == "failed"})

        if config.ENABLE_PR_COMMENTS and any(t in flaky for t in failed):
            prs = [p["number"] for p in run.get("pull_requests", [])] or api.open_prs_for_commit(sha)
            body = comment_body(run, failed, flaky)
            for pr in prs:
                upsert_comment(api, repo, pr, body)
            result["commented_prs"] = prs

        if config.ENABLE_QUARANTINE:
            result["quarantine_pr"] = quarantine_new_flakes(api, repo, default_branch, run_id, attempt,
                                                            list(flaky.values()))
    log.info("processed %s", result)
    return result


def flaky_tests(repo: str) -> list[dict]:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(db.FLAKY_QUERY, {"repo": repo, "burst_min": config.OUTAGE_MIN_FAILURES})
        rows = cur.fetchall()
    out = []
    for test_id, runs, failures, flips, failed_s, variants in rows:
        if runs < config.MIN_RUNS_FOR_FLAKE:
            continue
        out.append({
            "test_id": test_id, "runs": runs, "failures": failures,
            "flip_commits": flips, "failed_seconds": float(failed_s),
            "variants": [v for v in variants if v],
            "severity": wilson_lower(failures, runs),
        })
    return sorted(out, key=lambda r: r["severity"], reverse=True)


# --- PR comments -------------------------------------------------------------------------

def comment_body(run: dict, failed: list[str], flaky: dict) -> str:
    known = [t for t in failed if t in flaky]
    other = [t for t in failed if t not in flaky]
    lines = [COMMENT_MARKER, "### Flaky Test Hunter", "",
             f"[Run attempt {run.get('run_attempt', 1)}]({run.get('html_url', '')}) on "
             f"`{run['head_sha'][:7]}` had {len(failed)} failing test(s); "
             f"**{len(known)}** of them are known flaky tests.", ""]
    if not other:
        lines += ["**Every failure in this run is a known flake, so a re-run will probably pass.**", ""]
    else:
        lines += [f"{len(other)} failure(s) are *not* known flakes and probably need a look: "
                  + ", ".join(f"`{t}`" for t in other[:10]) + ("…" if len(other) > 10 else ""), ""]
    lines += ["| Known flaky test | Failed / runs | Same-commit flips | Severity* |",
              "|---|---|---|---|"]
    for t in known:
        f = flaky[t]
        lines.append(f"| `{t}` | {f['failures']}/{f['runs']} | {f['flip_commits']} | {f['severity']:.3f} |")
    lines += ["", "<sub>*Lower bound of the 95% Wilson interval on the failure rate. "
              "This comment is updated on every run.</sub>"]
    return "\n".join(lines)


def upsert_comment(api: github.RepoAPI, repo: str, pr: int, body: str) -> bool:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT comment_id FROM pr_comments WHERE repo=%s AND pr_number=%s", (repo, pr))
        row = cur.fetchone()
        if row and api.update_comment(row[0], body):
            cid = row[0]
        else:
            cid = api.create_comment(pr, body)
        cur.execute("""INSERT INTO pr_comments (repo, pr_number, comment_id) VALUES (%s,%s,%s)
                       ON CONFLICT (repo, pr_number) DO UPDATE
                       SET comment_id = EXCLUDED.comment_id, updated_at = now()""", (repo, pr, cid))
    return True


# --- Quarantine PRs ----------------------------------------------------------------------

UNLOCATABLE = "unlocatable"


def quarantine_new_flakes(api: github.RepoAPI, repo: str, base: str, run_id: int, attempt: int,
                          flaky: list[dict]) -> str | None:
    """Open one PR that skips every flake above the threshold not already quarantined."""
    wanted = {f["test_id"]: f for f in flaky if f["severity"] >= config.QUARANTINE_MIN_LOWER_BOUND}
    if not wanted:
        return None
    # Claim rows first so two concurrent jobs never open duplicate PRs.
    with db.connect() as conn, conn.cursor() as cur:
        claimed = []
        for t in wanted:
            cur.execute("INSERT INTO quarantine (repo, test_id) VALUES (%s,%s) "
                        "ON CONFLICT DO NOTHING RETURNING test_id", (repo, t))
            if cur.fetchone():
                claimed.append(t)
    if not claimed:
        return None

    branch, pr_url = None, None
    try:
        base_sha = api.branch_sha(base)
        repo_paths = api.tree_paths(base_sha)
        files: dict[str, list] = {}   # path -> [new_source, blob_sha, original_source]
        placed, missing = [], []
        for t in claimed:
            path = _place_marker(api, base_sha, repo_paths, files, t, wanted[t])
            if path:
                placed.append((t, path))
            else:
                missing.append(t)
        changed = {p: v for p, v in files.items() if v[0] != v[2]}
        if changed:
            branch = f"flaky-test-hunter/quarantine-{run_id}-{attempt}"
            api.create_branch(branch, base_sha)
            for path, (new, blob_sha, _) in changed.items():
                api.put_file(path, branch, new, blob_sha, f"Quarantine flaky tests in {path}")
            pr_url = api.create_pr(branch, base, quarantine_title(placed), quarantine_body(placed, wanted))
        with db.connect() as conn, conn.cursor() as cur:
            for t, _ in placed:
                cur.execute("UPDATE quarantine SET pr_url=%s WHERE repo=%s AND test_id=%s", (pr_url, repo, t))
            for t in missing:
                cur.execute("UPDATE quarantine SET pr_url=%s WHERE repo=%s AND test_id=%s",
                            (UNLOCATABLE, repo, t))
                log.warning("could not locate source for %s", t)
        return pr_url
    except Exception:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM quarantine WHERE repo=%s AND test_id = ANY(%s) AND pr_url IS NULL",
                        (repo, claimed))
        if branch and not pr_url:
            api.delete_branch(branch)
        raise


def _place_marker(api, base_sha, repo_paths, files, test_id, flake) -> str | None:
    """Add the skip marker to the first file that really defines the test; return its path."""
    for relpath, classes, func in quarantine.locate_candidates(test_id):
        for path in quarantine.match_paths(relpath, repo_paths):
            if path not in files:
                got = api.get_file(path, base_sha)
                if got is None:
                    continue
                files[path] = [got[0], got[1], got[0]]
            new = quarantine.add_skip_marker(files[path][0], classes, func, quarantine.reason_for(flake))
            if new is not None:
                files[path][0] = new
                return path
    return None


def quarantine_title(placed: list) -> str:
    return (f"Quarantine flaky test {placed[0][0]}" if len(placed) == 1
            else f"Quarantine {len(placed)} flaky tests")


def quarantine_body(placed: list, wanted: dict) -> str:
    rows = "\n".join(
        f"| `{t}` | `{p}` | {wanted[t]['failures']}/{wanted[t]['runs']} | "
        f"{wanted[t]['flip_commits']} | {wanted[t]['severity']:.3f} |" for t, p in placed)
    return (
        "Flaky Test Hunter found these tests both **passing and failing on the same commit**, "
        f"with a 95% Wilson lower bound on their failure rate of at least "
        f"{config.QUARANTINE_MIN_LOWER_BOUND}.\n\n"
        "| Test | File | Failed / runs | Same-commit flips | Severity |\n|---|---|---|---|---|\n"
        f"{rows}\n\n"
        "This PR adds `@pytest.mark.skip` so they stop blocking CI. Fix the root cause, then remove "
        "the marker. If you close this PR without merging, the tests stay recorded as quarantined; "
        "delete their rows from the `quarantine` table to let the bot propose them again.")
