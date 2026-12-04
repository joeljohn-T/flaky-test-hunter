"""Flake statistics.

A test is a flake *candidate* when it both passed and failed on the SAME commit
(different run_attempt or a different run of that SHA). Severity is the lower
bound of the Wilson score interval on its failure rate, so 1/2 failures does
not outrank 20/100.
"""
from math import sqrt

Z_95 = 1.96


def wilson_interval(failures: int, runs: int, z: float = Z_95) -> tuple[float, float]:
    if runs <= 0:
        return (0.0, 1.0)
    p = failures / runs
    denom = 1 + z * z / runs
    centre = p + z * z / (2 * runs)
    margin = z * sqrt((p * (1 - p) + z * z / (4 * runs)) / runs)
    return (max(0.0, (centre - margin) / denom), min(1.0, (centre + margin) / denom))


def wilson_lower(failures: int, runs: int) -> float:
    return wilson_interval(failures, runs)[0]
