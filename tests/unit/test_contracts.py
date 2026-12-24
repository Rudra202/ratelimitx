"""Backend failure policy, observer and middleware contracts."""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ratelimitx import (
    AsyncRateLimiter,
    BackendError,
    ConfigurationError,
    RateLimiter,
    RateLimitError,
)
from ratelimitx.backends import AsyncBackend, Backend, MemoryBackend
from ratelimitx.integrations.fastapi import RateLimitMiddleware


class BrokenBackend(Backend):
    def hit(self, key, algorithm):
        raise BackendError("down")


class BrokenAsyncBackend(AsyncBackend):
    async def hit(self, key, algorithm):
        raise BackendError("down")


class Recorder:
    def __init__(self):
        self.decisions, self.errors = [], []

    def on_decision(self, result, duration):
        self.decisions.append(result)

    def on_backend_error(self, error):
        self.errors.append(error)


def test_error_propagates_by_default():
    with pytest.raises(BackendError):
        RateLimiter(1, 1, backend=BrokenBackend()).hit("a")


@pytest.mark.parametrize("policy, allowed", [("allow", True), ("deny", False)])
def test_error_policy(policy, allowed):
    seen = Recorder()
    limiter = RateLimiter(
        1, 1, backend=BrokenBackend(), on_backend_error=policy, observer=seen
    )
    result = limiter.hit("a")
    assert (result.allowed, result.degraded) == (allowed, True)
    assert len(seen.errors) == 1 and seen.decisions == [result]


def test_failing_observer_does_not_break_requests():
    class Bad:
        def on_decision(self, result, duration):
            raise RuntimeError

        def on_backend_error(self, error):
            raise RuntimeError

    assert RateLimiter(1, 1, observer=Bad()).hit("a").allowed


def test_async_limiter():
    async def run():
        memory = AsyncRateLimiter(1, 60)
        first, second = await memory.hit("a"), await memory.hit("a")
        broken = AsyncRateLimiter(
            1, 60, backend=BrokenAsyncBackend(), on_backend_error="allow"
        )
        return first.allowed, second.allowed, (await broken.hit("a")).degraded

    assert asyncio.run(run()) == (True, False, True)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: RateLimiter(1, 1, backend=BrokenAsyncBackend()),
        lambda: AsyncRateLimiter(1, 1, backend=BrokenBackend()),
        lambda: RateLimiter(1, 1, backend=MemoryBackend(), clock=lambda: 0.0),
        lambda: RateLimiter(1, 1, on_backend_error="ignore"),
        lambda: RateLimiter(1, 1e300),
        lambda: RateLimiter(1, 1, algorithm="nope"),
        lambda: RateLimiter(1, 1, burst=2),
        lambda: RateLimiter(1, 1, algorithm="token_bucket", burst=0),
    ],
)
def test_invalid_options(factory):
    with pytest.raises(ConfigurationError):
        factory()


def test_tracked_clients_needs_memory():
    with pytest.raises(RateLimitError):
        RateLimiter(1, 1, backend=BrokenBackend()).tracked_clients


def test_different_limits_on_a_shared_backend_do_not_collide():
    backend = MemoryBackend()
    one = RateLimiter(1, 60, backend=backend)
    two = RateLimiter(2, 60, backend=backend)
    assert one.hit("a").allowed and two.hit("a").allowed
    assert not one.hit("a").allowed and two.hit("a").allowed


@pytest.mark.parametrize(
    "limiter_class, backend, policy, status",
    [
        (RateLimiter, BrokenBackend, "raise", 503),
        (RateLimiter, BrokenBackend, "deny", 503),
        (RateLimiter, BrokenBackend, "allow", 200),
        (AsyncRateLimiter, BrokenAsyncBackend, "raise", 503),
        (AsyncRateLimiter, BrokenAsyncBackend, "allow", 200),
    ],
)
def test_middleware_on_backend_failure(limiter_class, backend, policy, status):
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        limiter=limiter_class(1, 1, backend=backend(), on_backend_error=policy),
    )

    @app.get("/")
    def root():
        return {}

    response = TestClient(app).get("/")
    assert response.status_code == status
    assert "x-ratelimit-limit" not in response.headers
