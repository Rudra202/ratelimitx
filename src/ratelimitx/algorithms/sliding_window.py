"""Sliding-window log algorithm."""

from __future__ import annotations

import threading
from collections import deque

from ratelimitx.types import Clock, RateLimitResult


class SlidingWindowLog:
    """Allow at most ``requests`` accepted hits per key in any ``window`` seconds.

    Each accepted hit is stored as the time at which it expires, so memory per
    key is bounded by ``requests``. Rejected hits are not stored. Keys with no
    live hits are swept out at most once per window.

    All methods are thread-safe. Arguments are assumed to be valid; use
    :class:`ratelimitx.RateLimiter` for validation.
    """

    def __init__(self, requests: int, window: float, clock: Clock) -> None:
        self._requests = requests
        self._window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._log: dict[str, deque[float]] = {}
        self._next_sweep = clock() + window

    def hit(self, key: str) -> RateLimitResult:
        """Try to record one request for ``key`` and report the outcome."""
        with self._lock:
            # Read the clock under the lock so each deque stays ordered.
            now = self._clock()
            if now >= self._next_sweep:
                self._sweep(now)

            expiries = self._log.get(key)
            if expiries is None:
                expiries = self._log[key] = deque()
            while expiries and expiries[0] <= now:
                expiries.popleft()

            allowed = len(expiries) < self._requests
            if allowed:
                expiries.append(now + self._window)

            # Rounding hides float noise such as 60.00000000001.
            reset_after = round(expiries[0] - now, 6)
            return RateLimitResult(
                allowed=allowed,
                limit=self._requests,
                remaining=self._requests - len(expiries),
                reset_after=reset_after,
                retry_after=0.0 if allowed else reset_after,
            )

    def __len__(self) -> int:
        """Number of keys currently held in memory."""
        with self._lock:
            return len(self._log)

    def _sweep(self, now: float) -> None:
        stale = [key for key, log in self._log.items() if log[-1] <= now]
        for key in stale:
            del self._log[key]
        self._next_sweep = now + self._window
