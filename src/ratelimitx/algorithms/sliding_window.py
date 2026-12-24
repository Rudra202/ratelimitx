"""Sliding-window log algorithm."""

from __future__ import annotations

from collections import deque

from ratelimitx.algorithms.base import Algorithm
from ratelimitx.types import Clock, RateLimitResult


class SlidingWindow(Algorithm):
    """At most ``requests`` accepted hits per key in any ``window`` seconds.

    State is the expiry time of each accepted hit, so memory per key is bounded
    by ``requests``.
    """

    name = "sliding_window"

    def new_state(self) -> deque[float]:
        return deque()

    def hit(self, state: deque[float], now: float) -> RateLimitResult:
        if state:
            # A clock that steps backwards frees no quota and keeps order.
            now = max(now, state[-1] - self.window)
        while state and state[0] <= now:
            state.popleft()

        allowed = len(state) < self.requests
        if allowed:
            state.append(now + self.window)

        # Rounding hides float noise such as 60.00000000001.
        # A wait is never reported as zero.
        reset_after = max(round(state[0] - now, 6), 0.000001)
        return RateLimitResult(
            allowed=allowed,
            limit=self.requests,
            remaining=self.requests - len(state),
            reset_after=reset_after,
            retry_after=0.0 if allowed else reset_after,
        )

    def is_idle(self, state: deque[float], now: float) -> bool:
        return not state or state[-1] <= now


class SlidingWindowLog:
    """v0.1 interface: a sliding window with its own in-memory storage."""

    def __init__(self, requests: int, window: float, clock: Clock) -> None:
        from ratelimitx.backends.memory import MemoryBackend

        self._algorithm = SlidingWindow(requests, window)
        self._backend = MemoryBackend(clock)

    def hit(self, key: str) -> RateLimitResult:
        """Try to record one request for ``key`` and report the outcome."""
        return self._backend.hit(key, self._algorithm)

    def __len__(self) -> int:
        return len(self._backend)
