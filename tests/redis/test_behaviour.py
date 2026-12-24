"""Limits, expiry, sharing and concurrency."""

import asyncio
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from ratelimitx import AsyncRateLimiter, ConfigurationError, RateLimitExceeded
from ratelimitx.algorithms import SlidingWindow, create_algorithm
from ratelimitx.backends.redis import AsyncRedisBackend, RedisBackend

NAMES = ["sliding_window", "fixed_window", "token_bucket", "leaky_bucket"]


def make(name: str, requests: int, window: float, burst: int | None = None):
    # A leaky bucket holds 1 by default; give it the same room as the others.
    if name == "leaky_bucket" and burst is None:
        burst = requests
    return create_algorithm(name, requests, window, burst)


def backend_for(server) -> RedisBackend:
    return RedisBackend(server.client, prefix=server.prefix)


@pytest.mark.parametrize("name", NAMES)
def test_limit_is_enforced_and_reported(server, name):
    backend, algorithm = backend_for(server), make(name, 3, 60)
    results = [backend.hit("a", algorithm) for _ in range(5)]
    assert [r.allowed for r in results] == [True, True, True, False, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0, 0]
    assert {r.limit for r in results} == {3}
    assert all(r.retry_after == 0 for r in results[:3])
    # Window algorithms free a slot after the window, buckets after one refill.
    wait = 20 if name.endswith("bucket") else 60
    for rejected in results[3:]:
        assert rejected.retry_after == rejected.reset_after
        assert wait - 2 < rejected.retry_after <= wait
    assert not any(r.degraded for r in results)


@pytest.mark.parametrize("name", ["token_bucket", "leaky_bucket"])
def test_bucket_capacity_is_the_burst(server, name):
    backend, algorithm = backend_for(server), make(name, 1, 60, burst=4)
    results = [backend.hit("a", algorithm) for _ in range(5)]
    assert [r.allowed for r in results] == [True] * 4 + [False]
    assert results[0].limit == 4


@pytest.mark.parametrize("name", NAMES)
def test_keys_and_configurations_are_independent(server, name):
    backend = backend_for(server)
    one, two = make(name, 1, 60), make(name, 2, 60)
    assert backend.hit("a", one).allowed
    assert not backend.hit("a", one).allowed
    assert backend.hit("b", one).allowed
    assert backend.hit("a", two).allowed


@pytest.mark.parametrize(
    "key", ["", "a:b", "sp ace\n", "héllo-✓", "\udcff", "x" * 4096]
)
def test_any_string_is_a_key(server, key):
    backend, algorithm = backend_for(server), make("sliding_window", 1, 60)
    assert backend.hit(key, algorithm).allowed
    assert not backend.hit(key, algorithm).allowed


def test_instances_share_one_quota(server):
    algorithm = make("sliding_window", 2, 60)
    first, second = backend_for(server), backend_for(server)
    assert first.hit("a", algorithm).allowed
    assert second.hit("a", algorithm).allowed
    assert not first.hit("a", algorithm).allowed
    assert not second.hit("a", algorithm).allowed


@pytest.mark.parametrize("name", NAMES)
def test_quota_returns_and_keys_expire(server, name):
    backend, algorithm = backend_for(server), make(name, 2, 0.5)
    assert [backend.hit("a", algorithm).allowed for _ in range(3)] == [
        True,
        True,
        False,
    ]
    (key,) = server.keys()
    assert 0 < server.client.pttl(key) <= 502
    time.sleep(0.7)
    assert server.keys() == []
    assert backend.hit("a", algorithm).remaining == 1


@pytest.mark.parametrize("name", NAMES)
def test_waiting_retry_after_is_enough(server, name):
    backend, algorithm = backend_for(server), make(name, 1, 0.3)
    backend.hit("a", algorithm)
    rejected = backend.hit("a", algorithm)
    assert not rejected.allowed
    time.sleep(rejected.retry_after + 0.02)
    assert backend.hit("a", algorithm).allowed


@pytest.mark.parametrize("name", NAMES)
def test_rejections_do_not_extend_the_wait(server, name):
    backend, algorithm = backend_for(server), make(name, 1, 0.5)
    backend.hit("a", algorithm)
    start = time.monotonic()
    while time.monotonic() - start < 0.35:
        assert not backend.hit("a", algorithm).allowed
        time.sleep(0.02)
    time.sleep(0.25)
    assert backend.hit("a", algorithm).allowed


