import math
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ratelimitx import (
    ConfigurationError,
    RateLimiter,
    RateLimitError,
    RateLimitExceeded,
)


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


def make(clock: FakeClock, requests: int = 3, window: float = 60) -> RateLimiter:
    return RateLimiter(requests=requests, window=window, clock=clock)


def test_requests_within_limit_are_allowed(clock):
    limiter = make(clock)
    assert all(limiter.hit("a").allowed for _ in range(3))


def test_request_over_limit_is_rejected(clock):
    limiter = make(clock)
    for _ in range(3):
        limiter.hit("a")
    result = limiter.hit("a")
    assert not result.allowed
    assert result.remaining == 0
    assert result.limit == 3
    assert result.retry_after == 60
    assert result.reset_after == 60


def test_remaining_counts_down(clock):
    limiter = make(clock)
    assert [limiter.hit("a").remaining for _ in range(4)] == [2, 1, 0, 0]


def test_allowed_result_has_no_retry_after(clock):
    assert make(clock).hit("a").retry_after == 0


def test_window_expiry_restores_quota(clock):
    limiter = make(clock)
    for _ in range(3):
        limiter.hit("a")
    clock.advance(60)
    result = limiter.hit("a")
    assert result.allowed
    assert result.remaining == 2


def test_request_still_counts_just_before_expiry(clock):
    limiter = make(clock, requests=1)
    limiter.hit("a")
    clock.advance(59.999)
    assert not limiter.hit("a").allowed


def test_window_slides_one_request_at_a_time(clock):
    limiter = make(clock, requests=2, window=10)
    limiter.hit("a")  # t=0
    clock.advance(6)
    limiter.hit("a")  # t=6
    clock.advance(3)
    blocked = limiter.hit("a")  # t=9
    assert not blocked.allowed
    assert blocked.retry_after == pytest.approx(1)
    clock.advance(1)
    assert limiter.hit("a").allowed  # t=10: only the t=0 entry expired
    blocked = limiter.hit("a")
    assert not blocked.allowed
    assert blocked.retry_after == pytest.approx(6)


def test_no_burst_across_fixed_window_boundary(clock):
    limiter = make(clock, requests=2, window=10)
    clock.advance(9)
    limiter.hit("a")
    limiter.hit("a")
    clock.advance(2)
    assert not limiter.hit("a").allowed


def test_rejected_requests_do_not_extend_the_wait(clock):
    limiter = make(clock, requests=1, window=10)
    limiter.hit("a")
    for _ in range(5):
        clock.advance(1)
        limiter.hit("a")
    clock.advance(5)
    assert limiter.hit("a").allowed


def test_clients_are_tracked_independently(clock):
    limiter = make(clock, requests=1)
    assert limiter.hit("a").allowed
    assert not limiter.hit("a").allowed
    assert limiter.hit("b").allowed


def test_limiter_instances_share_no_state(clock):
    first, second = make(clock, requests=1), make(clock, requests=1)
    first.hit("a")
    assert second.hit("a").allowed


def test_idle_clients_are_evicted(clock):
    limiter = make(clock, window=10)
    for index in range(100):
        limiter.hit(f"client-{index}")
    assert limiter.tracked_clients == 100
    clock.advance(10)
    limiter.hit("new")
    assert limiter.tracked_clients == 1


def test_eviction_keeps_clients_with_live_requests(clock):
    limiter = make(clock, requests=1, window=10)
    clock.advance(5)
    limiter.hit("a")
    clock.advance(5)  # a sweep is now due
    limiter.hit("b")
    assert not limiter.hit("a").allowed


def test_check_returns_result_then_raises(clock):
    limiter = make(clock, requests=1)
    assert limiter.check("a").allowed
    with pytest.raises(RateLimitExceeded) as info:
        limiter.check("a")
    assert info.value.result.retry_after == 60
    assert isinstance(info.value, RateLimitError)


def test_configuration_is_exposed():
    limiter = RateLimiter(requests=5, window=1.5)
    assert (limiter.requests, limiter.window) == (5, 1.5)


@pytest.mark.parametrize("requests", [0, -1, 1.5, "5", None, True])
def test_invalid_request_limit(requests):
    with pytest.raises(ConfigurationError):
        RateLimiter(requests=requests, window=60)


@pytest.mark.parametrize("window", [0, -1, math.inf, math.nan, "60", None, True])
def test_invalid_window(window):
    with pytest.raises(ConfigurationError):
        RateLimiter(requests=5, window=window)


def test_invalid_clock():
    with pytest.raises(ConfigurationError):
        RateLimiter(requests=5, window=60, clock=123)


def test_configuration_error_is_a_value_error():
    assert issubclass(ConfigurationError, ValueError)


def test_concurrent_hits_never_exceed_the_limit():
    limiter = RateLimiter(requests=100, window=60)
    workers = 32
    barrier = threading.Barrier(workers)

    def worker(_: int) -> int:
        barrier.wait()
        return sum(limiter.hit("shared").allowed for _ in range(50))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        assert sum(pool.map(worker, range(workers))) == 100


def test_hit_is_atomic_when_threads_interleave():
    """A clock that yields the CPU forces overlap inside the critical section."""
    pause = threading.Event()

    def slow_clock() -> float:
        pause.wait(0.001)
        return 0.0

    limiter = RateLimiter(requests=5, window=60, clock=slow_clock)
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: limiter.hit("a"), range(40)))
    assert sum(r.allowed for r in results) == 5
    assert sorted(r.remaining for r in results if r.allowed) == [0, 1, 2, 3, 4]
