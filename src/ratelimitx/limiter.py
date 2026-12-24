"""Public rate limiters."""

from __future__ import annotations

import logging
import math
import time
from numbers import Real
from typing import Literal

from ratelimitx.algorithms import create_algorithm
from ratelimitx.algorithms.base import Algorithm
from ratelimitx.backends.base import AsyncBackend, Backend
from ratelimitx.backends.memory import MemoryBackend
from ratelimitx.exceptions import (
    BackendError,
    ConfigurationError,
    RateLimitError,
    RateLimitExceeded,
)
from ratelimitx.types import Clock, Observer, RateLimitResult

ErrorPolicy = Literal["raise", "allow", "deny"]

_log = logging.getLogger("ratelimitx")

MAX_WINDOW = 10**9
"""Longest accepted window in seconds (about 31 years)."""

MAX_KEY_LENGTH = 1024
"""Longest accepted key, in characters."""

_LOG_INTERVAL = 10.0


class _BaseLimiter:
    _requests: int
    _window: float
    _algorithm: Algorithm
    _backend: Backend | AsyncBackend
    _on_backend_error: ErrorPolicy
    _observer: Observer | None
    _next_log: float

    def __init__(
        self,
        requests: int,
        window: float,
        *,
        clock: Clock | None = None,
        algorithm: str = "sliding_window",
        burst: int | None = None,
        backend: Backend | AsyncBackend | None = None,
        on_backend_error: ErrorPolicy = "raise",
        observer: Observer | None = None,
    ) -> None:
        if isinstance(requests, bool) or not isinstance(requests, int) or requests < 1:
            raise ConfigurationError(
                f"requests must be a positive integer, got {requests!r}"
            )
        if (
            isinstance(window, bool)
            or not isinstance(window, Real)
            or not math.isfinite(window)
            or not 0 < window <= MAX_WINDOW
        ):
            raise ConfigurationError(
                f"window must be a positive number of seconds up to {MAX_WINDOW}, "
                f"got {window!r}"
            )
        if clock is not None and not callable(clock):
            raise ConfigurationError("clock must be callable")
        if clock is not None and backend is not None:
            raise ConfigurationError(
                "clock only applies to the default backend; "
                "give it to MemoryBackend instead"
            )
        if on_backend_error not in ("raise", "allow", "deny"):
            raise ConfigurationError(
                "on_backend_error must be 'raise', 'allow' or 'deny'"
            )

        self._requests = requests
        self._window = window
        self._algorithm = create_algorithm(algorithm, requests, float(window), burst)
        self._backend = (
            backend if backend is not None else MemoryBackend(clock or time.monotonic)
        )
        self._on_backend_error = on_backend_error
        if observer is not None and not all(
            callable(getattr(observer, name, None))
            for name in ("on_decision", "on_backend_error")
        ):
            raise ConfigurationError(
                "observer needs on_decision and on_backend_error methods"
            )
        self._observer = observer
        self._next_log = 0.0
        self._check_backend()

    def _check_backend(self) -> None:
        raise NotImplementedError

    @property
    def requests(self) -> int:
        """Requests per window."""
        return self._requests

    @property
    def window(self) -> float:
        """Window length in seconds."""
        return self._window

    @property
    def algorithm(self) -> str:
        """Name of the algorithm in use."""
        return self._algorithm.name

    @property
    def backend(self) -> Backend | AsyncBackend:
        """Where state is stored."""
        return self._backend

    @property
    def tracked_clients(self) -> int:
        """Number of keys held in memory; only for the in-memory backend."""
        if not isinstance(self._backend, MemoryBackend):
            raise RateLimitError("tracked_clients is only known for MemoryBackend")
        return len(self._backend)

    @staticmethod
    def _check_key(key: str) -> None:
        if not isinstance(key, str):
            raise TypeError(f"key must be a str, got {type(key).__name__}")
        if len(key) > MAX_KEY_LENGTH:
            raise ValueError(f"key is longer than {MAX_KEY_LENGTH} characters")

    def _fallback(self, error: BackendError) -> RateLimitResult:
        self._notify("on_backend_error", error)
        if self._on_backend_error == "raise":
            raise error
        now = time.monotonic()
        if now >= self._next_log:
            self._next_log = now + _LOG_INTERVAL
            _log.warning(
                "rate-limit backend failed; policy=%s", self._on_backend_error
            )
        allowed = self._on_backend_error == "allow"
        wait = 0.0 if allowed else 1.0
        return RateLimitResult(
            allowed, self._algorithm.capacity, 0, wait, wait, degraded=True
        )

    def _notify(self, event: str, *args: object) -> None:
        if self._observer is None:
            return
        try:
            getattr(self._observer, event)(*args)
        except Exception:
            _log.exception("rate-limit observer failed")


