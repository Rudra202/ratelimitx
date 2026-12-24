"""Limits shared through a real Redis server.

Set ``RATELIMITX_REDIS_URL`` to run these. Each test writes under its own
random prefix, so it can share a database; nothing is flushed, and keys expire
on their own.
"""

import asyncio
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ratelimitx import AsyncRateLimiter, BackendError, RateLimiter
from ratelimitx.algorithms import ALGORITHMS
from ratelimitx.integrations.fastapi import RateLimitMiddleware

URL = os.environ.get("RATELIMITX_REDIS_URL")

pytestmark = [
    pytest.mark.redis,
    pytest.mark.skipif(not URL, reason="RATELIMITX_REDIS_URL is not set"),
]

LIMIT = 40
# A window this long means nothing is refilled or expires during a test.
WINDOW = 3600


@pytest.fixture
def prefix() -> str:
    return f"rlx-qa:{uuid.uuid4().hex}"


@pytest.fixture
def redis_backends():
    # Imported here so that, with a URL set, a missing backend fails loudly.
    from ratelimitx.backends import redis

    return redis


def bucket_burst(algorithm, size):
    return {"burst": size} if algorithm.endswith("bucket") else {}


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_threads_and_separate_connections_share_one_quota(
    redis_backends, prefix, algorithm
):
    backends = [
        redis_backends.RedisBackend.from_url(URL, prefix=prefix, timeout=5)
        for _ in range(4)
    ]
    limiters = [
        RateLimiter(
            LIMIT, WINDOW, backend=backend, algorithm=algorithm,
            **bucket_burst(algorithm, LIMIT),
        )
        for backend in backends
    ]
    try:
        with ThreadPoolExecutor(max_workers=24) as pool:
            results = list(
                pool.map(lambda i: limiters[i % 4].hit("a"), range(LIMIT * 4))
            )
    finally:
        for backend in backends:
            backend.close()

    assert sum(r.allowed for r in results) == LIMIT
    assert sorted(r.remaining for r in results if r.allowed) == list(range(LIMIT))


WORKER = """
import sys, time
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

url, prefix, algorithm, start_at, limit, window = sys.argv[1:]
burst = {"burst": int(limit)} if algorithm.endswith("bucket") else {}
limiter = RateLimiter(
    int(limit), int(window), algorithm=algorithm,
    backend=RedisBackend.from_url(url, prefix=prefix, timeout=5), **burst,
)
time.sleep(max(0, float(start_at) - time.time()))
print(sum(limiter.hit("a").allowed for _ in range(int(limit))))
"""


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_separate_processes_share_one_quota(prefix, algorithm):
    start_at = str(time.time() + 2.0)  # so the processes overlap
    command = [sys.executable, "-c", WORKER, URL, prefix, algorithm, start_at,
               str(LIMIT), str(WINDOW)]
    processes = [
        subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        for _ in range(4)
    ]
    counts = []
    for process in processes:
        output, _ = process.communicate(timeout=60)
        assert process.returncode == 0
        counts.append(int(output))
    assert sum(counts) == LIMIT, counts


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_async_tasks_share_one_quota(redis_backends, prefix, algorithm):
    async def run():
        async with redis_backends.AsyncRedisBackend.from_url(
            URL, prefix=prefix, timeout=5
        ) as backend:
            limiter = AsyncRateLimiter(
                LIMIT, WINDOW, backend=backend, algorithm=algorithm,
                **bucket_burst(algorithm, LIMIT),
            )
            return await asyncio.gather(
                *(limiter.hit("a") for _ in range(LIMIT * 4))
            )

    assert sum(r.allowed for r in asyncio.run(run())) == LIMIT


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_redis_decides_like_memory(redis_backends, prefix, algorithm):
    """A burst, well inside the window, must look the same on both backends."""
    with redis_backends.RedisBackend.from_url(URL, prefix=prefix) as backend:
        remote = RateLimiter(5, WINDOW, backend=backend, algorithm=algorithm)
        local = RateLimiter(5, WINDOW, algorithm=algorithm)
        for _ in range(8):
            r, m = remote.hit("a"), local.hit("a")
            assert (r.allowed, r.limit, r.remaining, r.degraded) == (
                m.allowed, m.limit, m.remaining, m.degraded,
            )
            assert r.reset_after == pytest.approx(m.reset_after, abs=1.0)
            assert r.retry_after == pytest.approx(m.retry_after, abs=1.0)


@pytest.mark.parametrize("algorithm", sorted(ALGORITHMS))
def test_quota_returns_after_retry_after(redis_backends, prefix, algorithm):
    with redis_backends.RedisBackend.from_url(URL, prefix=prefix) as backend:
        limiter = RateLimiter(2, 0.6, backend=backend, algorithm=algorithm)
        while (result := limiter.hit("a")).allowed:
            pass
        assert 0 < result.retry_after <= 0.7
        time.sleep(result.retry_after + 0.05)
        assert limiter.hit("a").allowed


@pytest.mark.parametrize(
    ("policy", "status"), [("raise", 503), ("deny", 503), ("allow", 200)]
)
def test_unreachable_server_through_the_middleware(redis_backends, policy, status):
    # Port 1 has no listener, so connecting fails.
    backend = redis_backends.RedisBackend.from_url(
        "redis://127.0.0.1:1/0", timeout=0.2
    )
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        limiter=RateLimiter(1, 60, backend=backend, on_backend_error=policy),
    )

    @app.get("/")
    def root():
        return {}

    started = time.monotonic()
    response = TestClient(app).get("/")
    assert response.status_code == status
    assert "x-ratelimit-limit" not in response.headers
    assert time.monotonic() - started < 5


def test_unreachable_server_raises_backend_error(redis_backends):
    backend = redis_backends.RedisBackend.from_url(
        "redis://127.0.0.1:1/0", timeout=0.2
    )
    with pytest.raises(BackendError):
        RateLimiter(1, 60, backend=backend).hit("a")