def test_sliding_window_frees_one_slot_at_a_time(server):
    backend, algorithm = backend_for(server), make("sliding_window", 2, 1.0)
    backend.hit("a", algorithm)
    time.sleep(0.5)
    backend.hit("a", algorithm)
    time.sleep(0.6)
    result = backend.hit("a", algorithm)  # only the first hit has expired
    assert result.allowed and result.remaining == 0
    assert not backend.hit("a", algorithm).allowed


def test_hits_in_the_same_instant_are_all_counted(server):
    backend, algorithm = backend_for(server), make("sliding_window", 500, 60)
    for _ in range(500):
        backend.hit("a", algorithm)
    (key,) = server.keys()
    assert server.client.zcard(key) == 500
    assert not backend.hit("a", algorithm).allowed


@pytest.mark.parametrize("name", NAMES)
def test_concurrent_threads_never_exceed_the_limit(server, name):
    backend, algorithm = backend_for(server), make(name, 50, 3600)
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(lambda _: backend.hit("a", algorithm), range(400)))
    assert sum(r.allowed for r in results) == 50


@pytest.mark.parametrize("name", NAMES)
def test_async_concurrency_and_sync_share_a_quota(server, name):
    algorithm = make(name, 20, 3600)

    async def run():
        client = server.async_client()
        backend = AsyncRedisBackend(client, prefix=server.prefix)
        try:
            return await asyncio.gather(
                *(backend.hit("a", algorithm) for _ in range(100))
            )
        finally:
            await client.connection_pool.disconnect()

    assert sum(r.allowed for r in asyncio.run(run())) == 20
    assert not backend_for(server).hit("a", algorithm).allowed


def test_async_limiter_uses_the_backend(server):
    async def run():
        client = server.async_client()
        limiter = AsyncRateLimiter(
            1, 60, backend=AsyncRedisBackend(client, prefix=server.prefix)
        )
        try:
            await limiter.check("a")
            with pytest.raises(RateLimitExceeded):
                await limiter.check("a")
        finally:
            await client.connection_pool.disconnect()

    asyncio.run(run())


def test_lost_script_cache_is_reloaded():
    fakeredis = pytest.importorskip("fakeredis")
    client = fakeredis.FakeRedis()
    backend, algorithm = RedisBackend(client), make("sliding_window", 2, 60)
    backend.hit("a", algorithm)
    client.script_flush()
    assert backend.hit("a", algorithm).remaining == 0


def test_unsupported_algorithm_and_span(server):
    backend = backend_for(server)

    class Custom(SlidingWindow):
        name = "custom"

    with pytest.raises(ConfigurationError, match="does not support"):
        backend.hit("a", Custom(1, 1))
    with pytest.raises(ConfigurationError, match="spans up to"):
        backend.hit("a", make("sliding_window", 1, 1e12))
    with pytest.raises(ConfigurationError, match="spans up to"):
        backend.hit("a", make("token_bucket", 1, 1e8, burst=100))
    assert server.keys() == []


WORKER = """
import sys
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

url, prefix = sys.argv[1:]
# A generous timeout: this test is about counting, not latency.
backend = RedisBackend.from_url(url, prefix=prefix, timeout=10)
limiter = RateLimiter(100, 3600, backend=backend)
print("ready", flush=True)
sys.stdin.readline()
print(sum(limiter.hit("shared").allowed for _ in range(100)))
"""


@pytest.mark.redis
def test_processes_never_exceed_the_limit(real_server):
    """Six interpreters send 600 requests at one quota of 100."""
    command = [sys.executable, "-c", WORKER, real_server.url, real_server.prefix]
    workers = [
        subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        for _ in range(6)
    ]
    try:
        for worker in workers:
            assert worker.stdout.readline() == "ready\n"
        for worker in workers:
            worker.stdin.write("go\n")
            worker.stdin.flush()
        counts = [int(w.communicate(timeout=60)[0]) for w in workers]
    finally:
        for worker in workers:
            worker.kill()
    assert sum(counts) == 100, counts