class RateLimiter(_BaseLimiter):
    """Thread-safe synchronous rate limiter.

    Args:
        requests: Requests per window. A positive integer.
        window: Window length in seconds. A positive, finite number.
        clock: Monotonic time source for the default backend; for tests.
        algorithm: ``"sliding_window"`` (default), ``"fixed_window"``,
            ``"token_bucket"`` or ``"leaky_bucket"``.
        burst: Bucket capacity; bucket algorithms only.
        backend: A :class:`~ratelimitx.backends.Backend`. Defaults to a
            private in-memory one.
        on_backend_error: ``"raise"`` propagates
            :class:`~ratelimitx.BackendError`, ``"allow"`` fails open,
            ``"deny"`` fails closed.
        observer: Receives decisions and errors, for metrics.

    Raises:
        ConfigurationError: If an argument is invalid.
    """

    def _check_backend(self) -> None:
        if not isinstance(self._backend, Backend):
            raise ConfigurationError(
                "RateLimiter needs a synchronous Backend; use AsyncRateLimiter"
            )

    def hit(self, key: str) -> RateLimitResult:
        """Count one request for ``key`` if allowed, and report the outcome."""
        self._check_key(key)
        backend = self._backend
        assert isinstance(backend, Backend)  # checked on construction
        start = time.perf_counter()
        try:
            result = backend.hit(key, self._algorithm)
        except BackendError as error:
            result = self._fallback(error)
        self._notify("on_decision", result, time.perf_counter() - start)
        return result

    def check(self, key: str) -> RateLimitResult:
        """Like :meth:`hit`, but raise when the request is rejected.

        Raises:
            RateLimitExceeded: If ``key`` is over its limit.
        """
        result = self.hit(key)
        if not result.allowed:
            raise RateLimitExceeded(result)
        return result


class AsyncRateLimiter(_BaseLimiter):
    """:class:`RateLimiter` with ``await``-able methods.

    Takes the same arguments. ``backend`` may be an
    :class:`~ratelimitx.backends.AsyncBackend` or the in-memory backend.
    """

    def _check_backend(self) -> None:
        if not isinstance(self._backend, (AsyncBackend, MemoryBackend)):
            raise ConfigurationError(
                "AsyncRateLimiter needs an AsyncBackend or MemoryBackend"
            )

    async def hit(self, key: str) -> RateLimitResult:
        """Count one request for ``key`` if allowed, and report the outcome."""
        self._check_key(key)
        start = time.perf_counter()
        try:
            if isinstance(self._backend, AsyncBackend):
                result = await self._backend.hit(key, self._algorithm)
            else:
                result = self._backend.hit(key, self._algorithm)
        except BackendError as error:
            result = self._fallback(error)
        self._notify("on_decision", result, time.perf_counter() - start)
        return result

    async def check(self, key: str) -> RateLimitResult:
        """Like :meth:`hit`, but raise when the request is rejected."""
        result = await self.hit(key)
        if not result.allowed:
            raise RateLimitExceeded(result)
        return result
