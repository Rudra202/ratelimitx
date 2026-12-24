"""Fixtures. Each test runs on fakeredis and, if configured, a real server.

Set RATELIMITX_REDIS_URL (for example redis://127.0.0.1:6379/1) to include the
real-server runs. Only keys under a per-test prefix are written and deleted.
"""

import os
import uuid

import fakeredis
import pytest
import redis

URL = os.environ.get("RATELIMITX_REDIS_URL")


class Server:
    """One Redis, real or fake, and the prefix a test owns on it."""

    def __init__(self, url: str | None) -> None:
        self.url = url
        self.prefix = f"rlx-test-{uuid.uuid4().hex}"
        if url is None:
            self._fake = fakeredis.FakeServer()
            self.client = fakeredis.FakeRedis(server=self._fake)
        else:
            self.client = redis.Redis.from_url(url, socket_timeout=5)

    def async_client(self):
        """A new asyncio client; create it inside the running loop."""
        if self.url is None:
            return fakeredis.FakeAsyncRedis(server=self._fake)
        return redis.asyncio.Redis.from_url(self.url, socket_timeout=5)

    def keys(self) -> list[bytes]:
        return list(self.client.scan_iter(f"{self.prefix}:*"))

    def clean(self) -> None:
        keys = self.keys()
        if keys:
            self.client.delete(*keys)
        self.client.close()


@pytest.fixture
def real_url() -> str:
    if not URL:
        pytest.skip("RATELIMITX_REDIS_URL is not set")
    return URL


@pytest.fixture(params=["fake", pytest.param("real", marks=pytest.mark.redis)])
def server(request):
    url = request.getfixturevalue("real_url") if request.param == "real" else None
    server = Server(url)
    yield server
    server.clean()


@pytest.fixture
def real_server(real_url):
    server = Server(real_url)
    yield server
    server.clean()
