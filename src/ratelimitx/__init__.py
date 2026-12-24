"""RateLimitX: in-memory sliding-window rate limiting."""

from ratelimitx.exceptions import (
    ConfigurationError,
    RateLimitError,
    RateLimitExceeded,
)
from ratelimitx.limiter import RateLimiter
from ratelimitx.types import Clock, RateLimitResult

__version__ = "0.1.0"

__all__ = [
    "Clock",
    "ConfigurationError",
    "RateLimitError",
    "RateLimitExceeded",
    "RateLimitResult",
    "RateLimiter",
    "__version__",
]
