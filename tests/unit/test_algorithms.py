import random
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ratelimitx import ConfigurationError, RateLimiter
from ratelimitx.algorithms import create_algorithm
from ratelimitx.algorithms.fixed_window import FixedWindow
from ratelimitx.algorithms.leaky_bucket import LeakyBucket
from ratelimitx.algorithms.token_bucket import TokenBucket

ALL = ["sliding_window", "fixed_window", "token_bucket", "leaky_bucket"]
BUCKETS = ["token_bucket", "leaky_bucket"]


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def make(name, requests, window, clock, burst=None):
    """A limiter on the in-memory backend. Buckets get ``requests`` capacity."""
    if burst is None and name in BUCKETS:
        burst = requests
    return RateLimiter(
        requests, window, algorithm=name, burst=burst, clock=clock
    )


def allowed(limiter, count, key="a"):
    return sum(limiter.hit(key).allowed for _ in range(count))


# Behaviour every algorithm shares


@pytest.mark.parametrize("algorithm", ALL)
def test_burst_is_capped_at_the_limit(algorithm, clock):
    limiter = make(algorithm, 5, 10, clock)
    results = [limiter.hit("a") for _ in range(8)]
    assert [r.allowed for r in results] == [True] * 5 + [False] * 3
    assert [r.remaining for r in results] == [4, 3, 2, 1, 0, 0, 0, 0]
    assert all(r.limit == 5 for r in results)
    assert all(r.retry_after == 0 for r in results[:5])
    assert all(r.retry_after == r.reset_after > 0 for r in results[5:])


@pytest.mark.parametrize("algorithm", ALL)
def test_keys_are_independent(algorithm, clock):
    limiter = make(algorithm, 1, 10, clock)
    assert limiter.hit("a").allowed
    assert not limiter.hit("a").allowed
    assert limiter.hit("b").allowed


@pytest.mark.parametrize("algorithm", ALL)
def test_retry_after_is_exactly_sufficient(algorithm, clock):
    limiter = make(algorithm, 3, 10, clock)
    clock.advance(1.2345)
    allowed(limiter, 3)
    wait = limiter.hit("a").retry_after
    start = clock.now
    clock.now = start + wait - 0.001
    assert not limiter.hit("a").allowed
    clock.now = start + wait
    assert limiter.hit("a").allowed


@pytest.mark.parametrize("algorithm", ALL)
def test_full_quota_returns_after_a_window(algorithm, clock):
    limiter = make(algorithm, 3, 10, clock)
    allowed(limiter, 3)
    clock.advance(10)
    assert allowed(limiter, 5) == 3


@pytest.mark.parametrize("algorithm", ALL)
def test_long_idle_does_not_accumulate_extra_quota(algorithm, clock):
    limiter = make(algorithm, 3, 10, clock)
    limiter.hit("a")
    clock.advance(1_000_000)
    assert allowed(limiter, 10) == 3


@pytest.mark.parametrize("algorithm", ALL)
def test_idle_keys_are_evicted(algorithm, clock):
    limiter = make(algorithm, 3, 10, clock)
    for index in range(50):
        limiter.hit(f"client-{index}")
    assert limiter.tracked_clients == 50
    clock.advance(10)
    limiter.hit("new")
    assert limiter.tracked_clients == 1


@pytest.mark.parametrize("algorithm", ALL)
def test_concurrent_hits_never_exceed_the_limit(algorithm, clock):
    limiter = make(algorithm, 100, 60, clock)
    workers = 16
    barrier = threading.Barrier(workers)

    def worker(_):
        barrier.wait()
        return allowed(limiter, 50)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        assert sum(pool.map(worker, range(workers))) == 100


@pytest.mark.parametrize("algorithm", ALL)
def test_hit_is_atomic_when_threads_interleave(algorithm):
    pause = threading.Event()

    def slow_clock():
        pause.wait(0.001)
        return 0.0

    limiter = make(algorithm, 5, 60, slow_clock)
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: limiter.hit("a"), range(40)))
    assert sum(r.allowed for r in results) == 5
    assert sorted(r.remaining for r in results if r.allowed) == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("algorithm", ["fixed_window", *BUCKETS])
