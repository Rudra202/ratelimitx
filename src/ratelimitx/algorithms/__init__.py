"""Rate-limiting algorithms."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from ratelimitx.algorithms.base import Algorithm
from ratelimitx.algorithms.sliding_window import SlidingWindow, SlidingWindowLog
from ratelimitx.exceptions import ConfigurationError

ALGORITHMS: dict[str, tuple[str, str]] = {
    "sliding_window": ("sliding_window", "SlidingWindow"),
    "fixed_window": ("fixed_window", "FixedWindow"),
    "token_bucket": ("token_bucket", "TokenBucket"),
    "leaky_bucket": ("leaky_bucket", "LeakyBucket"),
}
"""Public name to (submodule, class name)."""

_BUCKETS = frozenset({"token_bucket", "leaky_bucket"})


def create_algorithm(
    name: str, requests: int, window: float, burst: int | None = None
) -> Algorithm:
    """Build an algorithm by name. ``burst`` applies to bucket algorithms only."""
    if not isinstance(name, str) or name not in ALGORITHMS:
        raise ConfigurationError(
            f"algorithm must be one of {sorted(ALGORITHMS)}, got {name!r}"
        )
    if burst is not None:
        if name not in _BUCKETS:
            raise ConfigurationError(f"burst does not apply to {name}")
        if isinstance(burst, bool) or not isinstance(burst, int) or burst < 1:
            raise ConfigurationError(f"burst must be a positive integer, got {burst!r}")

    module_name, class_name = ALGORITHMS[name]
    module = import_module(f"ratelimitx.algorithms.{module_name}")
    cls: Any = getattr(module, class_name)
    options = {"burst": burst} if name in _BUCKETS else {}
    algorithm: Algorithm = cls(requests, window, **options)
    return algorithm


__all__ = [
    "ALGORITHMS",
    "Algorithm",
    "SlidingWindow",
    "SlidingWindowLog",
    "create_algorithm",
]
