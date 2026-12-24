"""ASGI rate-limiting middleware for FastAPI and Starlette."""

from __future__ import annotations

import hashlib
import inspect
import ipaddress
import logging
import math
import time
from collections.abc import Awaitable, Callable, Iterable

try:
    from starlette.concurrency import run_in_threadpool
    from starlette.datastructures import MutableHeaders
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.types import ASGIApp, Message, Receive, Scope, Send
except ImportError as exc:  # pragma: no cover - needs an env without Starlette
    raise ImportError(
        "The FastAPI integration needs extra dependencies: "
        'from the cloned RateLimitX project directory, run: '
        'pip install -e ".[fastapi]"'
    ) from exc

from ratelimitx.backends.memory import MemoryBackend
from ratelimitx.exceptions import BackendError, ConfigurationError
from ratelimitx.limiter import AsyncRateLimiter, RateLimiter
from ratelimitx.types import RateLimitResult

_log = logging.getLogger("ratelimitx")

_HASH_KEYS_OVER = 256

KeyFunc = Callable[[Request], "str | Awaitable[str]"]
"""Returns the rate-limit key for a request. May be sync or async."""

_Network = ipaddress.IPv4Network | ipaddress.IPv6Network
_Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class RateLimitMiddleware:
    """Apply a :class:`~ratelimitx.RateLimiter` to every HTTP request.

    All non-excluded paths share one quota per client. WebSocket and lifespan
    traffic is passed through unchanged.

    Args:
        app: The ASGI application to wrap.
        limiter: A ``RateLimiter`` or ``AsyncRateLimiter``. A synchronous one
            with a non-memory backend runs in a worker thread. A backend
            failure answers 503 unless the limiter's policy is ``"allow"``.
        key_func: Maps a request to a client key. Defaults to the client IP.
        exclude_paths: Exact paths (without ``root_path``) that are not limited.
        trusted_proxies: IP addresses or CIDR ranges of reverse proxies whose
            ``X-Forwarded-For`` header may be believed. Empty by default, so
            the header is ignored. Cannot be combined with ``key_func``.

    Raises:
        ConfigurationError: If an argument is invalid. With
            ``app.add_middleware`` this surfaces when the application starts.
    """

    def __init__(
        self,
        app: ASGIApp,
        limiter: RateLimiter | AsyncRateLimiter,
        *,
        key_func: KeyFunc | None = None,
        exclude_paths: Iterable[str] = (),
        trusted_proxies: Iterable[str] = (),
    ) -> None:
        if not isinstance(limiter, (RateLimiter, AsyncRateLimiter)):
            raise ConfigurationError(
                "limiter must be a RateLimiter or AsyncRateLimiter instance"
            )
        if key_func is not None and not callable(key_func):
            raise ConfigurationError("key_func must be callable")
        if isinstance(exclude_paths, str) or isinstance(trusted_proxies, str):
            raise ConfigurationError(
                "exclude_paths and trusted_proxies must be lists, not strings"
            )

        self.app = app
        self.limiter = limiter
        self.exclude_paths = frozenset(exclude_paths)
        if not all(
            isinstance(path, str) and path.startswith("/")
            for path in self.exclude_paths
        ):
            raise ConfigurationError("every excluded path must start with '/'")

        try:
            self.trusted_proxies: tuple[_Network, ...] = tuple(
                ipaddress.ip_network(proxy) for proxy in trusted_proxies
            )
        except (TypeError, ValueError) as exc:
            raise ConfigurationError(f"invalid trusted proxy: {exc}") from exc
        for network in self.trusted_proxies:
            if network.prefixlen == 0:
                raise ConfigurationError(
                    f"trusting {network} lets every client choose its own key"
                )
            if getattr(network.network_address, "ipv4_mapped", None):
                raise ConfigurationError(
                    f"use the plain IPv4 form instead of {network}"
                )

        if key_func is not None and self.trusted_proxies:
            raise ConfigurationError(
                "trusted_proxies only affects the default IP key; "
                "do not combine it with key_func"
            )
        self.key_func: KeyFunc = key_func or self._client_ip
        self._next_log = 0.0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._is_excluded(scope):
            await self.app(scope, receive, send)
            return

        key = self.key_func(Request(scope))
        if inspect.isawaitable(key):
            key = await key
        if not isinstance(key, str):
            raise TypeError(f"key_func must return a str, got {type(key).__name__}")

        if len(key) > _HASH_KEYS_OVER:
            digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()
            key = f"sha256:{digest}"

        try:
            result = await self._hit(key)
        except BackendError as exc:
            self._log_failure(exc)
            await _unavailable()(scope, receive, send)
            return

        if result.degraded:
            # No real counts, so no rate-limit headers.
            app = self.app if result.allowed else _unavailable()
            await app(scope, receive, send)
            return
        headers = _rate_limit_headers(result)

        if not result.allowed:
            seconds = max(1, math.ceil(result.retry_after))
            unit = "second" if seconds == 1 else "seconds"
            response = JSONResponse(
                {"detail": f"Rate limit exceeded. Try again in {seconds} {unit}."},
                status_code=429,
                headers={**headers, "Retry-After": str(seconds)},
            )
            await response(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(headers)
            await send(message)

        await self.app(scope, receive, send_with_headers)

    def _log_failure(self, error: BackendError) -> None:
        # Once per interval, without the backend's text: it may hold addresses.
        now = time.monotonic()
        if now >= self._next_log:
            self._next_log = now + 10.0
            _log.error("rate-limit backend failed: %s", type(error).__name__)

    async def _hit(self, key: str) -> RateLimitResult:
        limiter = self.limiter
        if isinstance(limiter, AsyncRateLimiter):
            return await limiter.hit(key)
        if isinstance(limiter.backend, MemoryBackend):
            return limiter.hit(key)
        return await run_in_threadpool(limiter.hit, key)

    def _is_excluded(self, scope: Scope) -> bool:
        path: str = scope["path"]
        root_path: str = scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path) :]
        return path in self.exclude_paths

    def _client_ip(self, request: Request) -> str:
        """Return the client IP, consulting ``X-Forwarded-For`` only if trusted.

        The header is read right to left: each trusted proxy vouches for the
        entry before it, and the first untrusted address is the client. Entries
        further left were supplied by the client and are never used.
        """
        if request.client is None:
            # For example a Unix socket: all such requests share one quota.
            return "unknown"
        client = request.client.host
        address = _parse_ip(client)
        if address is None or not self._is_trusted(address):
            return client

        forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
        for entry in reversed(forwarded.split(",")):
            hop = _parse_ip(entry.strip())
            if hop is None:
                break
            client = str(hop)
            if not self._is_trusted(hop):
                break
        return client

    def _is_trusted(self, address: _Address) -> bool:
        return any(address in network for network in self.trusted_proxies)


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {"detail": "Rate limiter unavailable."},
        status_code=503,
        headers={"Retry-After": "1"},
    )


def _parse_ip(value: str) -> _Address | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    # Dual-stack sockets report IPv4 peers as ::ffff:a.b.c.d.
    return getattr(address, "ipv4_mapped", None) or address


def _rate_limit_headers(result: RateLimitResult) -> dict[str, str]:
    return {
        "X-RateLimit-Limit": str(result.limit),
        "X-RateLimit-Remaining": str(result.remaining),
        "X-RateLimit-Reset": str(math.ceil(result.reset_after)),
    }
