"""Fixed-window counter algorithm."""

from __future__ import annotations

from dataclasses import dataclass

from ratelimitx.algorithms._base import build_result, to_us
from ratelimitx.algorithms.base import Algorithm
from ratelimitx.types import RateLimitResult


@dataclass(slots=True)
class _Window:
    start: int = 0
    count: int = 0  # zero only for a key that has never been seen
    latest: int = 0


class FixedWindow(Algorithm):
    """At most ``requests`` accepted hits per key in each fixed window.

    A key's window opens at its first request and lasts ``window`` seconds;
    the next one opens at the first request after it ends. All quota returns at
    once, so up to ``2 * requests`` can be accepted in a short span around the
    end of a window. Use a sliding window if that matters.

    A time earlier than one already seen for a key is treated as that latest
    time, so a clock stepping backwards frees no quota.
    """

    name = "fixed_window"

    def __init__(self, requests: int, window: float) -> None:
        super().__init__(requests, window)
        self._window_us = max(1, to_us(self.window))

    def new_state(self) -> _Window:
        return _Window()

    def hit(self, state: _Window, now: float) -> RateLimitResult:
        at = to_us(now)
        if state.count:
            at = max(at, state.latest)
        state.latest = at

        if not state.count or at >= state.start + self._window_us:
            state.start = at
            state.count = 0

        allowed = state.count < self.requests
        if allowed:
            state.count += 1

        return build_result(
            allowed,
            self.capacity,
            self.requests - state.count,
            state.start + self._window_us - at,
        )

    def is_idle(self, state: _Window, now: float) -> bool:
        return not state.count or to_us(now) >= state.start + self._window_us
