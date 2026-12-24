"""Unreachable, silent and refusing servers. No Redis installation needed."""

import asyncio
import socket
import threading
import time

import pytest
import redis

from ratelimitx import (
    AsyncRateLimiter,
    BackendError,
    ConfigurationError,
    RateLimiter,
)
from ratelimitx.algorithms.sliding_window import SlidingWindow
from ratelimitx.backends.redis import AsyncRedisBackend, RedisBackend

ALGORITHM = SlidingWindow(1, 60)


class FakePeer:
    """A TCP server that records connections and replies with fixed bytes."""

    def __init__(self, reply: bytes | None) -> None:
        self.reply = reply
        self.connections: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"redis://127.0.0.1:{self._listener.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            self.connections.append(connection)
            threading.Thread(
                target=self._serve, args=(connection,), daemon=True
            ).start()

    def _serve(self, connection: socket.socket) -> None:
        try:
            while connection.recv(65536):
                if self.reply is not None:
                    connection.sendall(self.reply)
        except OSError:
            pass

    def close(self) -> None:
        self._listener.close()
        for connection in self.connections:
            connection.close()


@pytest.fixture
def silent():
    peer = FakePeer(None)
    yield peer
    peer.close()


@pytest.fixture
def refused_url() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"redis://127.0.0.1:{port}"


def test_refused_connection_raises_backend_error(refused_url):
    failure = pytest.raises(BackendError, match="Redis rate-limit check failed")
    with RedisBackend.from_url(refused_url, timeout=0.2) as backend, failure as info:
        backend.hit("secret-key", ALGORITHM)
    # Windows retries a refused connect for seconds, so the timeout can win.
    assert isinstance(info.value.__cause__, (redis.ConnectionError, redis.TimeoutError))
    assert "secret-key" not in str(info.value)


def test_password_is_not_in_the_error(refused_url):
    url = refused_url.replace("//", "//:hunter2@")
    failure = pytest.raises(BackendError)
    with RedisBackend.from_url(url, timeout=0.2) as backend, failure as info:
        backend.hit("a", ALGORITHM)
    assert "hunter2" not in str(info.value)


def test_silent_server_times_out_without_a_retry(silent):
    with RedisBackend.from_url(silent.url, timeout=0.2) as backend:
        start = time.monotonic()
        with pytest.raises(BackendError) as info:
            backend.hit("a", ALGORITHM)
        assert time.monotonic() - start < 2
    assert isinstance(info.value.__cause__, redis.TimeoutError)
    # A retry would reconnect, and could count one request twice.
    assert len(silent.connections) == 1


def test_async_silent_server_times_out_without_a_retry(silent):
    async def run():
        async with AsyncRedisBackend.from_url(silent.url, timeout=0.2) as backend:
            with pytest.raises(BackendError):
                await backend.hit("a", ALGORITHM)

    asyncio.run(run())
    assert len(silent.connections) == 1


def test_async_refused_connection(refused_url):
    async def run():
        async with AsyncRedisBackend.from_url(refused_url, timeout=0.2) as backend:
            limiter = AsyncRateLimiter(1, 60, backend=backend)
            with pytest.raises(BackendError):
                await limiter.hit("a")

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        b"-OOM command not allowed when used memory > 'maxmemory'.\r\n",
        b"-READONLY You can't write against a read only replica.\r\n",
        b"-NOAUTH Authentication required.\r\n",
        b"-LOADING Redis is loading the dataset in memory\r\n",
    ],
)
def test_server_errors_raise_backend_error(reply):
    peer = FakePeer(reply)
    try:
        client = redis.Redis.from_url(peer.url, socket_timeout=0.5, protocol=2)
        # The handshake reads the same reply, which is also a failure to report.
        with pytest.raises(BackendError):
            RedisBackend(client).hit("a", ALGORITHM)
        client.close()
    finally:
        peer.close()


@pytest.mark.parametrize("policy, allowed", [("deny", False), ("allow", True)])
def test_limiter_applies_its_policy_only_when_asked(refused_url, policy, allowed):
    with RedisBackend.from_url(refused_url, timeout=0.2) as backend:
        with pytest.raises(BackendError):
            RateLimiter(1, 60, backend=backend).hit("a")
        limiter = RateLimiter(1, 60, backend=backend, on_backend_error=policy)
        result = limiter.hit("a")
    assert (result.allowed, result.degraded) == (allowed, True)


def test_exhausted_pool_fails_instead_of_growing(silent):
    with RedisBackend.from_url(silent.url, timeout=0.2, max_connections=1) as backend:
        held = backend._client.connection_pool.pool.get()
        with pytest.raises(BackendError, match="No connection available"):
            backend.hit("a", ALGORITHM)
        backend._client.connection_pool.pool.put(held)


@pytest.mark.filterwarnings("ignore:this Redis client retries:UserWarning")
def test_close_leaves_a_borrowed_client_open(monkeypatch):
    client = redis.Redis()
    closed = []
    monkeypatch.setattr(
        client.connection_pool, "disconnect", lambda *a, **k: closed.append(1)
    )
    RedisBackend(client).close()
    assert closed == []


@pytest.mark.parametrize("factory", [RedisBackend, AsyncRedisBackend])
@pytest.mark.parametrize(
    "options",
    [
        {"url": "http://localhost"},
        {"timeout": 0},
        {"timeout": None},
        {"timeout": float("inf")},
        {"max_connections": 0},
        {"prefix": ""},
    ],
)
def test_invalid_options(factory, options):
    with pytest.raises(ConfigurationError):
        factory.from_url(**{"url": "redis://localhost", **options})
