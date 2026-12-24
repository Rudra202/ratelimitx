"""Open Redis findings in docs/security.md, as strict xfails. No server needed."""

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
