"""The backend contract."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ratelimitx.algorithms.base import Algorithm
from ratelimitx.types import RateLimitResult


class Backend(ABC):
    """Synchronous storage for limiter state.

    ``hit`` must be atomic per key across every process sharing the storage,
    and must raise :class:`~ratelimitx.BackendError` for storage failures
    (never return a made-up result).
    """

    @abstractmethod
    def hit(self, key: str, algorithm: Algorithm) -> RateLimitResult:
        """Decide one request for ``key`` under ``algorithm``."""


class AsyncBackend(ABC):
    """Asynchronous counterpart of :class:`Backend`, with the same rules."""

    @abstractmethod
    async def hit(self, key: str, algorithm: Algorithm) -> RateLimitResult:
        """Decide one request for ``key`` under ``algorithm``."""
