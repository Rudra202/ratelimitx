"""Volume and scale tests. Slow, so opt in:

    RATELIMITX_LOAD_TESTS=1 python -m pytest tests/load

They assert behaviour (exact counts, cleanup, bounded memory), not speed;
``benchmarks/bench.py`` measures speed.
"""

import asyncio
import gc
import os
import time
import tracemalloc
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from ratelimitx import AsyncRateLimiter, RateLimiter
from ratelimitx.algorithms import ALGORITHMS
from ratelimitx.backends import MemoryBackend

pytestmark = pytest.mark.skipif(
    not os.environ.get("RATELIMITX_LOAD_TESTS"),
    reason="set RATELIMITX_LOAD_TESTS=1 to run load tests",
)

URL = os.environ.get("RATELIMITX_REDIS_URL")
NAMES = sorted(ALGORITHMS)
MANY = 200_000


class FakeClock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def same_burst(algorithm, size):
    return {"burst": size} if algorithm.endswith("bucket") else {}


@pytest.mark.parametrize("algorithm", NAMES)
def test_high_volume_on_one_key(algorithm):
    limiter = RateLimiter(
        50_000, 60, clock=FakeClock(), algorithm=algorithm,
        **same_burst(algorithm, 50_000),
    )
    assert sum(limiter.hit("a").allowed for _ in range(MANY)) == 50_000


@pytest.mark.parametrize("algorithm", NAMES)
def test_many_keys_are_bounded_and_cleaned_up(algorithm):
    clock = FakeClock()
    gc.collect()
    tracemalloc.start()
    try:
        backend = MemoryBackend(clock, max_keys=None)
        limiter = RateLimiter(5, 60, backend=backend, algorithm=algorithm)
        for index in range(MANY):
            limiter.hit(f"client-{index}")
        full = tracemalloc.get_traced_memory()[0]
        assert limiter.tracked_clients == MANY
        assert full / MANY < 2_000  # bytes per key, a generous ceiling

        clock.now += 120
        limiter.hit("after-idle")
        # One call reclaims only a batch, so no request pays for all of them.
        assert MANY - 1_000 < limiter.tracked_clients < MANY
        for _ in range(MANY // 100):
            limiter.hit("after-idle")
        assert limiter.tracked_clients == 1
        gc.collect()
        # The dict's own table may remain; per-key state must be gone.
        assert tracemalloc.get_traced_memory()[0] < full * 0.4
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("algorithm", NAMES)
def test_default_cap_bounds_a_flood_of_new_keys(algorithm):
    limiter = RateLimiter(5, 60, clock=FakeClock(), algorithm=algorithm)
    for index in range(MANY):
        limiter.hit(f"client-{index}")
    assert limiter.tracked_clients == 65_536


@pytest.mark.parametrize("algorithm", NAMES)
def test_repeated_churn_does_not_accumulate_keys(algorithm):
    clock = FakeClock()
    limiter = RateLimiter(1, 1.0, clock=clock, algorithm=algorithm)
    for generation in range(50):
        for index in range(2_000):
            limiter.hit(f"{generation}-{index}")
        clock.now += 2
        assert limiter.tracked_clients <= 4_000


@pytest.mark.parametrize("algorithm", NAMES)
def test_thread_contention_over_many_keys(algorithm):
    limiter = RateLimiter(
        3, 60, clock=FakeClock(), algorithm=algorithm, **same_burst(algorithm, 3)
    )
    keys = [f"c{i % 5_000}" for i in range(100_000)]
    with ThreadPoolExecutor(max_workers=64) as pool:
        allowed = sum(
            pool.map(
                lambda chunk: sum(limiter.hit(k).allowed for k in chunk),
                [keys[i::64] for i in range(64)],
            )
        )
    assert allowed == 5_000 * 3


@pytest.mark.parametrize("algorithm", NAMES)
def test_ten_thousand_asyncio_tasks(algorithm):
    async def run():
        limiter = AsyncRateLimiter(
            100, 60, clock=FakeClock(), algorithm=algorithm,
            **same_burst(algorithm, 100),
        )
        return await asyncio.gather(*(limiter.hit("a") for _ in range(10_000)))

    assert sum(r.allowed for r in asyncio.run(run())) == 100


@pytest.mark.redis
@pytest.mark.skipif(not URL, reason="RATELIMITX_REDIS_URL is not set")
@pytest.mark.parametrize("algorithm", NAMES)
def test_redis_keys_expire_after_idle(algorithm):
    import redis

    from ratelimitx.backends.redis import RedisBackend

    prefix = f"rlx-qa-load:{uuid.uuid4().hex}"
    client = redis.Redis.from_url(URL)

    def count():
        return sum(1 for _ in client.scan_iter(f"{prefix}:*", count=1000))

    with RedisBackend.from_url(URL, prefix=prefix, timeout=5) as backend:
        limiter = RateLimiter(5, 3, backend=backend, algorithm=algorithm)
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(limiter.hit, (f"c{i}" for i in range(2_000))))
        # Some keys may already have expired on a slow run, but not all.
        assert count() > 0

    deadline = time.monotonic() + 30
    while count() and time.monotonic() < deadline:
        time.sleep(0.5)
    assert count() == 0
    client.close()