def test_clock_going_backwards_grants_nothing(algorithm, clock):
    limiter = make(algorithm, 2, 10, clock)
    allowed(limiter, 2)
    clock.advance(-500)
    assert not limiter.hit("a").allowed
    assert limiter.hit("a").retry_after <= 10
    clock.advance(510)
    assert allowed(limiter, 5) == 2


@pytest.mark.parametrize("algorithm", ALL)
@pytest.mark.parametrize("start", [0.0, -12345.678, 3_000_000.123])
def test_any_clock_origin_works(algorithm, start):
    clock = FakeClock(start)
    limiter = make(algorithm, 2, 10, clock)
    assert allowed(limiter, 3) == 2
    clock.advance(limiter.hit("a").retry_after)
    assert limiter.hit("a").allowed


# Fixed window


def test_fixed_window_opens_at_the_first_request(clock):
    limiter = make("fixed_window", 2, 10, clock)
    clock.advance(4)
    assert limiter.hit("a").reset_after == 10
    clock.advance(3)
    assert limiter.hit("a").reset_after == 7
    clock.advance(6.999)
    blocked = limiter.hit("a")
    assert not blocked.allowed
    assert blocked.retry_after == 0.001
    clock.now = 1014.0
    result = limiter.hit("a")
    assert result.allowed
    assert (result.remaining, result.reset_after) == (1, 10)


def test_fixed_window_keys_have_their_own_windows(clock):
    limiter = make("fixed_window", 1, 10, clock)
    limiter.hit("a")
    clock.advance(6)
    limiter.hit("b")
    clock.advance(4)
    assert limiter.hit("a").allowed
    assert limiter.hit("b").retry_after == 6


def test_fixed_window_permits_a_double_burst_around_its_end(clock):
    limiter = make("fixed_window", 3, 10, clock)
    limiter.hit("a")
    clock.advance(9.9)
    assert allowed(limiter, 2) == 2
    clock.advance(0.1)
    assert allowed(limiter, 4) == 3


def test_fixed_window_fractional_window(clock):
    limiter = make("fixed_window", 1, 0.1, clock)
    for step in range(100):
        clock.now = (10_000 + step) / 10
        assert limiter.hit("a").allowed, step
        assert not limiter.hit("a").allowed, step


# Token and leaky bucket


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_bucket_recovers_one_unit_at_a_time(algorithm, clock):
    limiter = make(algorithm, 5, 10, clock)  # one unit every 2 s
    allowed(limiter, 5)
    clock.advance(1.999)
    blocked = limiter.hit("a")
    assert not blocked.allowed
    assert blocked.retry_after == pytest.approx(0.001)
    clock.advance(0.001)
    result = limiter.hit("a")
    assert result.allowed
    assert (result.remaining, result.reset_after) == (0, 2)


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_bucket_keeps_partial_progress(algorithm, clock):
    limiter = make(algorithm, 5, 10, clock)
    allowed(limiter, 5)
    clock.advance(5)  # 2.5 units recovered
    result = limiter.hit("a")
    assert (result.allowed, result.remaining, result.reset_after) == (True, 1, 1)


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_bucket_rejections_do_not_delay_recovery(algorithm, clock):
    limiter = make(algorithm, 1, 10, clock)
    limiter.hit("a")
    for _ in range(9):
        clock.advance(1)
        assert not limiter.hit("a").allowed
    clock.advance(1)
    assert limiter.hit("a").allowed


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_bucket_does_not_drift_with_an_inexact_rate(algorithm, clock):
    limiter = make(algorithm, 3, 1, clock)  # one unit every 333,333,333.3... ns
    assert allowed(limiter, 3) == 3
    for _ in range(3000):
        clock.advance(limiter.hit("a").retry_after)
        assert limiter.hit("a").allowed
    assert clock.now - 1000 == pytest.approx(1000, abs=1e-5)


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_bucket_rate_bound_under_random_traffic(algorithm, clock):
    limiter = make(algorithm, 4, 10, clock)
    rng = random.Random(1)
    accepted = []
    for _ in range(600):
        clock.advance(rng.choice([0, 0, 0.1, 1, 2.5, 7]))
        if limiter.hit("a").allowed:
            accepted.append(clock.now)
    for i, first in enumerate(accepted):
        for j in range(i, len(accepted)):
            assert j - i + 1 <= 4 + (accepted[j] - first) * 0.4 + 1e-6


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_bucket_eviction_keeps_a_partly_used_bucket(algorithm, clock):
    limiter = make(algorithm, 2, 10, clock)
    clock.advance(5)
    allowed(limiter, 2)
    clock.advance(5)  # a sweep is now due
    limiter.hit("b")
    assert limiter.tracked_clients == 2
    assert allowed(limiter, 3) == 1


