"""RateLimitX: rate limiting with in-memory and Redis backends."""

from ratelimitx.exceptions import (
    BackendError,
    ConfigurationError,
    RateLimitError,
    RateLimitExceeded,
)
from ratelimitx.limiter import AsyncRateLimiter, RateLimiter
from ratelimitx.types import Clock, Observer, RateLimitResult

__version__ = "0.2.0"

__all__ = [
    "AsyncRateLimiter",
    "BackendError",
    "Clock",
    "ConfigurationError",
    "Observer",
    "RateLimitError",
    "RateLimitExceeded",
    "RateLimitResult",
    "RateLimiter",
    "__version__",
]
