"""Exceptions raised by RateLimitX."""

from __future__ import annotations

from ratelimitx.types import RateLimitResult


class RateLimitError(Exception):
    """Base class for all RateLimitX errors."""


class ConfigurationError(RateLimitError, ValueError):
    """A limiter or middleware was configured with an invalid value."""


class BackendError(RateLimitError):
    """A storage backend could not make a decision."""


class RateLimitExceeded(RateLimitError):
    """Raised by :meth:`ratelimitx.RateLimiter.check` when a key is over its limit."""

    def __init__(self, result: RateLimitResult) -> None:
        super().__init__(f"Rate limit exceeded; retry in {result.retry_after:g}s")
        self.result = result
