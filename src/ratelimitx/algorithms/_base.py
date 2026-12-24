"""Time handling shared by the integer-time algorithms.

They work in whole microseconds, so sums and comparisons at window boundaries
are exact and reported times have at most six decimal places. Windows shorter
than a microsecond are treated as one microsecond.
"""

from __future__ import annotations

from ratelimitx.types import RateLimitResult

MICROSECONDS = 1_000_000


def to_us(seconds: float) -> int:
    """Convert seconds to whole microseconds."""
    return round(seconds * MICROSECONDS)


def build_result(
    allowed: bool, limit: int, remaining: int, reset_us: int
) -> RateLimitResult:
    """Build a result; a rejected caller can retry at the next reset."""
    reset_after = reset_us / MICROSECONDS
    return RateLimitResult(
        allowed=allowed,
        limit=limit,
        remaining=remaining,
        reset_after=reset_after,
        retry_after=0.0 if allowed else reset_after,
    )