def test_default_capacities(clock):
    token = RateLimiter(5, 10, algorithm="token_bucket", clock=clock)
    leaky = RateLimiter(5, 10, algorithm="leaky_bucket", clock=clock)
    assert (token.hit("a").limit, allowed(token, 10)) == (5, 4)
    assert (leaky.hit("a").limit, allowed(leaky, 10)) == (1, 0)


def test_leaky_bucket_paces_requests_by_default(clock):
    limiter = RateLimiter(5, 10, algorithm="leaky_bucket", clock=clock)
    accepted = []
    for step in range(100):
        clock.now = 1000 + step / 10
        if limiter.hit("a").allowed:
            accepted.append(step)
    assert accepted == [0, 20, 40, 60, 80]


@pytest.mark.parametrize("algorithm", BUCKETS)
def test_burst_above_the_rate(algorithm, clock):
    limiter = make(algorithm, 2, 10, clock, burst=6)  # one unit every 5 s
    results = [limiter.hit("a") for _ in range(7)]
    assert [r.allowed for r in results] == [True] * 6 + [False]
    assert results[0].limit == 6
    assert results[-1].retry_after == 5
    # A sweep runs after one window, when this bucket has only partly recovered.
    clock.advance(10)
    assert allowed(limiter, 6) == 2
    clock.advance(30)
    assert allowed(limiter, 9) == 6


@pytest.mark.parametrize("algorithm", [FixedWindow, TokenBucket, LeakyBucket])
def test_states_are_independent_and_start_idle(algorithm):
    instance = algorithm(1, 10)
    first, second = instance.new_state(), instance.new_state()
    assert instance.is_idle(first, 0.0)
    assert instance.hit(first, 0.0).allowed
    assert instance.hit(second, 0.0).allowed
    assert not instance.is_idle(first, 9.999999)
    assert instance.is_idle(first, 10.0)


@pytest.mark.parametrize("algorithm", ALL[1:])
def test_times_are_reported_to_six_places(algorithm, clock):
    limiter = make(algorithm, 3, 1, clock)
    for _ in range(10):
        result = limiter.hit("a")
        assert result.reset_after == round(result.reset_after, 6)
        clock.advance(0.0123456789)


def test_namespaces_separate_configurations():
    names = {
        create_algorithm(name, 5, 10).namespace for name in ALL
    } | {create_algorithm(name, 5, 10, burst=3).namespace for name in BUCKETS}
    assert len(names) == 6


@pytest.mark.parametrize("algorithm", ALL)
@pytest.mark.parametrize("option", [{"requests": 0}, {"window": 0}])
def test_invalid_limits(algorithm, option):
    with pytest.raises(ConfigurationError):
        RateLimiter(**{"requests": 1, "window": 1, **option}, algorithm=algorithm)


@pytest.mark.parametrize("algorithm", BUCKETS)
@pytest.mark.parametrize("burst", [0, -1, 1.5, True, "3"])
def test_invalid_burst(algorithm, burst):
    with pytest.raises(ConfigurationError):
        RateLimiter(1, 1, algorithm=algorithm, burst=burst)


@pytest.mark.parametrize("algorithm", ["sliding_window", "fixed_window"])
def test_window_algorithms_reject_burst(algorithm):
    with pytest.raises(ConfigurationError):
        RateLimiter(1, 1, algorithm=algorithm, burst=2)
