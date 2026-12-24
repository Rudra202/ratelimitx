"""In-process backend."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ratelimitx.algorithms.base import Algorithm
from ratelimitx.backends.base import Backend
from ratelimitx.types import Clock, RateLimitResult


@dataclass
class _Group:
    next_sweep: float
    states: dict[str, Any] = field(default_factory=dict)


class MemoryBackend(Backend):
    """Thread-safe state held in this process.

    Idle keys are swept out at most once per window, during a ``hit``.
    """

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._groups: dict[str, _Group] = {}

    def hit(self, key: str, algorithm: Algorithm) -> RateLimitResult:
        """Decide one request for ``key`` under ``algorithm``."""
        namespace = algorithm.namespace
        with self._lock:
            # Read the clock under the lock so state sees time in order.
            now = self._clock()
            group = self._groups.get(namespace)
            if group is None:
                group = self._groups[namespace] = _Group(now + algorithm.window)
            elif now >= group.next_sweep:
                stale = [
                    k for k, s in group.states.items() if algorithm.is_idle(s, now)
                ]
                for stale_key in stale:
                    del group.states[stale_key]
                group.next_sweep = now + algorithm.window

            state = group.states.get(key)
            if state is None:
                state = group.states[key] = algorithm.new_state()
            return algorithm.hit(state, now)

    def __len__(self) -> int:
        """Number of keys currently held in memory."""
        with self._lock:
            return sum(len(group.states) for group in self._groups.values())
