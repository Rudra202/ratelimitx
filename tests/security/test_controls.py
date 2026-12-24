"""Protections that hold today; see "No finding" in docs/security.md."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ratelimitx import BackendError, RateLimiter, RateLimitExceeded
from ratelimitx.algorithms import ALGORITHMS
from ratelimitx.backends import Backend
from ratelimitx.integrations.fastapi import RateLimitMiddleware

SECRET = "secret-client-key"


class Down(Backend):
    def hit(self, key, algorithm):
        raise BackendError("down")


@pytest.mark.parametrize("policy", ["allow", "deny"])
def test_client_key_stays_out_of_logs_and_exceptions(policy, caplog):
    class BadObserver:
        def on_decision(self, result, duration):
            raise RuntimeError("observer broke")

        def on_backend_error(self, error):
            raise RuntimeError("observer broke")

    caplog.set_level(logging.DEBUG)
    RateLimiter(
        1, 1, backend=Down(), on_backend_error=policy, observer=BadObserver()
    ).hit(SECRET)
    limiter = RateLimiter(1, 60)
    limiter.hit(SECRET)
    with pytest.raises(RateLimitExceeded) as info:
        limiter.check(SECRET)
    assert SECRET not in caplog.text + str(info.value) + repr(info.value.result)


def test_default_failure_policy_is_closed():
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware, limiter=RateLimiter(1, 1, backend=Down())
    )
    calls = []

    @app.get("/")
    def root():
        calls.append(1)

    assert TestClient(app).get("/").status_code == 503
    assert not calls


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_limit_holds_across_threads_keys_and_sweeps(algorithm):
    # The clock moves a whole window every 500 readings, forcing sweeps while
    # other threads are deciding. Each window admits at most one hit per key.
    reads = 0

    def clock():
        nonlocal reads
        reads += 1
        return float(reads // 500)

    limiter = RateLimiter(1, 1, algorithm=algorithm, clock=clock)
    barrier = threading.Barrier(8)

    def worker(_):
        barrier.wait()
        return sum(limiter.hit(f"k{i % 10}").allowed for i in range(500))

    with ThreadPoolExecutor(8) as pool:
        total = sum(pool.map(worker, range(8)))
    windows = 8 * 500 // 500 + 1
    assert 10 <= total <= 10 * windows
