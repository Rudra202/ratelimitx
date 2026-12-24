"""Code written against RateLimitX 0.1.0 must keep working.

These pin the public surface of the 0.1.0 release. They are deliberately
independent of the older tests, so that editing those cannot hide a break.
"""

import dataclasses
import inspect

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ratelimitx
from ratelimitx import (
    ConfigurationError,
    RateLimiter,
    RateLimitError,
    RateLimitExceeded,
    RateLimitResult,
)
from ratelimitx.algorithms.sliding_window import SlidingWindowLog
from ratelimitx.integrations.fastapi import RateLimitMiddleware


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_exports_are_still_present():
    for name in (
        "Clock",
        "ConfigurationError",
        "RateLimitError",
        "RateLimitExceeded",
        "RateLimitResult",
        "RateLimiter",
        "__version__",
    ):
        assert name in ratelimitx.__all__
        assert hasattr(ratelimitx, name)


def test_constructor_accepts_the_old_call_forms():
    clock = FakeClock()
    RateLimiter(5, 60)
    RateLimiter(requests=5, window=60)
    RateLimiter(5, 60, clock=clock)
    with pytest.raises(TypeError):
        RateLimiter(5, 60, clock)  # clock was, and stays, keyword-only


def test_signature_stays_explicit():
    parameters = inspect.signature(RateLimiter).parameters
    assert {"requests", "window", "clock"} <= set(parameters)
    assert not any(p.kind is p.VAR_KEYWORD for p in parameters.values())


def test_default_is_a_sliding_window():
    clock = FakeClock()
    limiter = RateLimiter(2, 10, clock=clock)
    limiter.hit("a")  # t=0
    clock.now += 6
    limiter.hit("a")  # t=6
    clock.now += 4
    assert limiter.hit("a").allowed  # t=10: only the first hit has expired
    assert limiter.hit("a").retry_after == 6


def test_result_keeps_field_order_and_positional_construction():
    names = [field.name for field in dataclasses.fields(RateLimitResult)]
    assert names[:5] == [
        "allowed",
        "limit",
        "remaining",
        "reset_after",
        "retry_after",
    ]
    result = RateLimitResult(True, 1, 0, 2.0, 0.0)
    assert result == RateLimiter(1, 2.0, clock=FakeClock()).hit("a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.allowed = False


def test_exception_hierarchy_and_payload():
    limiter = RateLimiter(1, 60, clock=FakeClock())
    limiter.check("a")
    with pytest.raises(RateLimitExceeded) as info:
        limiter.check("a")
    assert str(info.value) == "Rate limit exceeded; retry in 60s"
    assert info.value.result.allowed is False
    assert issubclass(RateLimitExceeded, RateLimitError)
    assert issubclass(ConfigurationError, ValueError)


def test_properties():
    limiter = RateLimiter(5, 1.5)
    limiter.hit("a")
    limiter.hit("b")
    assert (limiter.requests, limiter.window, limiter.tracked_clients) == (5, 1.5, 2)


def test_sliding_window_log_class_still_works():
    clock = FakeClock()
    log = SlidingWindowLog(1, 10.0, clock)
    assert log.hit("a").allowed
    assert not log.hit("a").allowed
    assert len(log) == 1
    clock.now += 10
    assert log.hit("a").allowed


def test_middleware_old_keywords_and_429_shape():
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        limiter=RateLimiter(1, 60, clock=FakeClock()),
        exclude_paths=["/health"],
        trusted_proxies=["10.0.0.0/8"],
    )

    @app.get("/")
    def root():
        return {"ok": True}

    client = TestClient(app)
    ok = client.get("/")
    rejected = client.get("/")

    assert ok.status_code == 200
    assert ok.headers["x-ratelimit-remaining"] == "0"
    assert rejected.status_code == 429
    assert rejected.json() == {
        "detail": "Rate limit exceeded. Try again in 60 seconds."
    }
    assert {
        name: rejected.headers[name]
        for name in (
            "retry-after",
            "x-ratelimit-limit",
            "x-ratelimit-remaining",
            "x-ratelimit-reset",
        )
    } == {
        "retry-after": "60",
        "x-ratelimit-limit": "1",
        "x-ratelimit-remaining": "0",
        "x-ratelimit-reset": "60",
    }
