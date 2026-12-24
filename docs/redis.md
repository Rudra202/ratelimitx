# Redis backend

Shares limits between processes and servers. Without it, each process counts on
its own.

## Install

From the cloned project directory:

```bash
pip install -e ".[redis]"
```

Needs Redis 5 or newer. Tested against Redis 7.0.15; other server versions,
Valkey, Sentinel and Redis Cluster have not been tested.

## Use

```python
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

backend = RedisBackend.from_url("redis://127.0.0.1:6379/0", prefix="myapp")
limiter = RateLimiter(requests=100, window=60, backend=backend)

result = limiter.hit("client-1")
```

With `asyncio`:

```python
from ratelimitx import AsyncRateLimiter
from ratelimitx.backends.redis import AsyncRedisBackend

backend = AsyncRedisBackend.from_url("redis://127.0.0.1:6379/0", prefix="myapp")
limiter = AsyncRateLimiter(requests=100, window=60, backend=backend)


async def handle() -> None:
    result = await limiter.hit("client-1")
```

Use `AsyncRateLimiter` in async applications. An async backend belongs to the
event loop that first uses it. Close backends at shutdown with `close()` or
`await aclose()`, or use them as context managers.

A complete application is in
[`examples/redis_example.py`](../examples/redis_example.py).

## Configuration

`RedisBackend.from_url(url, *, prefix, timeout, max_connections)`, and the same
for `AsyncRedisBackend`:

| Option | Default | Meaning |
|---|---|---|
| `url` | required | `redis://[[user]:password@]host:port/db`, `rediss://` for TLS, or `unix://` |
| `prefix` | `"ratelimitx"` | Start of every key |
| `timeout` | `0.5` | Seconds allowed for each of: waiting for a free connection, connecting, each socket read or write |
| `max_connections` | `50` | Pool size; further callers wait up to `timeout` |

Options in the URL query string (such as `?socket_timeout=5`) override the
arguments. Only these are accepted: `client_name`, `db`, `decode_responses`,
`health_check_interval`, `max_connections`, `password`, `protocol`,
`socket_connect_timeout`, `socket_keepalive`, `socket_timeout`, `ssl_ca_certs`,
`ssl_ca_path`, `ssl_cert_reqs`, `ssl_certfile`, `ssl_check_hostname`,
`ssl_keyfile`, `ssl_password`, `timeout` and `username`. For anything else, pass
your own client. Percent-encode `@ / ? #` in passwords. `timeout` applies to each step, so a whole call can take longer.
Connections are opened on first use, so an unreachable server does not stop the
application from starting.

### Using your own client

`RedisBackend(client, prefix=...)` accepts an existing `redis.Redis`, and
`AsyncRedisBackend` a `redis.asyncio.Redis`. You then own its settings and must
close it yourself. Give it timeouts, and turn retries off:

```python
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from ratelimitx.backends.redis import RedisBackend

client = redis.Redis(
    socket_timeout=0.5,
    socket_connect_timeout=0.5,
    retry=Retry(NoBackoff(), 0),
)
backend = RedisBackend(client)
```

A request that timed out may still have been counted by the server, so a retry
can count it twice.

## When Redis fails

A connection error, timeout or error reply (out of memory, read-only replica,
authentication) raises `BackendError`. The backend never invents a decision. The
limiter's `on_backend_error` option decides what happens next:

| `on_backend_error` | Result | Middleware response |
|---|---|---|
| `"raise"` (default) | `BackendError` propagates | 503 |
| `"deny"` | rejected, `degraded=True` | 503 |
| `"allow"` | **accepted without being counted**, `degraded=True` | request served |

`"allow"` removes rate limiting for as long as Redis is failing. Choose it only
if serving requests matters more than enforcing the limit.

## What is stored

One key for each limited client: `prefix:algorithm:requests:window:capacity:key`.

| Algorithm | Redis type | Memory per key |
|---|---|---|
| `sliding_window` | sorted set | one entry per accepted request, up to `requests` |
| `fixed_window` | hash | constant |
| `token_bucket`, `leaky_bucket` | hash | constant |

Every key has a TTL and disappears once it no longer affects any decision.

- Limiters with the same prefix, database and settings share counts, which is how
  several instances enforce one limit. Give unrelated applications different
  prefixes.
- Changing `requests`, `window` or `burst` starts new counts. During a rolling
  deployment, old and new instances count separately.
- Keys contain the client key as given. If that is an API key or other secret,
  hash it in your `key_func`.
- Two configurations that the in-memory backend accepts are refused here, with
  `ConfigurationError` on the first hit. One is a bucket that takes more than
  1e9 seconds to refill. The other is a bucket too large to count exactly in
  Lua: `burst * window_us / gcd(requests, window_us)` above 2^53, where
  `window_us` is the window in microseconds. Ordinary rates such as a million
  per day are well within it.

## Consistency

Each decision is a single Lua script, so concurrent requests cannot both take
the last slot, and all timing comes from the Redis server's clock. Decisions
match the in-memory backend. The limit is
only as durable as Redis itself:

- An eviction policy such as `allkeys-lru` can drop live keys under memory
  pressure, which resets those clients. Use `noeviction` (writes then fail with
  `BackendError`) or keep ample memory.
- A restart without persistence, or a failover to a replica that had not yet
  received recent writes, forgets counts.
- If the server's clock jumps forward, limits reset early. A jump backwards
  frees no quota, but clients may wait longer.

## Running the tests

The tests use [fakeredis](https://github.com/cunla/fakeredis-py) by default. To
also run them against a real server, including the multi-process test:

```bash
RATELIMITX_REDIS_URL=redis://127.0.0.1:6379/1 python -m pytest tests/redis
```

In PowerShell, set `$env:RATELIMITX_REDIS_URL` first. Tests write only keys that
start with `rlx-test-` and delete them afterwards.

Latency and dropped-connection tests go through a local proxy, so they do not
disturb the server. The restart and `SCRIPT FLUSH` test needs a server it may
shut down: set `RATELIMITX_REDIS_SERVER` to the command that runs
`redis-server` (for example `redis-server`), and the test starts its own on a
free port. It is skipped otherwise.
