"""Atomicity of the in-memory limiters under threads and asyncio.

A frozen or yielding clock is used so that no quota can come back during a
test: the number of accepted requests is then exact.
"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI

from ratelimitx import AsyncRateLimiter, RateLimiter
from ratelimitx.algorithms import ALGORITHMS
from ratelimitx.backends import MemoryBackend
from ratelimitx.integrations.fastapi import RateLimitMiddleware

LIMIT = 25
BUCKETS = {"token_bucket", "leaky_bucket"}


def options(algorithm):
    # Leaky buckets default to capacity 1; give every algorithm the same burst.
    extra = {"burst": LIMIT} if algorithm in BUCKETS else {}
    return {"algorithm": algorithm, **extra}


def yielding_clock():
    """A frozen clock that gives up the CPU, to force threads to interleave."""
    pause = threading.Event()

    def clock() -> float:
        pause.wait(0.0005)
        return 1000.0

    return clock


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_one_key_never_exceeds_the_limit(algorithm):
    limiter = RateLimiter(LIMIT, 60, clock=yielding_clock(), **options(algorithm))
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda _: limiter.hit("a"), range(LIMIT * 5)))

    assert sum(r.allowed for r in results) == LIMIT
    assert sorted(r.remaining for r in results if r.allowed) == list(range(LIMIT))


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_many_keys_are_independent_under_contention(algorithm):
    limiter = RateLimiter(3, 60, clock=lambda: 1000.0, algorithm=algorithm,
                          **({"burst": 3} if algorithm in BUCKETS else {}))
    keys = [f"client-{i}" for i in range(50)] * 10
    with ThreadPoolExecutor(max_workers=32) as pool:
        allowed = list(pool.map(lambda k: (k, limiter.hit(k).allowed), keys))

    for key in set(keys):
        assert sum(ok for k, ok in allowed if k == key) == 3, key
    assert limiter.tracked_clients == 50


def test_limiters_sharing_one_backend_share_one_quota():
    backend = MemoryBackend(lambda: 1000.0)
    limiters = [RateLimiter(LIMIT, 60, backend=backend) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda i: limiters[i % 8].hit("a"), range(200)))
    assert sum(r.allowed for r in results) == LIMIT


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_sweeping_while_hitting_does_not_crash(algorithm):
    """Time jumps a whole window on every call, so most hits also sweep."""
    ticks = iter(range(100_000))
    limiter = RateLimiter(
        5, 1.0, clock=lambda: float(next(ticks)), algorithm=algorithm
    )
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda i: limiter.hit(f"k{i % 40}"), range(4000)))
    assert all(r.allowed for r in results)  # every key is idle again by then
    assert limiter.tracked_clients <= 40


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_async_limiter_tasks_never_exceed_the_limit(algorithm):
    async def run():
        limiter = AsyncRateLimiter(
            LIMIT, 60, clock=lambda: 1000.0, **options(algorithm)
        )
        return await asyncio.gather(*(limiter.hit("a") for _ in range(200)))

    assert sum(r.allowed for r in asyncio.run(run())) == LIMIT


@pytest.mark.parametrize("limiter_class", [RateLimiter, AsyncRateLimiter])
def test_concurrent_requests_through_the_middleware(limiter_class):
    """Drive the ASGI app directly so requests are truly in flight together."""
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        limiter=limiter_class(LIMIT, 60, clock=lambda: 1000.0),
    )
    release = None

    @app.get("/")
    async def root():
        await release.wait()
        return {}

    async def request() -> int:
        status = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "client": ("203.0.113.1", 5000),
            "server": ("testserver", 80),
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                status.append(message["status"])

        await app(scope, receive, send)
        return status[0]

    async def run():
        nonlocal release
        release = asyncio.Event()
        tasks = [asyncio.create_task(request()) for _ in range(100)]
        # Rejections finish at once; accepted requests are parked in the route.
        while sum(t.done() for t in tasks) < 100 - LIMIT:
            await asyncio.sleep(0)
        release.set()
        return await asyncio.gather(*tasks)

    statuses = asyncio.run(asyncio.wait_for(run(), timeout=30))
    assert statuses.count(200) == LIMIT
    assert statuses.count(429) == 100 - LIMIT
