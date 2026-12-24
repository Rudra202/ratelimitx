"""Shared types."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

Clock = Callable[[], float]
"""Returns the current time in seconds. Must never go backwards."""


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Outcome of one rate-limit decision.

    Attributes:
        allowed: Whether the request was accepted and counted.
        limit: Most requests a fresh key can make at once: ``requests`` for
            window algorithms, the bucket capacity for bucket algorithms.
        remaining: Further requests that would be accepted right now.
        reset_after: Seconds until ``remaining`` next increases.
        retry_after: Seconds until a request would be accepted; ``0`` if allowed.
        degraded: The storage backend failed and this decision comes from the
            ``on_backend_error`` policy, not from real counts.
    """

    allowed: bool
    limit: int
    remaining: int
    reset_after: float
    retry_after: float
    degraded: bool = False


class Observer(Protocol):
    """Receives limiter events, for metrics. Exceptions it raises are logged."""

    def on_decision(self, result: RateLimitResult, duration: float) -> None:
        """Called after every decision; ``duration`` is in seconds."""

    def on_backend_error(self, error: Exception) -> None:
        """Called when the storage backend fails."""
