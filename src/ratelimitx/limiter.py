"""Public rate limiter."""

from __future__ import annotations

import math
import time
from numbers import Real

from ratelimitx.algorithms.sliding_window import SlidingWindowLog
from ratelimitx.exceptions import ConfigurationError, RateLimitExceeded
from ratelimitx.types import Clock, RateLimitResult


class RateLimiter:
    """Thread-safe, in-memory sliding-window rate limiter.

    Args:
        requests: Maximum requests per key in any window. A positive integer.
        window: Window length in seconds. A positive, finite number.
        clock: Time source in seconds; must be monotonic. Override in tests.

    Raises:
        ConfigurationError: If an argument is invalid.

    State lives in this object and this process only.
    """

    def __init__(
        self,
        requests: int,
        window: float,
        *,
        clock: Clock = time.monotonic,
    ) -> None:
        if isinstance(requests, bool) or not isinstance(requests, int) or requests < 1:
            raise ConfigurationError(
                f"requests must be a positive integer, got {requests!r}"
            )
        if (
            isinstance(window, bool)
            or not isinstance(window, Real)
            or not math.isfinite(window)
            or window <= 0
        ):
            raise ConfigurationError(
                f"window must be a positive finite number of seconds, got {window!r}"
            )
        if not callable(clock):
            raise ConfigurationError("clock must be callable")

        self._requests = requests
        self._window = window
        self._algorithm = SlidingWindowLog(requests, float(window), clock)

    @property
    def requests(self) -> int:
        """Maximum requests per window."""
        return self._requests

    @property
    def window(self) -> float:
        """Window length in seconds."""
        return self._window

    @property
    def tracked_clients(self) -> int:
        """Number of keys currently held in memory."""
        return len(self._algorithm)

    def hit(self, key: str) -> RateLimitResult:
        """Count one request for ``key`` if allowed, and report the outcome."""
        return self._algorithm.hit(key)

    def check(self, key: str) -> RateLimitResult:
        """Like :meth:`hit`, but raise when the request is rejected.

        Raises:
            RateLimitExceeded: If ``key`` is over its limit.
        """
        result = self.hit(key)
        if not result.allowed:
            raise RateLimitExceeded(result)
        return result
