"""Leaky-bucket algorithm (the "meter" form)."""

from __future__ import annotations

from ratelimitx.algorithms._bucket import Bucket


class LeakyBucket(Bucket):
    """Add one unit per request to a bucket that drains at a constant rate.

    A key's bucket starts empty, holds ``burst`` units (default 1) and drains
    at ``requests / window`` units per second. A request that would overflow it
    is rejected, so with the default capacity accepted requests are at least
    ``window / requests`` seconds apart.

    This is the leaky bucket *as a meter*: it decides immediately and never
    queues or delays a request. Given the same capacity, its decisions are
    identical to :class:`~ratelimitx.algorithms.token_bucket.TokenBucket`.
    """

    name = "leaky_bucket"
    _default_capacity = 1
