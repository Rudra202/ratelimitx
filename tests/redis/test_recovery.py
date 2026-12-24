"""Slow links, dropped connections, lost scripts and server restarts.

Latency and outages are simulated by a TCP proxy in front of the real server,
so other users of that server are not disturbed. The restart test needs a
server it may stop: set RATELIMITX_REDIS_SERVER to the command that runs
redis-server, and it starts (and shuts down) its own.
"""

import asyncio
import os
import shlex
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

import pytest
import redis

from ratelimitx import BackendError
from ratelimitx.algorithms import create_algorithm
from ratelimitx.backends.redis import AsyncRedisBackend, RedisBackend

SERVER_COMMAND = os.environ.get("RATELIMITX_REDIS_SERVER")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Proxy:
    """Forwards to Redis; replies can be delayed and connections cut."""

    def __init__(self, url: str) -> None:
        target = urlsplit(url)
        self._target = (target.hostname, target.port or 6379)
        self.delay = 0.0
        self._sockets: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        port = self._listener.getsockname()[1]
        self.url = f"redis://127.0.0.1:{port}{target.path}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            upstream = socket.create_connection(self._target)
            self._sockets += [client, upstream]
            for source, sink, delayed in (
                (client, upstream, False),
                (upstream, client, True),
            ):
                threading.Thread(
                    target=self._pump, args=(source, sink, delayed), daemon=True
                ).start()

    def _pump(self, source: socket.socket, sink: socket.socket, delayed: bool) -> None:
        try:
            while data := source.recv(65536):
                if delayed:
                    time.sleep(self.delay)
                sink.sendall(data)
        except OSError:
            pass

    def cut(self) -> None:
        """Break every open connection."""
        for sock in self._sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        self._sockets.clear()

    def close(self) -> None:
        self._listener.close()
        self.cut()


@pytest.fixture
def proxy(real_server):
    proxy = Proxy(real_server.url)
    yield proxy
    proxy.close()


def limit(requests: int = 3):
    return create_algorithm("sliding_window", requests, 60.0)


@pytest.mark.redis
def test_latency_within_the_timeout_is_tolerated(real_server, proxy):
    with RedisBackend.from_url(
        proxy.url, prefix=real_server.prefix, timeout=2
    ) as backend:
        backend.hit("a", limit())
        proxy.delay = 0.2
        start = time.monotonic()
        assert backend.hit("a", limit()).remaining == 1
        assert time.monotonic() - start >= 0.2


@pytest.mark.redis
def test_latency_over_the_timeout_raises_then_recovers(real_server, proxy):
    with RedisBackend.from_url(
        proxy.url, prefix=real_server.prefix, timeout=0.3
    ) as backend:
        backend.hit("a", limit())
        proxy.delay = 1.0
        with pytest.raises(BackendError) as info:
            backend.hit("a", limit())
        assert isinstance(info.value.__cause__, redis.TimeoutError)
        proxy.delay = 0.0
        # The timed-out script did run, so it counts, and only once.
        assert backend.hit("a", limit()).remaining == 0


@pytest.mark.redis
def test_dropped_connections_recover(real_server, proxy):
    with RedisBackend.from_url(
        proxy.url, prefix=real_server.prefix, timeout=2
    ) as backend:
        backend.hit("a", limit(10))
        proxy.cut()
        # Without retries the first call on a dead connection may fail.
        try:
            backend.hit("a", limit(10))
        except BackendError:
            pass
        assert backend.hit("a", limit(10)).allowed


@pytest.mark.redis
def test_async_timeout_then_recovery(real_server, proxy):
    async def run():
        async with AsyncRedisBackend.from_url(
            proxy.url, prefix=real_server.prefix, timeout=0.3
        ) as backend:
            await backend.hit("a", limit())
            proxy.delay = 1.0
            with pytest.raises(BackendError):
                await backend.hit("a", limit())
            proxy.delay = 0.0
            assert (await backend.hit("a", limit())).remaining == 0

    asyncio.run(run())


class OwnServer:
    """A redis-server started by the test, which it may therefore stop."""

    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"redis://127.0.0.1:{self.port}/0"
        self.process: subprocess.Popen[bytes] | None = None

    def client(self) -> redis.Redis:
        return redis.Redis.from_url(self.url, socket_timeout=2)

    def start(self) -> None:
        options = ["--port", str(self.port), "--bind", "127.0.0.1"]
        self.process = subprocess.Popen(
            [*shlex.split(SERVER_COMMAND), *options, "--appendonly", "no"],
            stdout=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 15
        with self.client() as client:
            while True:
                try:
                    client.ping()
                    return
                except redis.RedisError:
                    assert self.process.poll() is None, "redis-server exited"
                    assert time.monotonic() < deadline, "redis-server did not start"
                    time.sleep(0.05)

    def stop(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        with self.client() as client:
            client.shutdown(nosave=True)
        self.process.wait(timeout=15)


@pytest.fixture
def own_server():
    if not SERVER_COMMAND:
        pytest.skip("RATELIMITX_REDIS_SERVER is not set")
    server = OwnServer()
    server.start()
    yield server
    server.stop()


@pytest.mark.redis
def test_script_flush_and_restart_recover(own_server):
    with RedisBackend.from_url(own_server.url, timeout=2) as backend:
        assert backend.hit("a", limit()).remaining == 2
        with own_server.client() as admin:
            admin.script_flush()
        assert backend.hit("a", limit()).remaining == 1

        own_server.stop()
        with pytest.raises(BackendError):
            backend.hit("a", limit())

        own_server.start()
        # The same backend works again. Without persistence, counts are gone.
        try:
            result = backend.hit("a", limit())
        except BackendError:  # a stale pooled connection fails once
            result = backend.hit("a", limit())
        assert result.remaining == 2
