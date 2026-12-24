"""Redis storage, for limits shared between processes and servers.

Every decision is one Lua script, so it is atomic, and it uses the Redis
server's clock, so application hosts need not agree on the time. Requires the
``redis`` extra.

Failures raise :class:`~ratelimitx.BackendError`; whether a request is then
allowed or denied is the limiter's ``on_backend_error`` policy.
"""

from __future__ import annotations

import math
import warnings
from importlib import resources
from numbers import Real
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

try:
    import redis
    import redis.asyncio
    from redis.asyncio.retry import Retry as AsyncRetry
    from redis.backoff import NoBackoff
    from redis.retry import Retry
except ImportError as exc:  # pragma: no cover - needs an env without redis-py
    raise ImportError(
        "The Redis backend needs extra dependencies: "
        "from the cloned RateLimitX project directory, run: "
        'pip install -e ".[redis]"'
    ) from exc

from ratelimitx.algorithms.base import Algorithm
from ratelimitx.backends.base import AsyncBackend, Backend
from ratelimitx.exceptions import BackendError, ConfigurationError
from ratelimitx.types import RateLimitResult

__all__ = ["AsyncRedisBackend", "RedisBackend"]

_BUCKETS = frozenset({"token_bucket", "leaky_bucket"})
_SCRIPT_FILES = {
    "sliding_window": "sliding_window.lua",
    "fixed_window": "fixed_window.lua",
    "token_bucket": "bucket.lua",
    "leaky_bucket": "bucket.lua",
}

_MAX_SPAN = 1e9  # seconds, about 31 years
_MAX_EXACT = 2**53  # Lua numbers are doubles


class _Scripts:
    """What the sync and async backends share: scripts, keys and replies."""

    def __init__(self, client: Any, prefix: str) -> None:
        if not isinstance(prefix, str) or not prefix:
            raise ConfigurationError(f"prefix must be a non-empty str, got {prefix!r}")
        self._client = client
        self._prefix = prefix
        self._owns_client = False
        folder = resources.files("ratelimitx.backends") / "lua"
        # register_script sends nothing yet; calls use EVALSHA and reload the
        # script if the server has forgotten it (restart, SCRIPT FLUSH).
        self._scripts = {
            name: client.register_script((folder / file).read_text("utf-8"))
            for name, file in _SCRIPT_FILES.items()
        }

    def _prepare(
        self, key: str, algorithm: Algorithm
    ) -> tuple[Any, list[bytes], list[Any]]:
        script = self._scripts.get(algorithm.name)
        if script is None:
            raise ConfigurationError(
                f"the Redis backend does not support algorithm {algorithm.name!r}"
            )
        # The longest a key can live: one window, or the time to refill a bucket.
        span = algorithm.window * max(1.0, algorithm.capacity / algorithm.requests)
        if span > _MAX_SPAN:
            raise ConfigurationError(
                f"the Redis backend supports spans up to {_MAX_SPAN:g} seconds, "
                f"this limit needs {span:g}"
            )
        # surrogatepass: any str the in-memory backend accepts works here too.
        name = f"{self._prefix}:{algorithm.namespace}:{key}"
        return script, [name.encode("utf-8", "surrogatepass")], _args(algorithm)


_BAD_URL = (
    "invalid Redis URL or query option; percent-encode reserved characters "
    "in the password"
)

# Query options accepted by from_url. redis-py passes any other name, and many
# values, straight to the connection, where they fail on every request with
# errors that bypass on_backend_error, or switch retries back on.
_URL_OPTIONS = frozenset(
    """client_name db decode_responses health_check_interval max_connections
    password protocol socket_connect_timeout socket_keepalive socket_timeout
    ssl_ca_certs ssl_ca_path ssl_cert_reqs ssl_certfile ssl_check_hostname
    ssl_keyfile ssl_password timeout username""".split()
)


def _check_url(url: str) -> None:
    """Refuse a URL that redis-py would accept but misread."""
    parts = urlsplit(url)
    # An unencoded "/", "?" or "#" in a password ends the host part early, and
    # the start of the password is then read as the host or port.
    if parts.scheme == "unix":
        split = bool(parts.netloc) and not parts.netloc.endswith("@")
    else:
        split = "@" in parts.path + parts.query + parts.fragment
    if split or set(parse_qs(parts.query, keep_blank_values=True)) - _URL_OPTIONS:
        raise ValueError(_BAD_URL)


