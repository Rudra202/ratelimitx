"""Shared types."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Clock = Callable[[], float]
"""Returns the current time in seconds. Must never go backwards."""


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Outcome of one rate-limit decision.

    Attributes:
        allowed: Whether the request was accepted and counted.
        limit: Maximum requests per window.
        remaining: Requests still available right now.
        reset_after: Seconds until the oldest counted request expires, which
            is when one more slot becomes available.
        retry_after: Seconds to wait before retrying; ``0`` if allowed.
    """

    allowed: bool
    limit: int
    remaining: int
    reset_after: float
    retry_after: float
