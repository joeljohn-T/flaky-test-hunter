"""Seeded benchmark: measure recall and precision of the flaky-test detector.

It generates a pytest suite whose tests have a KNOWN ground truth, executes it with real
pytest (real JUnit XML) over a simulated commit history, ingests the reports with the
same code the worker uses (parse_junit + db.insert_results), runs the same detector
(worker.flaky_tests) and compares against the labels. Nothing here is estimated.

CI model: every commit is tested once; if anything fails, the developer re-runs CI on the
same commit, up to --max-attempts times, stopping at the first green run.

Test categories (ground truth in brackets):
  stable      [not flaky]  always pass
  flaky-p     [flaky]      fail independently with probability p on each execution
  regression  [not flaky]  a real bug: fail on every attempt for a window of commits
  outage      [not flaky]  test code is fine, but a simulated CI infrastructure outage on
                           attempt 1 of a few commits makes a group of them fail together
                           (a known blind spot of same-commit flip detection)

Usage (needs DATABASE_URL):  python -m benchmark.run_benchmark --seeds 1 2 3
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app import config, db
from app.junit import parse_junit
from app.worker import flaky_tests

FLAKY_RATES = [0.01, 0.02, 0.05, 0.05, 0.10, 0.10, 0.20, 0.30, 0.50]
N_STABLE = 30
REGRESSIONS = [(5, 8), (12, 13), (20, 26), (31, 32)]   # [start, end) commit windows
N_OUTAGE_TESTS = 4
OUTAGE_COMMITS = {9, 27}

TEST_FILE = '''
import os, random, json
SPEC = json.loads(os.environ["BENCH_SPEC"])
SEED, COMMIT, ATTEMPT = (int(os.environ[k]) for k in ("BENCH_SEED", "BENCH_COMMIT", "BENCH_ATTEMPT"))

def _run(name):
    kind, arg = SPEC[name]
    if kind == "flaky":
        assert random.Random(f"{SEED}:{COMMIT}:{ATTEMPT}:{name}").random() >= arg, "flaked"
    elif kind == "regression":
        assert not (arg[0] <= COMMIT < arg[1]), "real bug"
    elif kind == "outage":
        assert not (COMMIT in arg and ATTEMPT == 1), "infrastructure outage"
'''


def build_suite(root: Path) -> dict:
    spec = {}
    for i in range(N_STABLE):
        spec[f"test_stable_{i:02d}"] = ["stable", None]
    for i, p in enumerate(FLAKY_RATES):
        spec[f"test_flaky_{i}_p{int(p * 100):02d}"] = ["flaky", p]
    for i, w in enumerate(REGRESSIONS):
        spec[f"test_regression_{i}"] = ["regression", list(w)]
    for i in range(N_OUTAGE_TESTS):
        spec[f"test_outage_{i}"] = ["outage", sorted(OUTAGE_COMMITS)]
    body = TEST_FILE + "".join(f"\n\ndef {n}():\n    _run({n!r})\n" for n in spec)
    (root / "test_bench.py").write_text(body)
    return spec


def run_pytest(root: Path, spec: dict, seed: int, commit: int, attempt: int) -> bytes:
    xml = root / f"r-{commit}-{attempt}.xml"
    env = {**os.environ, "BENCH_SPEC": json.dumps(spec), "BENCH_SEED": str(seed),
           "BENCH_COMMIT": str(commit), "BENCH_ATTEMPT": str(attempt)}
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    f"--junitxml={xml}", str(root / "test_bench.py")],
                   cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return xml.read_bytes()


def run_seed(seed: int, commits: int, max_attempts: int, keep: bool) -> dict:
    repo = f"benchmark/seeded-{seed}"
    with db.connect() as conn:
        conn.execute("DELETE FROM test_results WHERE repo=%s", (repo,))
    executions = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        spec = build_suite(root)
        run_id = 0
        for commit in range(commits):
            sha = f"{seed:04d}{commit:036d}"
            for attempt in range(1, max_attempts + 1):
                run_id += 1
                cases = parse_junit(run_pytest(root, spec, seed, commit, attempt))
                executions += 1
                with db.connect() as conn, conn.cursor() as cur:
                    db.insert_results(cur, repo, run_id, attempt, sha, "main", cases)
                if all(c.status != "failed" for c in cases):
                    break

    detected = {f["test_id"].split("::")[-1]: f for f in flaky_tests(repo)}
    if not keep:
        with db.connect() as conn:
            conn.execute("DELETE FROM test_results WHERE repo=%s", (repo,))

    def score(flagged: set) -> dict:
        truth = {n for n, (k, _) in spec.items() if k == "flaky"}
        tp, fp, fn = len(flagged & truth), len(flagged - truth), len(truth - flagged)
        return {"tp": tp, "fp": fp, "fn": fn,
                "precision": tp / (tp + fp) if tp + fp else None,
                "recall": tp / (tp + fn) if tp + fn else None,
                "false_positives": sorted(flagged - truth), "missed": sorted(truth - flagged)}

    quarantined = {n for n, f in detected.items() if f["severity"] >= config.QUARANTINE_MIN_LOWER_BOUND}
    return {"seed": seed, "commits": commits, "pytest_executions": executions,
            "detected": score(set(detected)), "quarantined": score(quarantined),
            "per_test": {n: {"kind": spec[n][0], "rate": spec[n][1] if spec[n][0] == "flaky" else None,
                             "detected": n in detected, "quarantined": n in quarantined,
                             **({k: detected[n][k] for k in ("runs", "failures", "flip_commits", "severity")}
                                if n in detected else {})}
                         for n in spec if spec[n][0] != "stable" or n in detected}}


def pooled(results: list[dict], key: str) -> dict:
    tp = sum(r[key]["tp"] for r in results)
    fp = sum(r[key]["fp"] for r in results)
    fn = sum(r[key]["fn"] for r in results)
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": tp / (tp + fp) if tp + fp else None, "recall": tp / (tp + fn) if tp + fn else None}


def fmt(x):
    return "n/a" if x is None else f"{x:.3f}"


def report(results: list[dict], args) -> str:
    pd, pq = pooled(results, "detected"), pooled(results, "quarantined")
    lines = [
        "# Benchmark results", "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M:%S %Z')} by `python -m benchmark.run_benchmark "
        f"--seeds {' '.join(map(str, args.seeds))} --commits {args.commits} --max-attempts {args.max_attempts} "
        f"--outage-tests {args.outage_tests}`.",
        "Every number below was measured by executing real pytest runs and the production detector; "
        "see the docstring of `benchmark/run_benchmark.py` for the setup.", "",
        f"Suite per seed: {N_STABLE} stable, {len(FLAKY_RATES)} flaky (p = {', '.join(map(str, FLAKY_RATES))}), "
        f"{len(REGRESSIONS)} real regressions, {N_OUTAGE_TESTS} tests hit by a CI outage on "
        f"{len(OUTAGE_COMMITS)} commits. Thresholds: MIN_RUNS_FOR_FLAKE={config.MIN_RUNS_FOR_FLAKE}, "
        f"QUARANTINE_MIN_LOWER_BOUND={config.QUARANTINE_MIN_LOWER_BOUND}, "
        f"OUTAGE_MIN_FAILURES={config.OUTAGE_MIN_FAILURES} (0 = outage filter off).", "",
        "## Pooled over all seeds", "",
        "| Stage | TP | FP | FN | Precision | Recall |", "|---|---|---|---|---|---|",
        f"| Detected (flagged as flaky) | {pd['tp']} | {pd['fp']} | {pd['fn']} | {fmt(pd['precision'])} | {fmt(pd['recall'])} |",
        f"| Quarantined (severity ≥ threshold) | {pq['tp']} | {pq['fp']} | {pq['fn']} | {fmt(pq['precision'])} | {fmt(pq['recall'])} |",
        "", "## Per seed", "",
        "| Seed | pytest runs | Detected P / R | Quarantined P / R | False positives | Missed flaky tests |",
        "|---|---|---|---|---|---|"]
    for r in results:
        d, q = r["detected"], r["quarantined"]
        lines.append(f"| {r['seed']} | {r['pytest_executions']} | {fmt(d['precision'])} / {fmt(d['recall'])} | "
                     f"{fmt(q['precision'])} / {fmt(q['recall'])} | {', '.join(d['false_positives']) or '-'} | "
                     f"{', '.join(d['missed']) or '-'} |")
    lines += ["", "## Recall by true flake rate (detected stage, all seeds)", "",
              "| Flake rate p | Detected / instances |", "|---|---|"]
    by_rate: dict = {}
    for r in results:
        for n, t in r["per_test"].items():
            if t["kind"] == "flaky":
                hit, tot = by_rate.get(t["rate"], (0, 0))
                by_rate[t["rate"]] = (hit + t["detected"], tot + 1)
    for p in sorted(by_rate):
        lines.append(f"| {p} | {by_rate[p][0]} / {by_rate[p][1]} |")
    lines += ["", "## Non-flaky tests that were flagged, by category", "",
              "| Category | Flagged / instances |", "|---|---|"]
    for kind in ("stable", "regression", "outage"):
        flagged = sum(1 for r in results for t in r["per_test"].values() if t["kind"] == kind and t["detected"])
        total = len(results) * {"stable": N_STABLE, "regression": len(REGRESSIONS), "outage": N_OUTAGE_TESTS}[kind]
        lines.append(f"| {kind} | {flagged} / {total} |")
    return "\n".join(lines) + "\n"


def main():
    global N_OUTAGE_TESTS
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    ap.add_argument("--commits", type=int, default=40)
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--outage-tests", type=int, default=N_OUTAGE_TESTS,
                    help="how many tests a simulated CI outage breaks at once")
    ap.add_argument("--outage-min-failures", type=int, default=None,
                    help="override OUTAGE_MIN_FAILURES (0 turns the outage filter off)")
    ap.add_argument("--keep", action="store_true", help="keep benchmark rows in the database")
    ap.add_argument("--out", default=str(Path(__file__).parent))
    ap.add_argument("--name", default="", help="output file name (default: results)")
    args = ap.parse_args()
    N_OUTAGE_TESTS = args.outage_tests
    if args.outage_min_failures is not None:
        config.OUTAGE_MIN_FAILURES = args.outage_min_failures
    db.migrate()
    results = []
    for s in args.seeds:
        t0 = time.time()
        results.append(run_seed(s, args.commits, args.max_attempts, args.keep))
        r = results[-1]
        print(f"seed {s}: {r['pytest_executions']} pytest runs in {time.time() - t0:.0f}s, "
              f"detected P={fmt(r['detected']['precision'])} R={fmt(r['detected']['recall'])}", flush=True)
    out = Path(args.out)
    name = args.name or "results"
    (out / f"{name}.json").write_text(json.dumps({"args": vars(args), "results": results}, indent=2))
    md = report(results, args)
    (out / f"{name}.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
