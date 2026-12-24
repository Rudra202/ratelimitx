"""The arithmetic behind both bucket algorithms."""

from __future__ import annotations

from dataclasses import dataclass

from ratelimitx.algorithms._base import build_result, to_us
from ratelimitx.algorithms.base import Algorithm
from ratelimitx.types import RateLimitResult


@dataclass(slots=True)
class _Level:
    credit: int  # free space, in the units described on Bucket
    at: int | None = None  # when it was measured; None for a new key


class Bucket(Algorithm):
    """A bucket of ``capacity`` units, recovering ``requests`` per ``window``.

    Free space is counted in integer "credit": one request costs one window's
    worth of microseconds and each elapsed microsecond restores ``requests``
    credit. Updating it needs no division, so nothing drifts.

    A time earlier than one already seen for a key is treated as that latest
    time, so a clock stepping backwards frees no quota.
    """

    _default_capacity: int

    def __init__(
        self, requests: int, window: float, *, burst: int | None = None
    ) -> None:
        super().__init__(requests, window)
        self._capacity = self._default_capacity if burst is None else burst
        self._cost = max(1, to_us(self.window))
        self._full = self._capacity * self._cost

    @property
    def capacity(self) -> int:
        return self._capacity

    def new_state(self) -> _Level:
        return _Level(self._full)

    def hit(self, state: _Level, now: float) -> RateLimitResult:
        at = to_us(now)
        if state.at is not None:
            at = max(at, state.at)
            state.credit = self._recovered(state.credit, at - state.at)
        state.at = at

        allowed = state.credit >= self._cost
        if allowed:
            state.credit -= self._cost

        remaining = state.credit // self._cost
        missing = (remaining + 1) * self._cost - state.credit
        # Ceiling division: waiting this long is always enough.
        reset_us = -(-missing // self.requests)
        return build_result(allowed, self.capacity, remaining, reset_us)

    def is_idle(self, state: _Level, now: float) -> bool:
        if state.at is None:
            return True
        elapsed = max(0, to_us(now) - state.at)
        return self._recovered(state.credit, elapsed) == self._full

    def _recovered(self, credit: int, elapsed: int) -> int:
        return min(self._full, credit + elapsed * self.requests)
