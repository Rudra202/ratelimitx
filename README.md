# RateLimitX

A lightweight, in-memory, sliding-window rate limiter for Python, with FastAPI/Starlette middleware.

> **Single process only.** Limits are held in memory. They are not shared across
> workers or servers, and they reset on restart. See [Limitations](#limitations).

## Features

- Sliding-window log: never more than `requests` accepted requests in any `window` seconds
- Thread-safe, with idle clients evicted automatically
- No runtime dependencies for the core; FastAPI support is an optional extra
- Pure ASGI middleware (streaming responses are not buffered)
- `429` responses with `Retry-After` and `X-RateLimit-*` headers
- Per-client limits by IP or a custom key function, plus excluded paths
- `X-Forwarded-For` ignored unless you name the proxies you trust
- Fully type-annotated; injectable clock for deterministic tests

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
pip install -e .          # core only
pip install -e ".[dev]"   # FastAPI, uvicorn and test tools
```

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
| `allowed` | Whether the request was accepted and counted |
| `limit` | Configured maximum |
| `remaining` | Requests still available now |
| `reset_after` | Seconds until the oldest counted request expires |
| `retry_after` | Seconds to wait before retrying (`0` if allowed) |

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

- Trusting a range that clients can connect from (for example `0.0.0.0/0`) lets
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

`RateLimiter(requests, window, *, clock=time.monotonic)`

| Option | Meaning |
|---|---|
| `requests` | Maximum requests per key per window; positive integer |
| `window` | Window length in seconds; positive, finite number |
| `clock` | Monotonic time source, mainly for tests |

`RateLimitMiddleware` (passed through `app.add_middleware`)

| Option | Default | Meaning |
|---|---|---|
| `limiter` | required | The `RateLimiter` holding quota and state |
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

Because the window slides, `Reset` does not mean the whole quota returns then.
Excluded paths get none of these headers.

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
| `ConfigurationError` (also a `ValueError`) | Invalid limiter or middleware settings |
| `RateLimitExceeded` | `RateLimiter.check` rejects a request |
| `TypeError` | A `key_func` returned something other than `str` |

Starlette builds middleware lazily, so with `add_middleware` a
`ConfigurationError` from the middleware appears when the application starts,
not on the `add_middleware` line. Exceptions raised by `key_func` are not caught.

## Limitations

- **In-memory and per process.** With `uvicorn --workers 4`, each worker keeps
  its own count, so a client may get up to four times the limit. The same applies
  across servers or containers.
- State is lost on restart.
- Memory grows with `active clients × requests`. Idle clients are removed by a
  sweep that runs at most once per window, during a request; there is no cap on
  the number of clients. Very large limits or many distinct keys use
  correspondingly more memory.
- One lock guards all keys, and the periodic sweep visits every key while
  holding it. No performance benchmarks have been run.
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

Tests use an injected clock, so they do not wait for real windows to expire.

## Project layout

```text
src/ratelimitx/
  limiter.py                  RateLimiter (validation, public API)
  algorithms/sliding_window.py  Storage and algorithm
  integrations/fastapi.py     ASGI middleware
  exceptions.py, types.py
tests/unit, tests/integration
examples/fastapi_example.py
```

## Future roadmap

Possible later work, none of it implemented:

- Pluggable storage, including Redis for limits shared between processes
- Per-route limits and request costs
- A sliding-window counter or token bucket for lower memory use
- A cap on tracked clients

## License

[MIT](LICENSE)
