# Migrating from 0.1 to 0.2

Code that uses the 0.1 API keeps working: the default is still an in-memory
sliding window, and the middleware takes the same arguments.

## Upgrade

From your clone of the project (RateLimitX is not on PyPI; the `ratelimitx`
package there is unrelated):

```bash
git pull
pip install -e ".[fastapi]"   # add ,redis or ,prometheus if you want them
```

## What can differ

| Change | What to do |
|---|---|
| A `window` above 1e9 seconds now raises `ConfigurationError` | Use a shorter window |
| `RateLimitResult` has a sixth field, `degraded` (default `False`) | Only matters if you unpack `dataclasses.astuple()` or compare field lists |
| Keys must be `str` of at most 1024 characters (`TypeError` / `ValueError`) | Hash long keys |
| In-memory storage keeps at most 65,536 keys per limit, evicting the least recently used | For more, `backend=MemoryBackend(max_keys=...)` |
| `trusted_proxies` rejects `0.0.0.0/0`, `::/0` and IPv4-mapped forms | List your real proxy addresses |
| `RateLimitMiddleware` answers `503` when storage fails | Only possible with a backend that can fail, such as Redis |

Passing `clock=` together with `backend=` is an error; give the clock to
`MemoryBackend` instead.

## Moving to shared limits

Before:

```python
from ratelimitx import RateLimiter

limiter = RateLimiter(requests=100, window=60)
assert limiter.hit("client-1").allowed
```

After, with Redis:

```python
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

limiter = RateLimiter(
    requests=100,
    window=60,
    backend=RedisBackend.from_url("redis://127.0.0.1:6379/0", prefix="myapp"),
    on_backend_error="raise",  # or "allow" / "deny"
)
```

Things to decide when you switch:

- **Failures.** Redis can be unreachable. See
  [When Redis fails](redis.md#when-redis-fails).
- **Counts start empty.** In-memory state is not copied over.
- **`tracked_clients`** is only available for in-memory storage.

## Optional: other algorithms

`algorithm="fixed_window"`, `"token_bucket"` or `"leaky_bucket"`; see
[Algorithms](algorithms.md). Changing the algorithm starts new counts.
