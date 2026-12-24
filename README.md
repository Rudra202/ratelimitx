# RateLimitX

Rate limiting for Python with four algorithms, in-memory or Redis storage, and
FastAPI/Starlette middleware.

> **The default storage is per process.** Without the [Redis backend](#redis),
> limits are not shared across workers or servers, and they reset on restart.

## Features

- [Sliding window](docs/algorithms.md) (default), fixed window, token bucket and
  leaky bucket
- In-memory storage, or Redis to share limits between processes and servers
- Sync (`RateLimiter`) and async (`AsyncRateLimiter`) APIs
- A choice of what happens when storage fails: raise, fail open or fail closed
- No runtime dependencies for the core; FastAPI, Redis and Prometheus support
  are optional extras
- Pure ASGI middleware (streaming responses are not buffered) with `429`,
  `Retry-After` and `X-RateLimit-*` headers
- Per-client limits by IP or a custom key function, plus excluded paths
- `X-Forwarded-For` ignored unless you name the proxies you trust
- Type-annotated; injectable clock for deterministic tests

## Installation

> **PyPI availability notice:** RateLimitX is not published on PyPI. The package
> name `ratelimitx` is already registered to an unrelated project. Running
> `pip install ratelimitx` will install someone else's package, not this project.

Requires Python 3.11+. Clone this repository and install from the project
directory:

```bash
git clone https://github.com/Rudra202/ratelimitx.git
cd ratelimitx
pip install -e ".[fastapi]"
```

Other options, run from the same directory:

```bash
pip install -e .                  # core only
pip install -e ".[redis]"         # Redis backend
pip install -e ".[prometheus]"    # Prometheus metrics
pip install -e ".[dev]"           # everything above, uvicorn and test tools
```

Upgrading from 0.1? See the [migration guide](docs/migration.md).

## Quick start

```python
from ratelimitx import RateLimiter

limiter = RateLimiter(requests=5, window=60)

for attempt in range(1, 7):
    result = limiter.hit("client-1")
    print(attempt, result.allowed, result.remaining)
# Attempts 1-5 are allowed; attempt 6 is rejected.
```

`hit(key)` returns a `RateLimitResult`:

| Field | Meaning |
|---|---|
| `allowed` | Whether the request was accepted |
| `limit` | Most requests a fresh key can make at once (`requests`, or the bucket capacity) |
| `remaining` | Further requests that would be accepted right now |
| `reset_after` | Seconds until `remaining` next increases |
| `retry_after` | Seconds to wait before retrying (`0` if allowed) |
| `degraded` | Storage failed and the [error policy](#when-storage-fails) decided |

If you prefer exceptions, use `check`:

```python
from ratelimitx import RateLimiter, RateLimitExceeded

limiter = RateLimiter(requests=1, window=10)
limiter.check("job")
try:
    limiter.check("job")
except RateLimitExceeded as exc:
    print(f"Retry in {exc.result.retry_after:.1f}s")
```

## Choosing an algorithm

```python
from ratelimitx import RateLimiter

sliding = RateLimiter(100, 60)  # the default
fixed = RateLimiter(100, 60, algorithm="fixed_window")
token = RateLimiter(100, 60, algorithm="token_bucket", burst=20)
leaky = RateLimiter(100, 60, algorithm="leaky_bucket")  # burst defaults to 1
```

| `algorithm` | Accepts | State per key | Use it when |
|---|---|---|---|
| `sliding_window` | at most `requests` in any `window` | up to `requests` timestamps | the limit must be strict |
| `fixed_window` | `requests` per window; up to 2x around a window's end | constant | a simple quota is enough |
| `token_bucket` | a burst of `burst`, then a steady `requests / window` rate | constant | short bursts are fine, the average is what matters |
| `leaky_bucket` | like token bucket, but `burst` defaults to 1 | constant | requests should be spaced out |

See [Algorithms](docs/algorithms.md) for how each behaves.

## Async use

```python
import asyncio

from ratelimitx import AsyncRateLimiter


async def main() -> None:
    limiter = AsyncRateLimiter(requests=2, window=60)
    for _ in range(3):
        print((await limiter.hit("client-1")).allowed)  # True, True, False


asyncio.run(main())
```

`AsyncRateLimiter` takes the same arguments and accepts the in-memory backend or
an async one.

## Redis

To share limits between processes and servers:

```python
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

backend = RedisBackend.from_url("redis://127.0.0.1:6379/0", prefix="myapp")
limiter = RateLimiter(requests=100, window=60, backend=backend)
```

Use `AsyncRateLimiter` with `AsyncRedisBackend` in async code. Configuration,
what is stored and consistency guarantees are in
[Redis backend](docs/redis.md).

## When storage fails

A backend that cannot decide raises `BackendError`. `on_backend_error` chooses
what the limiter does with it:

| `on_backend_error` | Limiter | Middleware |
|---|---|---|
| `"raise"` (default) | raises `BackendError` | `503` |
| `"deny"` | rejects, `degraded=True` | `503` |
| `"allow"` | **accepts without counting**, `degraded=True` | serves the request |

```python
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

limiter = RateLimiter(
    100,
    60,
    backend=RedisBackend.from_url("redis://127.0.0.1:6379/0"),
    on_backend_error="deny",
)
```

`"allow"` removes rate limiting for as long as the backend is failing.

## Metrics

```python
from prometheus_client import CollectorRegistry

from ratelimitx import RateLimiter
from ratelimitx.integrations.prometheus import PrometheusObserver

registry = CollectorRegistry()  # omit to use the global registry
limiter = RateLimiter(100, 60, observer=PrometheusObserver(registry))
```

| Metric | Meaning |
|---|---|
| `ratelimitx_decisions_total{outcome}` | `allowed`, `rejected` or `degraded` |
| `ratelimitx_backend_errors_total` | Storage failures |
| `ratelimitx_decision_latency_seconds` | Histogram of decision time |

Create one observer per registry and namespace and share it between limiters.
With `on_backend_error="raise"` no decision is made on a failure, so only the
error counter moves. There are no per-client labels. See
[`examples/prometheus_example.py`](examples/prometheus_example.py) for serving
the metrics. Any object with `on_decision(result, duration)` and
`on_backend_error(error)` can be an observer; its exceptions are logged and
ignored.

## FastAPI integration

```python
from fastapi import FastAPI

from ratelimitx import RateLimiter
from ratelimitx.integrations.fastapi import RateLimitMiddleware

app = FastAPI()

app.add_middleware(
    RateLimitMiddleware,
    limiter=RateLimiter(requests=10, window=60),
    exclude_paths=["/health"],
)


@app.get("/")
def index():
    return {"ok": True}


@app.get("/health")
def health():
    return {"status": "ok"}
```

A complete example is in [`examples/fastapi_example.py`](examples/fastapi_example.py):

```bash
uvicorn examples.fastapi_example:app --no-proxy-headers
```

`limiter` may be a `RateLimiter` or an `AsyncRateLimiter`. A synchronous limiter
with a non-memory backend is run in a worker thread so it does not block the
event loop.

All non-excluded paths share **one quota per client**, including requests that
end in 404 and CORS `OPTIONS` preflights. WebSocket connections are not limited.

If browsers call your API cross-origin, add `CORSMiddleware` *after*
`RateLimitMiddleware` so that it wraps it and `429` responses carry CORS headers.

### Custom client identification

`key_func` receives the Starlette `Request` and returns a string. It may be
`async`. A synchronous one runs on the event loop, so it must not block.

```python
from fastapi import FastAPI, Request

from ratelimitx import RateLimiter
from ratelimitx.integrations.fastapi import RateLimitMiddleware


def api_key_or_ip(request: Request) -> str:
    api_key = request.headers.get("x-api-key")
    if api_key in {"demo-key-1", "demo-key-2"}:  # replace with real validation
        return f"key:{api_key}"
    host = request.client.host if request.client else "unknown"
    return f"ip:{host}"


app = FastAPI()
app.add_middleware(
    RateLimitMiddleware,
    limiter=RateLimiter(requests=100, window=60),
    key_func=api_key_or_ip,
)
```

**Only key on values you have validated.** If any client-supplied string becomes
a key, a caller can send a new one on each request, which evades the limit and
grows memory.

## Proxies and client IP addresses

By default the key is the IP address of the connected peer (`request.client.host`),
and RateLimitX does not read forwarded headers, because any client can forge them.

Behind a reverse proxy the peer is the proxy, so all users would share one
quota. Name your proxies to fix that:

```python
from fastapi import FastAPI

from ratelimitx import RateLimiter
from ratelimitx.integrations.fastapi import RateLimitMiddleware

app = FastAPI()
app.add_middleware(
    RateLimitMiddleware,
    limiter=RateLimiter(requests=10, window=60),
    trusted_proxies=["10.0.0.0/8"],  # your proxy addresses, nothing broader
)
```

When the peer is trusted, `X-Forwarded-For` is read from right to left, and the
first address that is not a trusted proxy is the client. Entries further left are
ignored. A malformed entry stops the walk.

Security notes:

- Trusting a range that clients can connect from (`0.0.0.0/0` is rejected) lets
  them choose their own key and evade the limit.
- Your proxy must append to or overwrite `X-Forwarded-For`.
- **Your ASGI server may rewrite the client address before RateLimitX sees it.**
  Uvicorn enables `--proxy-headers` by default and believes `X-Forwarded-For`
  from the addresses in `--forwarded-allow-ips` (default `127.0.0.1`). Either
  configure that carefully and leave `trusted_proxies` empty, or run with
  `--no-proxy-headers` and use `trusted_proxies`. Do not rely on both.
- `trusted_proxies` cannot be combined with `key_func`; a custom key function is
  responsible for its own proxy handling.

## Configuration options

`RateLimiter(requests, window, *, ...)` and `AsyncRateLimiter(...)`

| Option | Default | Meaning |
|---|---|---|
| `requests` | required | Requests per window; positive integer |
| `window` | required | Seconds; positive, at most 1e9 |
| `algorithm` | `"sliding_window"` | See [Choosing an algorithm](#choosing-an-algorithm) |
| `burst` | per algorithm | Bucket capacity; bucket algorithms only |
| `backend` | in-memory | Where state is kept |
| `on_backend_error` | `"raise"` | See [When storage fails](#when-storage-fails) |
| `observer` | none | Receives decisions and errors |
| `clock` | `time.monotonic` | For tests; only without `backend` (otherwise pass it to `MemoryBackend`) |

`RateLimitMiddleware` (passed through `app.add_middleware`)

| Option | Default | Meaning |
|---|---|---|
| `limiter` | required | A `RateLimiter` or `AsyncRateLimiter` |
| `key_func` | client IP | `(Request) -> str`, sync or async |
| `exclude_paths` | none | Exact paths to skip, without `root_path`; `/health` does not match `/health/` |
| `trusted_proxies` | none | IPs or CIDR ranges allowed to set `X-Forwarded-For` |

## Response headers

| Header | Sent on | Value |
|---|---|---|
| `X-RateLimit-Limit` | all limited responses | Maximum requests per window |
| `X-RateLimit-Remaining` | all limited responses | Requests available right now |
| `X-RateLimit-Reset` | all limited responses | **Seconds from now** (not a timestamp) until one more slot frees up, rounded up |
| `Retry-After` | `429` only | Seconds to wait, rounded up, at least 1 |

Except with `fixed_window`, `Reset` does not mean the whole quota returns then.
Excluded paths and degraded decisions get none of these headers. A `503` from a
storage failure carries `Retry-After: 1`.

A rejected request receives:

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 42
X-RateLimit-Limit: 10
X-RateLimit-Remaining: 0
X-RateLimit-Reset: 42
Content-Type: application/json

{"detail":"Rate limit exceeded. Try again in 42 seconds."}
```

Rejected requests do not count against the quota, so retrying early does not
lengthen the wait.

## Error handling

| Exception | When |
|---|---|
| `RateLimitError` | Base class |
| `ConfigurationError` (also a `ValueError`) | Invalid limiter, backend or middleware settings |
| `BackendError` | Storage could not make a decision |
| `RateLimitExceeded` | `check` rejects a request |
| `TypeError` | A `key_func` returned something other than `str` |

Starlette builds middleware lazily, so with `add_middleware` a
`ConfigurationError` from the middleware appears when the application starts,
not on the `add_middleware` line. Exceptions raised by `key_func` are not caught.

## Limitations

- **In-memory limits are per process.** With `uvicorn --workers 4`, each worker
  keeps its own count, so a client may get up to four times the limit. Use the
  Redis backend to share them.
- In-memory state is lost on restart. Redis state is only as durable as your
  Redis; see [Consistency](docs/redis.md#consistency).
- In-memory storage keeps at most 65,536 clients per limit. Beyond that the
  least recently used one is forgotten, **which resets its quota**, so someone
  who can create many keys can reset limits. Change the cap with
  `backend=MemoryBackend(max_keys=...)` (`None` removes it).
- Idle clients are reclaimed a few at a time during later requests, not all at
  once. One lock guards an in-memory backend.
- Keys longer than 1024 characters raise `ValueError`. The middleware hashes
  keys longer than 256 characters first.
- See [Security](docs/security.md).
- Redis Cluster, Sentinel and Valkey have not been tested.
- One limit per middleware; no per-route limits or request weighting.
- Clients without an address (for example over a Unix socket) share one quota.
- Each IPv6 address is a separate client, so a caller who controls a whole prefix
  can rotate addresses to get fresh quotas.
- `X-Forwarded-For` entries that include a port are treated as malformed, so
  those requests share the proxy's quota.
- This is not a defence against volumetric denial-of-service attacks.

## Running tests

```bash
pip install -e ".[dev]"
python -m pytest
```

Redis tests use fakeredis by default. Those needing a real server are skipped
unless `RATELIMITX_REDIS_URL` is set:

```bash
RATELIMITX_REDIS_URL=redis://127.0.0.1:6379/1 python -m pytest -m redis
```

Slow load tests are opt-in: `RATELIMITX_LOAD_TESTS=1 python -m pytest tests/load`.

## Benchmarks

```bash
pip install -e ".[dev]"
python benchmarks/bench.py --redis-url redis://127.0.0.1:6379/2
```

Measured results and their conditions are in [Benchmarks](docs/benchmarks.md).

## Project layout

```text
src/ratelimitx/
  limiter.py       RateLimiter, AsyncRateLimiter
  algorithms/      The four algorithms (in-memory form)
  backends/        Memory and Redis storage (Lua scripts for Redis)
  integrations/    FastAPI middleware, Prometheus observer
tests/             unit, integration, redis, security, concurrency, compat, load
benchmarks/, docs/, examples/
```

## Future roadmap

Possible later work, none of it implemented:

- Per-route limits and request costs
- Queueing (shaping) leaky bucket
- Testing against Redis Cluster, Sentinel and Valkey

## License

[MIT](LICENSE)
