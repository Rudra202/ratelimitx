"""The algorithm contract.

An algorithm holds only configuration. Per-key state is created by
:meth:`Algorithm.new_state` and owned by a backend, which also provides locking.
The in-memory backend runs :meth:`Algorithm.hit` directly; the Redis backend
reimplements each algorithm in Lua, selected by :attr:`Algorithm.name`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from ratelimitx.types import RateLimitResult


class Algorithm(ABC):
    """Base class for rate-limiting algorithms.

    Args:
        requests: Requests per ``window``. Already validated by the caller.
        window: Window length in seconds. Already validated by the caller.
    """

    name: ClassVar[str]

    def __init__(self, requests: int, window: float) -> None:
        self.requests = requests
        self.window = float(window)

    @property
    def capacity(self) -> int:
        """Value reported as ``RateLimitResult.limit``."""
        return self.requests

    @property
    def namespace(self) -> str:
        """Identifies this configuration, so differing limits never share state."""
        return f"{self.name}:{self.requests}:{self.window!r}:{self.capacity}"

    @abstractmethod
    def new_state(self) -> Any:
        """Return the mutable state for a key that has never been seen."""

    @abstractmethod
    def hit(self, state: Any, now: float) -> RateLimitResult:
        """Decide one request at time ``now``, updating ``state`` in place.

        Rejected requests must not consume quota.
        """

    @abstractmethod
    def is_idle(self, state: Any, now: float) -> bool:
        """Whether ``state`` is equivalent to a new one and can be discarded."""
