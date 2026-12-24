"""In-process backend."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from typing import Any

from ratelimitx.algorithms.base import Algorithm
from ratelimitx.backends.base import Backend
from ratelimitx.exceptions import ConfigurationError
from ratelimitx.types import Clock, RateLimitResult

DEFAULT_MAX_KEYS = 65_536

# Most idle keys reclaimed per limit on one call, which bounds the pause.
_SWEEP_BATCH = 128

_Group = tuple[Algorithm, "OrderedDict[str, Any]"]


class MemoryBackend(Backend):
    """Thread-safe state held in this process.

    Keys are kept in least-recently-used order. Each ``hit`` reclaims a bounded
    batch of idle keys from the old end, so no call scans everything.

    Args:
        clock: Monotonic time source in seconds.
        max_keys: Most keys kept per distinct limit; ``None`` for no cap. At
            the cap, the least recently used key is forgotten, which resets
            that client's quota.

    Raises:
        ConfigurationError: If an argument is invalid.
    """

    def __init__(
        self,
        clock: Clock = time.monotonic,
        *,
        max_keys: int | None = DEFAULT_MAX_KEYS,
    ) -> None:
        if not callable(clock):
            raise ConfigurationError("clock must be callable")
        if max_keys is not None and (
            isinstance(max_keys, bool) or not isinstance(max_keys, int) or max_keys < 1
        ):
            raise ConfigurationError(
                f"max_keys must be a positive integer or None, got {max_keys!r}"
            )
        self._clock = clock
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._groups: dict[str, _Group] = {}
        self._last_time = 0.0

    def hit(self, key: str, algorithm: Algorithm) -> RateLimitResult:
        """Decide one request for ``key`` under ``algorithm``."""
        namespace = algorithm.namespace
        with self._lock:
            # Read the clock under the lock so state sees time in order.
            now = self._clock()
            if math.isfinite(now):
                self._last_time = now
            else:
                now = self._last_time

            group = self._groups.get(namespace)
            if group is None:
                group = self._groups[namespace] = (algorithm, OrderedDict())
            self._reclaim(now)

            states = group[1]
            state = states.get(key)
            if state is None:
                if self._max_keys is not None and len(states) >= self._max_keys:
                    states.popitem(last=False)
                state = states[key] = algorithm.new_state()
            else:
                states.move_to_end(key)
            return algorithm.hit(state, now)

    def __len__(self) -> int:
        """Number of keys currently held in memory."""
        with self._lock:
            return sum(len(states) for _, states in self._groups.values())

    def _reclaim(self, now: float) -> None:
        # Every limit is visited, so state of an unused limiter is freed too.
        for algorithm, states in self._groups.values():
            for _ in range(_SWEEP_BATCH):
                if not states:
                    break
                oldest = next(iter(states))
                if not algorithm.is_idle(states[oldest], now):
                    break
                del states[oldest]
