# Benchmark results

Generated 2026-12-04 13:27:00 UTC by `python -m benchmark.run_benchmark --seeds 1 2 3 4 5 --commits 40 --max-attempts 3`.
Every number below was measured by executing real pytest runs and the production detector; see the docstring of `benchmark/run_benchmark.py` for the setup.

Suite per seed: 30 stable, 9 flaky (p = 0.01, 0.02, 0.05, 0.05, 0.1, 0.1, 0.2, 0.3, 0.5), 4 real regressions, 4 tests hit by a CI outage on 2 commits. Thresholds: MIN_RUNS_FOR_FLAKE=5, QUARANTINE_MIN_LOWER_BOUND=0.02.

## Pooled over all seeds

| Stage | TP | FP | FN | Precision | Recall |
|---|---|---|---|---|---|
| Detected (flagged as flaky) | 41 | 20 | 4 | 0.672 | 0.911 |
| Quarantined (severity ≥ threshold) | 30 | 0 | 15 | 1.000 | 0.667 |

## Per seed

| Seed | pytest runs | Detected P / R | Quarantined P / R | False positives | Missed flaky tests |
|---|---|---|---|---|---|
| 1 | 102 | 0.667 / 0.889 | 1.000 / 0.667 | test_outage_0, test_outage_1, test_outage_2, test_outage_3 | test_flaky_0_p01 |
| 2 | 103 | 0.667 / 0.889 | 1.000 / 0.778 | test_outage_0, test_outage_1, test_outage_2, test_outage_3 | test_flaky_0_p01 |
| 3 | 101 | 0.692 / 1.000 | 1.000 / 0.556 | test_outage_0, test_outage_1, test_outage_2, test_outage_3 | - |
| 4 | 99 | 0.692 / 1.000 | 1.000 / 0.778 | test_outage_0, test_outage_1, test_outage_2, test_outage_3 | - |
| 5 | 108 | 0.636 / 0.778 | 1.000 / 0.556 | test_outage_0, test_outage_1, test_outage_2, test_outage_3 | test_flaky_0_p01, test_flaky_1_p02 |

## Recall by true flake rate (detected stage, all seeds)

| Flake rate p | Detected / instances |
|---|---|
| 0.01 | 2 / 5 |
| 0.02 | 4 / 5 |
| 0.05 | 10 / 10 |
| 0.1 | 10 / 10 |
| 0.2 | 5 / 5 |
| 0.3 | 5 / 5 |
| 0.5 | 5 / 5 |

## Non-flaky tests that were flagged, by category

| Category | Flagged / instances |
|---|---|
| stable | 0 / 150 |
| regression | 0 / 20 |
| outage | 20 / 20 |
