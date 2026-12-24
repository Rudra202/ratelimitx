"""Regression tests for the Redis findings in docs/security.md. No server needed."""

import pytest
import redis
import redis.asyncio
from redis.backoff import NoBackoff
from redis.retry import Retry

from ratelimitx import ConfigurationError, RateLimiter
from ratelimitx.backends.redis import AsyncRedisBackend, RedisBackend


@pytest.mark.parametrize("backend", [RedisBackend, AsyncRedisBackend])
@pytest.mark.parametrize("separator", ["/", "#", "?"])
def test_url_error_does_not_echo_the_password(backend, separator):
    with pytest.raises(ConfigurationError) as info:
        backend.from_url(f"redis://user:hunter2{separator}rest@localhost")
    assert "hunter2" not in str(info.value)


def test_unknown_url_option_does_not_bypass_the_error_policy():
    try:
        backend = RedisBackend.from_url("redis://127.0.0.1:1?bogus=1")
    except ConfigurationError:
        return  # rejecting it at startup would also fix this
    limiter = RateLimiter(1, 1, backend=backend, on_backend_error="allow")
    assert limiter.hit("a").degraded


@pytest.mark.parametrize(
    "backend, client",
    [(RedisBackend, redis.asyncio.Redis), (AsyncRedisBackend, redis.Redis)],
)
def test_wrong_kind_of_client_is_refused(backend, client):
    with pytest.raises(ConfigurationError):
        backend(client())


def test_retrying_client_is_not_accepted_silently():
    with pytest.warns(UserWarning):
        # Explicit: only newer redis-py releases retry by default.
        RedisBackend(redis.Redis(retry=Retry(NoBackoff(), 3)))


@pytest.mark.parametrize("backend", [RedisBackend, AsyncRedisBackend])
@pytest.mark.parametrize(
    "url",
    [
        # All digits before the delimiter parse as a valid port.
        "redis://:4321/hunter2@localhost",
        "redis://user:4321#hunter2@localhost",
        "rediss://:4321?hunter2@localhost",
        "unix://:4321/hunter2@/run/redis.sock",
    ],
)
def test_split_password_is_refused(backend, url):
    with pytest.raises(ConfigurationError) as info:
        backend.from_url(url)
    assert "hunter2" not in str(info.value) and "4321" not in str(info.value)


@pytest.mark.parametrize("backend", [RedisBackend, AsyncRedisBackend])
@pytest.mark.parametrize(
    "query",
    [
        "retry=3",
        "retry_on_timeout=1",
        "socket_type=x",
        "socket_keepalive_options=x",
        "event_dispatcher=x",
        "encoding=bogus",
        "protocol=5",
        "bogus=",
        "timeout=-1",
        "socket_timeout=0",
        "socket_connect_timeout=nan",
        "socket_timeout=inf",
        "db=abc",
    ],
)
def test_unusable_url_option_is_refused_at_startup(backend, query):
    with pytest.raises(ConfigurationError):
        backend.from_url("redis://127.0.0.1:1?" + query)


@pytest.mark.parametrize("backend", [RedisBackend, AsyncRedisBackend])
def test_invalid_tls_option_is_a_configuration_error(backend):
    with pytest.raises(ConfigurationError):
        backend.from_url("rediss://127.0.0.1:1?ssl_cert_reqs=bogus")


@pytest.mark.parametrize("backend", [RedisBackend, AsyncRedisBackend])
@pytest.mark.parametrize(
    "url",
    [
        "redis://user:p%40ss%2F%23%3F@127.0.0.1:1/2",
        "redis://127.0.0.1:1?password=p%40ss&username=u&db=2&client_name=api",
        "redis://127.0.0.1:1?socket_timeout=2&socket_connect_timeout=2&timeout=2",
        "redis://127.0.0.1:1?max_connections=5&health_check_interval=30",
        "redis://127.0.0.1:1?protocol=2&socket_keepalive=1&decode_responses=1",
        "rediss://127.0.0.1:1?ssl_cert_reqs=required&ssl_ca_certs=ca.pem",
        "unix:///run/redis@1/redis.sock?db=1",
        "unix://user:secret@/run/redis.sock",
    ],
)
def test_supported_urls_are_accepted(backend, url):
    backend.from_url(url)  # does not connect


@pytest.mark.parametrize(
    "backend, client",
    [
        (RedisBackend, redis.asyncio.RedisCluster),
        (AsyncRedisBackend, redis.RedisCluster),
    ],
)
def test_wrong_kind_of_cluster_client_is_refused(backend, client):
    # An unconnected instance is enough: only its type is looked at.
    with pytest.raises(ConfigurationError):
        backend(object.__new__(client))


@pytest.mark.parametrize(
    "option", [{"retry_on_timeout": True}, {"retry_on_error": [OSError]}]
)
def test_retry_options_are_not_accepted_silently(option):
    client = redis.Redis(connection_pool=redis.ConnectionPool(**option))
    client.connection_pool.connection_kwargs.pop("retry", None)  # as redis-py 5
    with pytest.warns(UserWarning):
        RedisBackend(client)
