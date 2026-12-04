# Flaky Test Hunter

A GitHub App that finds flaky tests from your CI history, comments on pull requests when a
failure is a known flake, and opens pull requests that quarantine the worst offenders.

**How it decides a test is flaky.** A test is a flake candidate only if it both **passed and
failed on the same commit** (a re-run, or another run of the same SHA). Candidates with at
least `MIN_RUNS_FOR_FLAKE` runs are ranked by the lower bound of the 95% Wilson score interval
on their failure rate, so 1 failure in 2 runs does not outrank 20 in 100. Tests whose lower
bound is at least `QUARANTINE_MIN_LOWER_BOUND` get a quarantine PR.

## See it working

Installed on [joeljohn-T/flaky-demo](https://github.com/joeljohn-T/flaky-demo), a repository with
two deliberately flaky tests (failing 30% and 10% of the time) and two stable ones:

- **Quarantine PR opened by the bot:** [flaky-demo#1](https://github.com/joeljohn-T/flaky-demo/pull/1)
  adds `@pytest.mark.skip` to `test_flaky_30_percent` only.
- **PR comment from the bot:** [flaky-demo#2](https://github.com/joeljohn-T/flaky-demo/pull/2)
  says "every failure in this run is a known flake, so a re-run will probably pass".
- **Dashboard** for the same repository. Both flaky tests are found, the stable tests are not:

![Dashboard](docs/dashboard.png)

**Benchmark** (seeded, 5 seeds, about 500 real pytest executions per configuration):

| Configuration | Precision | Recall | Outage-hit tests wrongly flagged |
|---|---|---|---|
| Same-commit flip detection only ([results](benchmark/results_before_outage_filter.md)) | 0.672 | 0.911 | 20 / 20 |
| **+ outage-burst filter (default)** ([results](benchmark/results.md)) | **0.911** | **0.911** | **4 / 20** |
| + filter, outages hitting only 2 tests ([results](benchmark/results_outage_2_tests.md)) | 0.872 | 0.911 | 6 / 10 |

At the quarantine threshold, precision is **1.000** and recall **0.667** in every configuration.
No stable test (0/150) or real regression (0/20) was ever flagged. See *Limitations* below for
what the remaining false positives are.

## Real-world scan: dask/distributed

The benchmark has ground truth; a real project does not. So I ran the unchanged detector over
the CI history of [dask/distributed](https://github.com/dask/distributed), a large async
codebase with a well-known flaky-test problem, and then checked each flagged test against what
the project's own maintainers say about it. Nothing was posted to that repository.

**What was scanned** (`scripts/backfill.py`, scanned 2026-12-04; data in
[`scans/dask-distributed.json`](scans/dask-distributed.json)):

| | |
|---|---|
| Workflow | `tests.yaml`, runs from 2026-09-05 to 2026-12-04 |
| Runs | 204 runs / 211 run attempts (181 nightly scheduled runs, 7 re-run attempts) on 22 commits |
| Same code, many runs | main sat on commit `dc182bd` while the nightly schedule ran it **153 times** |
| Matrix legs | 8 of 48: py3.13 on ubuntu, ubuntu-arm and windows, py3.15 on macOS, both test partitions |
| Results | 2,579,688 test results, 4,195 distinct tests, 118 failures |

**Found:** 64 tests failed at least once. **40** both passed and failed on the same commit
in the same matrix leg and were flagged; they account for 92 of the 118 failures. One attempt
was excluded as an outage burst. **3** are above the quarantine threshold:

| Test | Failed / runs | Commits with a flip | Leg | Upstream says flaky? |
|---|---|---|---|---|
| `test_gc.py::test_gc_diagnosis_cpu_time` | 22 / 199 | 7 | windows | no record found |
| `test_scheduler.py::test_rebalance_dead_recipient` | 3 / 32 | 3 | macOS | no record found |
| `test_steal.py::test_dont_steal_long_running_tasks` | 14 / 396 | 3 | ubuntu, windows | yes: fixed as flaky in [#2218](https://github.com/dask/distributed/pull/2218) and [#6197](https://github.com/dask/distributed/pull/6197), still flaky |

**Upstream evidence** (`scripts/upstream_evidence.py`, details in
[`scans/dask-distributed-evidence.json`](scans/dask-distributed-evidence.json)):
**11 of the 40** flagged tests are already treated as flaky by the dask maintainers.
A test counts only if its source carries a flaky marker, or an issue, PR or commit that says
flaky/flake/intermittent names *this* test. A same-named test in another file does not count,
and neither does a catch-all issue. Examples: `test_closed_input_only_worker_during_transfer` and
`test_memory` were fixed as flaky upstream on 2026-11-25
([#9405](https://github.com/dask/distributed/pull/9405), [#9404](https://github.com/dask/distributed/pull/9404));
every failure the scan saw happened before that, in September and October. `test_scheduler_bokeh.py::test_simple`
carries `xfail(reason="Very flaky on Windows CI")`. Seven others have "Fix flaky …" or
"Flaky `…`" issues or PRs.

**How to read this honestly:**

- **11/40 is not precision.** "No record found" does not mean a test is stable: the other 29
  all passed and failed on identical code, which is the definition of flaky used here. It means
  nobody has filed them, and 2 of the top 3 are in that group.
- **Most flagged tests failed once or twice** in about 200 runs. They are real flips, but with
  severities around 0.001 they are reported and never quarantined.
- **Tests dask already marks `@pytest.mark.flaky` are retried in-run** by pytest-rerunfailures,
  so they mostly look green in JUnit and are under-counted here.
- **8 of 48 legs and only commits run more than once** were scanned, to fit about 2.6M rows on a
  laptop (the full matrix would be about 36M rows, about 22 GB). Same-commit flips can only
  appear on commits run more than once.

Reproduce (needs a GitHub token with public read access; nothing is written upstream):

```bash
docker compose run --rm -e GH_TOKEN -v "$PWD/scripts:/srv/scripts" -v "$PWD/scans:/srv/scans" api \
  python -m scripts.backfill dask/distributed --workflow tests.yaml --since 2026-09-05 --repeated-only \
  --artifact-pattern '^((ubuntu-latest|ubuntu-24\.04-arm|windows-latest)-py313|macos-latest-py315)-test-ci-(not)?ci1$' \
  --out scans/dask-distributed.json
docker compose run --rm -e GH_TOKEN -v "$PWD/scripts:/srv/scripts" -v "$PWD/scans:/srv/scans" api \
  python -m scripts.upstream_evidence scans/dask-distributed.json --out scans/dask-distributed-evidence.json
```

Artifacts expire after about 90 days, so a later run covers a later window.

## What it does

| Feature | Where |
|---|---|
| Verified webhooks (HMAC SHA-256, constant-time compare) | `app/security.py`, `app/main.py` |
| Idempotent processing: delivery dedupe in Redis, `ON CONFLICT DO NOTHING` inserts | `app/main.py`, `app/db.py` |
| Redis/RQ worker with 3 retries (10 s, 60 s, 5 min); a delivery whose job fails permanently is released so a GitHub redelivery is processed | `app/worker.py` |
| JUnit ingestion from the run's `junit-<run_attempt>` artifact | `app/github.py`, `app/junit.py` |
| One PR comment per PR, updated on each run, listing which failures are known flakes | `app/worker.py` |
| Quarantine PR that adds `@pytest.mark.skip(reason=...)` to the exact test (AST based, handles classes, parametrized ids, existing decorators, missing `import pytest`, CRLF) | `app/quarantine.py` |
| Outage-burst filter: groups of tests that fail together and all recover on re-run are not counted as flaky | `app/db.py` |
| Dashboard: flake rate, CI time wasted, ranked flaky tests, quarantine status | `/dashboard`, `/api/summary?repo=owner/name` |
| Seeded benchmark measuring precision and recall | `benchmark/` |
| Backfill any public repo's CI history, and check findings against upstream issues/commits | `scripts/` |

**Metric definitions.** A failed run attempt is *flaky-only* when every test that failed in
it is a known flake. *Flake rate* is flaky-only attempts divided by all attempts. *CI time
wasted* is the summed wall-clock duration of flaky-only attempts: time that only a re-run fixed.

## The repository being monitored

Its workflow only has to upload its JUnit XML report(s) as an artifact. Any JUnit producer
works for detection: pytest, Maven Surefire, jest-junit, Go's gotestsum and others.

```yaml
- run: pytest --junitxml=report.xml
- if: always()
  uses: actions/upload-artifact@v4
  with:
    name: junit-${{ matrix.os }}-${{ github.run_attempt }}   # any name matching ARTIFACT_NAME_PATTERN
    path: report.xml
```

- **Artifact discovery.** Every artifact whose name matches `ARTIFACT_NAME_PATTERN` (default:
  contains junit, xunit, test, report, result or surefire) is searched. Only XML files whose root
  is `<testsuite>` or `<testsuites>` count; coverage reports and other XML are ignored. Reports
  are parsed with `defusedxml`, because they are untrusted input. Size caps:
  `MAX_ARTIFACT_MB` (default 100) and `MAX_REPORT_MB` (default 50).
- **Re-runs.** An artifact is attributed to the run attempt during which it was created, so
  "Re-run failed jobs" works whatever the artifact is called. A trailing `-<run_attempt>` is
  stripped from the name, so a leg keeps the same identity across attempts.
- **Matrix builds.** Each artifact (each XML file, if one artifact holds several) is a separate
  *variant*. A test counts as flaky only if it passes and fails on the same commit **within one
  variant**, and its failure rate is computed only over the variants where it flipped. A test
  that always fails on Windows and always passes on Linux is a platform bug, not a flake, and is
  not flagged.
- **Quarantine** supports pytest. The test file is located by searching the repository tree,
  so a pytest rootdir in a subfolder (`backend/tests/test_x.py`) or a monorepo layout works.
  When the source cannot be found, the test is recorded as "source not found" and left alone.

## GitHub App setup

1. Create a GitHub App (Settings → Developer settings → GitHub Apps).
   - Webhook URL: `https://<your-host>/webhook`; set a webhook secret.
   - Repository permissions: **Actions: read**, **Contents: read & write**,
     **Pull requests: read & write**, Metadata: read.
   - Subscribe to the **Workflow run** event.
2. Generate a private key and save it as `private-key.pem` next to `docker-compose.yml`
   **before** the first `docker compose up`. If the file is missing, Docker creates a
   directory in its place and authentication fails with
   `401 JSON web token could not be decoded`. If that happens, delete the directory, put the
   file in place, and run `docker compose up -d --force-recreate`.
3. Copy `.env.example` to `.env` and fill in `GITHUB_APP_ID` (the numeric **App ID**, not
   the Client ID), `GITHUB_WEBHOOK_SECRET`, `POSTGRES_PASSWORD` and `DASHBOARD_PASSWORD`.
4. Install the App on the repositories to watch.

## Run locally

```bash
docker compose up -d --build
curl localhost:8000/healthz                  # {"ok": true} once Postgres and Redis are reachable
ngrok http 8000 --url=<your-static-domain>   # point the App's webhook URL at it
```

Dashboard: `http://localhost:8000/dashboard` (HTTP Basic, `DASHBOARD_USER` / `DASHBOARD_PASSWORD`).
The schema is applied automatically and idempotently whenever the api or worker starts.

Note: `POSTGRES_PASSWORD` only takes effect when the database volume is first created.

## Deploy to production

Any host with Docker and a public DNS name (a small VM is enough):

```bash
# on the server, with .env and private-key.pem in place
DOMAIN=fth.example.com docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

Caddy terminates HTTPS with an automatic Let's Encrypt certificate and proxies to the api,
which is then no longer published directly. Postgres and Redis are never exposed. Set the App's
webhook URL to `https://fth.example.com/webhook`.

On platforms without file mounts, put the PEM in `GITHUB_PRIVATE_KEY` (newlines as `\n`)
instead of using `GITHUB_PRIVATE_KEY_PATH`, run `uvicorn app.main:app` and
`python -m app.worker_main` as two processes, and point `DATABASE_URL` / `REDIS_URL` at
managed services.

Back up the `pgdata` volume. That is the only state worth keeping.

## Tests and benchmark

```bash
docker compose exec api python -m pytest -q          # unit + Postgres integration tests
docker compose run --rm -v "$PWD/benchmark:/srv/benchmark" api python -m benchmark.run_benchmark
```

The benchmark generates a pytest suite with known ground truth: stable tests, flaky tests at
several rates, real regressions, and tests hit by a simulated CI outage. It runs the suite with
real pytest over a simulated commit history, re-running failed commits as a developer would,
and ingests and detects with the production code. Latest measured results:
[`benchmark/results.md`](benchmark/results.md).

### Outage filter and its limitations

An infrastructure outage (network, runner, a service being down) that fails several tests at once,
followed by a green re-run, looks exactly like flakiness to same-commit flip detection. So the
detector treats a run attempt as an **outage burst** when at least `OUTAGE_MIN_FAILURES` tests
(default 3) failed in it **and every one of them passed on another run of the same commit**.
Burst attempts are left out of the flaky-test statistics, and the dashboard shows how many were
excluded. A real flaky test is still found through its other, independent failures: recall did not
drop in the benchmark. Tests that keep failing on re-run are a real bug, never a burst.

What it does not catch, measured by the benchmark:

- **A burst where something else also keeps failing.** In seed 2, an outage commit also had a
  50%-flaky test that failed on all three attempts. Because not every failure recovered, the
  attempt was not recognised as an outage, and the four outage tests were flagged. These are the
  4 remaining false positives.
- **Outages that break fewer tests than the threshold.** With 2-test outages, 6 of 10 outage-hit
  tests were flagged. The other 4 were caught only because flaky tests happened to fail in the
  same attempt and pushed it over the threshold.
- **The benchmark's outage model is the one the filter was designed for**, so the improvement is an
  upper bound. Real outages look messier.

None of the outage false positives were quarantined: their Wilson lower bound stays below the
quarantine threshold, so they are reported but never skipped.

## Operations

- A quarantine PR that was closed without merging keeps its tests recorded as quarantined.
  Delete their rows from the `quarantine` table to let the bot propose them again.
- Turn features off with `ENABLE_PR_COMMENTS=false` or `ENABLE_QUARANTINE=false`.
- Jobs that failed permanently are in RQ's failed-job registry
  (`rq info --url redis://redis:6379/0` inside a container).
