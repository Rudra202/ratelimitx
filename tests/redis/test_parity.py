"""The Lua scripts must decide exactly as the Python algorithms do.

The scripts run unchanged except that the time comes from the test and keys do
not expire, so hours of traffic and clock steps can be replayed exactly. Expiry
itself is tested with real time in test_behaviour.py.
"""

import random
from importlib import resources

import pytest

from ratelimitx import ConfigurationError
from ratelimitx.algorithms import create_algorithm
from ratelimitx.backends.redis import RedisBackend

# Microseconds since 1970, the size of number the server clock gives.
EPOCH = 1_800_000_000 * 1_000_000


class Replay:
    """A RedisBackend whose scripts read the time from ``at``."""

    def __init__(self, server) -> None:
        self.at = EPOCH
        self.backend = RedisBackend(server.client, prefix=server.prefix)
        folder = resources.files("ratelimitx.backends") / "lua"
        for name in list(self.backend._scripts):
            file = "bucket" if name.endswith("bucket") else name
            source = (folder / f"{file}.lua").read_text("utf-8")
            assert "redis.call('TIME')" in source
            assert "redis.call('PEXPIRE', " in source
            source = source.replace(
                "redis.call('TIME')", "{ARGV[#ARGV - 1], ARGV[#ARGV]}"
            ).replace("redis.call('PEXPIRE', ", "keep(")
            script = server.client.register_script(
                "local function keep() end\n" + source
            )
            self.backend._scripts[name] = self._timed(script)

    def _timed(self, script):
        def run(keys, args):
            return script(keys=keys, args=[*args, *divmod(self.at, 1_000_000)])

        return run


def compare(server, algorithm, steps) -> None:
    """Apply ``steps``, each a time change in microseconds followed by a hit."""
    replay, state = Replay(server), algorithm.new_state()
    for number, step in enumerate(steps):
        replay.at += step
        expected = algorithm.hit(state, replay.at / 1_000_000)
        actual = replay.backend.hit("k", algorithm)
        assert actual == expected, f"step {number}, t={replay.at - EPOCH}us"


def traffic(seed: int, unit: int, window_us: int, *, backwards: bool) -> list[int]:
    """Bursts, short gaps, exact window boundaries and long idle periods."""
    rng = random.Random(seed)
    steps = []
    for _ in range(250):
        kind = rng.random()
        if kind < 0.3:
            step = 0
        elif kind < 0.7:
            step = rng.randrange(0, window_us // 4 + 1, unit)
        elif kind < 0.8:
            step = window_us
        elif kind < 0.9:
            step = max(0, window_us - unit)
        elif kind < 0.95 or not backwards:
            step = window_us * 3
        else:
            step = -rng.randrange(0, window_us + 1, unit)
        steps.append(step)
    return steps


CONFIGS = [
    ("fixed_window", 1, 10.0, None),
    ("fixed_window", 5, 60.0, None),
    ("fixed_window", 3, 0.000_007, None),
    ("token_bucket", 5, 60.0, None),
    ("token_bucket", 3, 10.0, 7),  # refill does not divide the window
    ("token_bucket", 7, 1.0, 2),
    ("token_bucket", 1_000_000, 86_400.0, None),  # large before reduction
    ("token_bucket", 1_000_003, 3600.0, 1_000_000),  # near the 2**53 bound
    ("leaky_bucket", 5, 60.0, None),
    ("leaky_bucket", 3, 10.0, 4),
]


@pytest.mark.parametrize("name, requests, window, burst", CONFIGS)
@pytest.mark.parametrize("seed", [1, 2])
def test_matches_python(server, name, requests, window, burst, seed):
    algorithm = create_algorithm(name, requests, window, burst)
    window_us = round(window * 1_000_000)
    compare(server, algorithm, traffic(seed, 1, window_us, backwards=True))


# The Python sliding window adds floats, and does not handle a clock going
# backwards. Steps of 1/64 s are exact as floats, so boundaries compare exactly.
@pytest.mark.parametrize("requests, window", [(1, 10.0), (4, 60.0), (20, 16.0)])
@pytest.mark.parametrize("seed", [1, 2])
def test_sliding_window_matches_python(server, requests, window, seed):
    algorithm = create_algorithm("sliding_window", requests, window)
    window_us = round(window * 1_000_000)
    compare(server, algorithm, traffic(seed, 15_625, window_us, backwards=False))


@pytest.mark.parametrize(
    "name", ["sliding_window", "fixed_window", "token_bucket", "leaky_bucket"]
)
def test_backwards_clock_frees_no_quota(server, name):
    algorithm = create_algorithm(name, 2, 60.0)
    replay = Replay(server)
    allowed = []
    for step in [0, 0, 0, -3600, -3600]:
        replay.at += step * 1_000_000
        allowed.append(replay.backend.hit("k", algorithm).allowed)
    first = 1 if name == "leaky_bucket" else 2
    assert allowed == [True] * first + [False] * (5 - first)


def test_bucket_at_the_exact_integer_bound(server):
    # 1_000_003 shares no factor with the window, so cost stays 3_600_000_000.
    burst = 2**53 // 3_600_000_000
    largest = create_algorithm("token_bucket", 1_000_003, 3600.0, burst)
    compare(server, largest, [0, 0, 1, 0, 3599, 1, 10**7, -5, 0])

    too_big = create_algorithm("token_bucket", 1_000_003, 3600.0, burst + 1)
    with pytest.raises(ConfigurationError, match="count exactly"):
        Replay(server).backend.hit("k", too_big)


def test_bucket_too_large_to_count_exactly(server):
    backend = RedisBackend(server.client, prefix=server.prefix)
    # 1_000_003 shares no factor with the window, so nothing reduces.
    algorithm = create_algorithm("token_bucket", 1_000_003, 86_400.0, 1_000_000)
    with pytest.raises(ConfigurationError, match="count exactly"):
        backend.hit("k", algorithm)
    assert server.keys() == []
