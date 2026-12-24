"""Every algorithm against an independent, exact reference model.

The models use ``Fraction`` arithmetic and no production code. Times and
windows are multiples of 1/8 s, so the floats handed to the limiter are exact
and any disagreement is a real one.
"""

import random
from fractions import Fraction

import pytest

from ratelimitx import ConfigurationError, RateLimiter


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class SlidingModel:
    def __init__(self, requests, window, capacity):
        self.requests, self.window, self.log = requests, window, {}

    def hit(self, key, now):
        log = [t for t in self.log.get(key, []) if t > now - self.window]
        allowed = len(log) < self.requests
        if allowed:
            log.append(now)
        self.log[key] = log
        return allowed, self.requests - len(log), log[0] + self.window - now


class FixedModel:
    """A key's window starts at its first request, not on a shared grid."""

    def __init__(self, requests, window, capacity):
        self.requests, self.window, self.state = requests, window, {}

    def hit(self, key, now):
        start, count = self.state.get(key, (now, 0))
        if now >= start + self.window:
            start, count = now, 0
        allowed = count < self.requests
        count += allowed
        self.state[key] = (start, count)
        return allowed, self.requests - count, start + self.window - now


class BucketModel:
    def __init__(self, requests, window, capacity):
        self.capacity, self.state = Fraction(capacity), {}
        self.rate = Fraction(requests) / window

    def hit(self, key, now):
        tokens, then = self.state.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - then) * self.rate)
        allowed = tokens >= 1
        tokens -= allowed
        self.state[key] = (tokens, now)
        remaining = int(tokens)
        return allowed, remaining, (remaining + 1 - tokens) / self.rate


MODELS = {
    "sliding_window": SlidingModel,
    "fixed_window": FixedModel,
    "token_bucket": BucketModel,
    "leaky_bucket": BucketModel,
}
BUCKETS = ("token_bucket", "leaky_bucket")


def default_capacity(algorithm, requests):
    return 1 if algorithm == "leaky_bucket" else requests


def compare(algorithm, requests, window, burst, seed, steps=300):
    rng = random.Random(seed)
    capacity = burst or default_capacity(algorithm, requests)
    clock = FakeClock(rng.randrange(0, 80_000) / 8)
    limiter = RateLimiter(
        requests, window, clock=clock, algorithm=algorithm, burst=burst
    )
    model = MODELS[algorithm](requests, Fraction(window), capacity)
    span = int(window * 8 * max(1, capacity / requests)) + 1

    for step in range(steps):
        # Mostly bursts and short gaps, sometimes idle long enough to be swept.
        clock.now += rng.randint(0, rng.choice([0, 0, 0, 1, span, span * 3])) / 8
        key = rng.choice("abc")

        got = limiter.hit(key)
        allowed, remaining, reset = model.hit(key, Fraction(clock.now))

        context = (
            f"seed {seed} step {step}: {requests}/{window}s cap {capacity} "
            f"t={clock.now} key={key}"
        )
        assert got.allowed == allowed, context
        assert got.limit == capacity, context
        assert got.remaining == remaining, context
        assert got.reset_after == pytest.approx(float(reset), abs=2e-6), context
        assert got.retry_after == (0 if allowed else got.reset_after), context
        assert not got.degraded


@pytest.mark.parametrize("algorithm", sorted(MODELS))
@pytest.mark.parametrize("seed", range(40))
def test_matches_reference_model(algorithm, seed):
    rng = random.Random(seed * 7919)
    requests = rng.randint(1, 7)
    window = rng.choice([0.125, 0.5, 1.0, 2.5, 7.0, 60.0])
    compare(algorithm, requests, window, None, seed)


@pytest.mark.parametrize("algorithm", BUCKETS)
@pytest.mark.parametrize("seed", range(40))
def test_buckets_with_a_burst_match_the_model(algorithm, seed):
    """Includes bursts far above ``requests``: refilling then takes many windows."""
    rng = random.Random(seed * 104729)
    requests = rng.randint(1, 4)
    window = rng.choice([0.5, 1.0, 2.5])
    compare(algorithm, requests, window, rng.choice([1, 2, 9, 40]), seed)


@pytest.mark.parametrize("algorithm", sorted(MODELS))
@pytest.mark.parametrize(("requests", "window"), [(1, 1.0), (3, 10.0), (7, 0.7)])
def test_retry_after_is_sufficient(algorithm, requests, window):
    clock = FakeClock()
    limiter = RateLimiter(requests, window, clock=clock, algorithm=algorithm)
    while (result := limiter.hit("a")).allowed:
        pass
    assert 0 < result.retry_after <= window + 1e-6

    clock.now += result.retry_after + 1e-6
    assert limiter.hit("a").allowed


@pytest.mark.parametrize("algorithm", sorted(MODELS))
def test_idle_keys_are_evicted(algorithm):
    clock = FakeClock()
    limiter = RateLimiter(3, 10.0, clock=clock, algorithm=algorithm)
    for index in range(500):
        limiter.hit(f"client-{index}")
    assert limiter.tracked_clients == 500
    clock.now += 40
    for _ in range(4):  # each call reclaims a bounded batch of idle keys
        limiter.hit("new")
    assert limiter.tracked_clients == 1


def test_bucket_capacities_differ_by_default():
    def burst_size(algorithm):
        limiter = RateLimiter(5, 60, clock=FakeClock(), algorithm=algorithm)
        return sum(limiter.hit("a").allowed for _ in range(10))

    assert (burst_size("token_bucket"), burst_size("leaky_bucket")) == (5, 1)


@pytest.mark.parametrize("algorithm", sorted(MODELS))
@pytest.mark.parametrize("window", [1e-12, 1e-6, 1e9])
def test_extreme_but_accepted_windows_do_not_crash(algorithm, window):
    limiter = RateLimiter(2, window, algorithm=algorithm)
    for _ in range(3):
        result = limiter.hit("a")
        assert result.retry_after >= 0


@pytest.mark.parametrize("algorithm", sorted(MODELS))
def test_windows_too_large_are_a_configuration_error(algorithm):
    with pytest.raises(ConfigurationError):
        RateLimiter(2, 1e300, algorithm=algorithm)
