"""Regression tests for the findings in docs/security.md."""

import logging
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ratelimitx import ConfigurationError, RateLimiter
from ratelimitx.backends import MemoryBackend
from ratelimitx.integrations.fastapi import RateLimitMiddleware


class FakeClock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_tracked_keys_are_capped():
    limiter = RateLimiter(1, 3600)
    for index in range(100_000):
        limiter.hit(f"2001:db8::{index:x}")
    assert limiter.tracked_clients < 100_000


def test_oversized_key_is_refused():
    with pytest.raises(ValueError):
        RateLimiter(1, 60).hit("k" * 1_000_000)


@pytest.mark.parametrize("network", ["0.0.0.0/0", "::/0"])
def test_trusting_every_address_is_refused(network):
    with pytest.raises(ConfigurationError):
        RateLimitMiddleware(None, RateLimiter(1, 1), trusted_proxies=[network])


def test_backward_clock_step_does_not_release_quota_early():
    clock = FakeClock()
    limiter = RateLimiter(2, 10, clock=clock)
    limiter.hit("other")  # first sweep due at t=10
    clock.now = 9
    limiter.hit("a")  # counts until t=19
    clock.now = 2
    limiter.hit("a")  # held at t=9, so also counts until t=19
    clock.now = 12
    limiter.hit("other")  # reclaiming must keep "a": t=19 is still live
    assert not limiter.hit("a").allowed


def test_one_bad_clock_reading_does_not_block_a_key_for_ever():
    clock = FakeClock()
    limiter = RateLimiter(1, 10, clock=clock)
    clock.now = math.nan
    limiter.hit("a")
    clock.now = 1e9
    assert limiter.hit("a").allowed


def test_rejection_always_has_a_positive_retry_after():
    clock = FakeClock()
    limiter = RateLimiter(1, 10, clock=clock)
    limiter.hit("a")
    clock.now = 10 - 1e-7
    result = limiter.hit("a")
    assert not result.allowed
    assert result.retry_after > 0


def test_ipv4_mapped_proxy_network_is_not_silently_ignored():
    with pytest.raises(ConfigurationError):
        RateLimitMiddleware(
            None, RateLimiter(1, 1), trusted_proxies=["::ffff:10.0.0.0/104"]
        )


def test_idle_state_of_an_unused_limiter_is_reclaimed():
    clock = FakeClock()
    backend = MemoryBackend(clock)
    RateLimiter(1, 1, backend=backend).hit("a")
    clock.now = 100
    other = RateLimiter(2, 1, backend=backend)
    other.hit("b")
    assert len(backend) == 1


def test_invalid_observer_is_refused():
    with pytest.raises(ConfigurationError):
        RateLimiter(1, 1, observer=object())


def test_memory_backend_rejects_a_non_callable_clock():
    with pytest.raises(ConfigurationError):
        MemoryBackend(clock=123)


def test_fail_open_outage_does_not_log_once_per_request(caplog):
    from ratelimitx import BackendError
    from ratelimitx.backends import Backend

    class Down(Backend):
        def hit(self, key, algorithm):
            raise BackendError("down")

    limiter = RateLimiter(1, 1, backend=Down(), on_backend_error="allow")
    with caplog.at_level(logging.WARNING, logger="ratelimitx"):
        for _ in range(100):
            limiter.hit("a")
    assert len(caplog.records) < 100


def test_eviction_drops_the_least_recently_used_key():
    limiter = RateLimiter(1, 60, backend=MemoryBackend(max_keys=2))
    limiter.hit("a")
    limiter.hit("b")
    limiter.hit("a")  # "b" is now the oldest
    limiter.hit("c")
    assert not limiter.hit("a").allowed
    assert limiter.hit("b").allowed


def test_long_header_key_is_hashed_by_the_middleware():
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        limiter=RateLimiter(1, 60),
        key_func=lambda request: request.headers["x-key"],
    )
    client = TestClient(app)
    codes = [client.get("/", headers={"x-key": "k" * 5000}).status_code for _ in "ab"]
    assert codes == [404, 429]
