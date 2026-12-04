from app.stats import wilson_lower


def test_small_samples_dont_outrank_large():
    assert wilson_lower(1, 2) < wilson_lower(20, 100)


def test_zero_failures_is_zero():
    assert wilson_lower(0, 50) == 0.0


def test_bounds():
    assert 0.0 <= wilson_lower(5, 10) <= 0.5