def _check_pool(pool: Any) -> None:
    """Fail now, not on every request, if an option has an unusable value."""
    options = pool.connection_kwargs
    if pool.timeout is not None:
        pool.timeout = float(pool.timeout)  # redis-py 5 leaves it a string
    for seconds in (
        pool.timeout,
        options.get("socket_timeout"),
        options.get("socket_connect_timeout"),
    ):
        if seconds is not None and not (math.isfinite(seconds) and seconds > 0):
            raise ValueError(_BAD_URL)
    pool.connection_class(**options)  # does not connect


def _check_client(client: Any, wrong: tuple[type, ...]) -> None:
    if isinstance(client, wrong):
        raise ConfigurationError(
            f"{type(client).__name__} is the wrong kind of client; use "
            "RedisBackend for sync and AsyncRedisBackend for asyncio clients"
        )
    pool = getattr(client, "connection_pool", None)
    options = getattr(pool, "connection_kwargs", {})
    retry = options.get("retry")
    # redis-py 5 also retries for these two options, without a retry object.
    if (retry is not None and getattr(retry, "_retries", 0) != 0) or (
        retry is None
        and (options.get("retry_on_timeout") or options.get("retry_on_error"))
    ):
        warnings.warn(
            "this Redis client retries commands: an outage can stall each "
            "request and a retried check can count twice. Pass "
            "retry=Retry(NoBackoff(), 0), or use from_url().",
            UserWarning,
            stacklevel=3,
        )


def _args(algorithm: Algorithm) -> list[int]:
    """Script arguments, with times in whole microseconds."""
    window = max(1, round(algorithm.window * 1_000_000))
    if algorithm.name not in _BUCKETS:
        return [algorithm.requests, window]
    # Credit only ever changes by multiples of this divisor, so dividing it out
    # changes no decision and keeps the numbers small enough to be exact.
    divisor = math.gcd(algorithm.requests, window)
    cost = window // divisor
    full = algorithm.capacity * cost
    if full > _MAX_EXACT:
        raise ConfigurationError(
            "this bucket is too large for the Redis backend to count exactly; "
            "use a smaller burst or window, or a rate that divides the window"
        )
    return [algorithm.requests // divisor, cost, full]


def _result(reply: list[Any], algorithm: Algorithm) -> RateLimitResult:
    allowed, number, reset_us = reply
    # Bucket scripts return what remains; window scripts return what is used.
    bucket = algorithm.name in _BUCKETS
    remaining = int(number) if bucket else algorithm.requests - int(number)
    reset_after = int(reset_us) / 1_000_000
    return RateLimitResult(
        allowed=bool(allowed),
        limit=algorithm.capacity,
        remaining=remaining,
        reset_after=reset_after,
        retry_after=0.0 if allowed else reset_after,
    )


def _failure(exc: Exception) -> BackendError:
    return BackendError(f"Redis rate-limit check failed: {type(exc).__name__}: {exc}")


def _pool_options(timeout: float, max_connections: int, retry: Any) -> dict[str, Any]:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, Real)
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ConfigurationError(
            f"timeout must be a positive finite number of seconds, got {timeout!r}"
        )
    if (
        isinstance(max_connections, bool)
        or not isinstance(max_connections, int)
        or max_connections < 1
    ):
        raise ConfigurationError(
            f"max_connections must be a positive integer, got {max_connections!r}"
        )
    return {
        "socket_timeout": timeout,
        "socket_connect_timeout": timeout,
        # How long to wait for a free connection when all are in use.
        "timeout": timeout,
        "max_connections": max_connections,
        # A script that timed out may still have run; retrying would count twice.
        "retry": retry,
    }


