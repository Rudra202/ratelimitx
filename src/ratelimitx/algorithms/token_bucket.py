"""Token-bucket algorithm."""

from __future__ import annotations

from ratelimitx.algorithms._bucket import Bucket


class TokenBucket(Bucket):
    """Spend one token per request from a bucket that refills continuously.

    A key's bucket starts full, holds ``burst`` tokens (default ``requests``)
    and refills at ``requests / window`` tokens per second. A request is
    accepted if a whole token is available, so over any ``t`` seconds no more
    than ``capacity + t * requests / window`` hits are accepted.
    """

    name = "token_bucket"

    def __init__(
        self, requests: int, window: float, *, burst: int | None = None
    ) -> None:
        self._default_capacity = requests
        super().__init__(requests, window, burst=burst)