class RedisBackend(_Scripts, Backend):
    """Synchronous Redis storage. Thread-safe.

    Args:
        client: A ``redis.Redis``. Set its ``socket_timeout`` and
            ``socket_connect_timeout``, and disable its retries: a retried
            check can count one request twice. :meth:`from_url` does all this.
        prefix: Start of every key written. Applications that use the same
            prefix, database and limit settings share their counts.

    Raises:
        ConfigurationError: If an argument is invalid.
    """

    def __init__(self, client: redis.Redis, *, prefix: str = "ratelimitx") -> None:
        _check_client(client, (redis.asyncio.Redis, redis.asyncio.RedisCluster))
        super().__init__(client, prefix)

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        prefix: str = "ratelimitx",
        timeout: float = 0.5,
        max_connections: int = 50,
    ) -> RedisBackend:
        """Create a backend with its own connection pool.

        No connection is opened until the first :meth:`hit`. Options in the
        URL query string override these arguments; only connection options
        such as ``socket_timeout``, ``db`` and ``ssl_ca_certs`` are accepted.

        Args:
            url: ``redis://``, ``rediss://`` (TLS) or ``unix://`` URL.
            prefix: See the class.
            timeout: Seconds allowed for each of: waiting for a free
                connection, connecting, and each socket read or write.
            max_connections: Size of the connection pool.
        """
        options = _pool_options(timeout, max_connections, Retry(NoBackoff(), 0))
        try:
            _check_url(url)
            pool = redis.BlockingConnectionPool.from_url(url, **options)
            _check_pool(pool)
        except Exception:  # redis-py raises many types for a bad option
            # `from None`: the parser's message can quote part of a password.
            raise ConfigurationError(_BAD_URL) from None
        backend = cls(redis.Redis(connection_pool=pool), prefix=prefix)
        backend._owns_client = True
        return backend

    def hit(self, key: str, algorithm: Algorithm) -> RateLimitResult:
        """Decide one request for ``key`` under ``algorithm``.

        Raises:
            BackendError: If Redis cannot be reached, times out or refuses.
        """
        script, keys, args = self._prepare(key, algorithm)
        try:
            reply = script(keys=keys, args=args)
        except redis.RedisError as exc:
            raise _failure(exc) from exc
        return _result(reply, algorithm)

    def close(self) -> None:
        """Close connections made by :meth:`from_url`.

        A client you passed in stays open; closing it is up to you.
        """
        if self._owns_client:
            self._client.connection_pool.disconnect()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class AsyncRedisBackend(_Scripts, AsyncBackend):
    """:class:`RedisBackend` for ``asyncio``, with the same keys and scripts.

    Args:
        client: A ``redis.asyncio.Redis``, configured as described for
            :class:`RedisBackend`. It belongs to one event loop.
        prefix: See :class:`RedisBackend`.

    Raises:
        ConfigurationError: If an argument is invalid.
    """

    def __init__(
        self, client: redis.asyncio.Redis, *, prefix: str = "ratelimitx"
    ) -> None:
        _check_client(client, (redis.Redis, redis.RedisCluster))
        super().__init__(client, prefix)

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        prefix: str = "ratelimitx",
        timeout: float = 0.5,
        max_connections: int = 50,
    ) -> AsyncRedisBackend:
        """Like :meth:`RedisBackend.from_url`."""
        options = _pool_options(timeout, max_connections, AsyncRetry(NoBackoff(), 0))
        try:
            _check_url(url)
            pool = redis.asyncio.BlockingConnectionPool.from_url(url, **options)
            _check_pool(pool)
        except Exception:  # redis-py raises many types for a bad option
            # `from None`: the parser's message can quote part of a password.
            raise ConfigurationError(_BAD_URL) from None
        backend = cls(redis.asyncio.Redis(connection_pool=pool), prefix=prefix)
        backend._owns_client = True
        return backend

    async def hit(self, key: str, algorithm: Algorithm) -> RateLimitResult:
        """Decide one request for ``key`` under ``algorithm``.

        Raises:
            BackendError: If Redis cannot be reached, times out or refuses.
        """
        script, keys, args = self._prepare(key, algorithm)
        try:
            reply = await script(keys=keys, args=args)
        except redis.RedisError as exc:
            raise _failure(exc) from exc
        return _result(reply, algorithm)

    async def aclose(self) -> None:
        """Like :meth:`RedisBackend.close`."""
        if self._owns_client:
            await self._client.connection_pool.disconnect()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
