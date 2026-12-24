# Security and reliability review

Reviewed 2026-12-24 on Python 3.13, Windows: `src/` at `82f26a5`, then the
fixes and `backends/redis.py` with its Lua scripts at `143078a`. No Redis server
was available, so Redis behaviour was checked by reading the code and with
`fakeredis`; the 79 tests that need a real server were skipped.

With `trusted_proxies` set correctly, no way was found to bypass a limit by
forging headers. For SEC-01 to 12 the evidence column describes the code before
the fix. Tests are in `tests/security/`; open findings are strict xfails.

## Findings

| ID | Priority | Finding | Evidence | Status |
|---|---|---|---|---|
| SEC-01 | High | No cap on tracked keys (`backends/memory.py`). The default key is the full IP address, so a caller holding an IPv6 prefix gets a fresh quota per address and grows memory: about 877 bytes per key measured (sliding window, one hit). | test | Fixed: LRU cap, 65,536 keys per limit (`max_keys`) |
| SEC-02 | Medium | Keys have no length or type limit (`limiter.py` `hit`). A `key_func` returning a header value lets clients store large strings. | test | Fixed: 1,024-character limit; middleware hashes long keys |
| SEC-03 | Medium | `trusted_proxies=["0.0.0.0/0"]` or `["::/0"]` is accepted silently; every client can then choose its own key with `X-Forwarded-For`. | test | Fixed: prefix length 0 rejected |
| SEC-04 | Medium | The sweep visits every key under the one lock, on the event loop for the in-memory backend. One `hit` after expiry took 6 ms at 10,000 keys, 78 ms at 100,000 and 947 ms at 500,000 (single run, one machine). Worsens SEC-01. | `backends/memory.py`, sweep in `hit` | Fixed: incremental reclaim, at most 128 keys per limit per call |
| SEC-05 | Low | If the clock steps back, sliding-window expiries are stored out of order and `is_idle` reads only the last, so a sweep can drop live hits. The other algorithms clamp. The default `time.monotonic` is unaffected. | test | Fixed: time clamped per key |
| SEC-06 | Low | A NaN clock reading blocks a sliding-window key permanently; other algorithms raise a bare `ValueError`, bypassing the error policy. Custom clocks only. | test (sliding window) | Fixed: non-finite readings ignored |
| SEC-07 | Low | Sliding window rounds the wait to 6 decimals, so a rejection can report `retry_after == 0`. The middleware still sends at least 1. | test | Fixed |
| SEC-08 | Low | An IPv4-mapped network in `trusted_proxies` never matches, because peers are converted to IPv4 first. All users then share the proxy's quota. | test | Fixed: rejected at startup |
| SEC-09 | Low | A group of states is swept only when its own configuration is hit, so an unused limiter on a shared backend keeps its keys. | test | Fixed |
| SEC-10 | Low | `observer` is not validated; a wrong object logs a traceback on every request. | test | Fixed |
| SEC-11 | Low | `MemoryBackend(clock=123)` is accepted and fails at the first request. | test | Fixed |
| SEC-12 | Low | With `on_backend_error="allow"` or `"deny"`, every request in an outage logs a warning. With `"raise"`, the middleware logs a full traceback per request, including the backend's error text. | test (warning); `integrations/fastapi.py` `_log.exception` | Fixed: one log line per 10 s, no backend text |
| SEC-13 | Medium | An unencoded `/`, `#` or `?` in a Redis URL password makes `from_url` raise `invalid Redis URL: Port could not be cast to integer value as '<start of password>'`, putting it in startup logs. The chained `ValueError` repeats it. | test; `backends/redis.py` `from_url` | Fixed |
| SEC-14 | Low | An unknown URL query option is accepted by `from_url`, then raises `TypeError` on every request, bypassing `on_backend_error`. | test | Fixed: rejected by `from_url` |
| SEC-15 | Low | An asyncio client given to `RedisBackend` (or the reverse) is accepted and fails only on use. | test | Fixed |
| SEC-16 | Medium | A client passed to the constructor keeps redis-py's retries (10 by default in 8.2.1). With the server unreachable, one decision using `redis.Redis(port=1)` took 49.6 s, against 1.0 s via `from_url`; in the middleware this ties up worker threads. A retried check can also count twice (not reproduced). The docstring says to disable retries. | test (accepted silently); timing measured once | Fixed: `UserWarning`; `from_url` disables retries |
| SEC-17 | Low | Follow-up to SEC-13: if the text before an unencoded `/`, `#` or `?` in a password was numeric, the URL was accepted and that text and the username were read as port and host, which `BackendError` then quotes. | test | Fixed: such URLs are rejected |
| SEC-18 | Low | Follow-up to SEC-14: known options with bad values (`retry`, `socket_type`, `timeout=-1` and others) still raised on every request, bypassing `on_backend_error`. Needs control of the URL. | test | Fixed: `from_url` accepts a list of options and checks their values |
| SEC-19 | Low | Follow-up to SEC-15 and 16: a cluster client of the wrong kind was accepted, and with redis-py 5 `retry_on_timeout` retried without a warning. | test | Fixed |

SEC-17 to 19 were found on 2026-12-24 while re-reviewing the fixes for SEC-13 to
16, on redis-py 5.0.0 and 8.2.1. Their fixes have no second reviewer.

## Residual risks after the fixes

- A caller with many addresses (for example an IPv6 prefix) still gets a quota
  per address, and can push other keys out of the LRU cap, resetting them.
  Key IPv6 clients by prefix with `key_func`, or filter upstream.
- Redis keys are not capped: they expire with their window. Size Redis memory
  and its eviction policy for your traffic.
- The reviewer re-read the SEC-01 to 12 fixes at `143078a` and found them
  effective. After SEC-04, one call with 500,000 keys inserted and their window
  expired took 0.06 ms (947 ms before).
- An observer that raises still logs a traceback on every request.
- The middleware now logs only the backend error's type, so diagnose Redis
  failures through the observer's `on_backend_error`.
- A plain `redis://` URL sends keys and password unencrypted; use `rediss://`
  across untrusted networks.

## No finding

- **`X-Forwarded-For`:** ignored unless the peer is trusted, read right to
  left, malformed entries stop the walk (`tests/integration/test_fastapi.py`).
  Uvicorn's own `--proxy-headers` can still rewrite the peer first; see README.
- **Redis scripts:** each decision is one atomic script using server time; the
  client key is passed only as `KEYS[1]`, last in the key name, so it cannot
  inject commands or collide with another limit. State expires. Numbers are kept
  within exact range or capped.
- **Redis timeouts via `from_url`:** bounded, with retries off.
- **Failure policy:** defaults to closed (503); `"allow"` must be chosen.
- **Client keys** do not appear in the library's log messages, exceptions or
  metric labels. A Redis
  `BackendError` carries redis-py's text (host and port in the case tried), not
  the client key or password.
- **Thread and async safety** of the in-memory backend: one lock covers clock
  read, sweep and update. No race found (`test_controls.py`, a stress test, not
  a proof).

## Behaviour to be aware of

- WebSocket traffic is not limited.
- Limits are per process.
- Limiters with identical settings on one backend share quota.
- With Redis eviction under memory pressure, an evicted client's quota resets.

## Dependency check

`pip-audit 2.10.1`, `python -m pip_audit --skip-editable --desc off`, exit 0:

```text
No known vulnerabilities found
Name       Skip Reason
---------- -------------------------------
ratelimitx distribution marked as editable
```

Re-run at `143078a` with the same result. This covers only the versions installed then (among them fastapi 0.168.4,
starlette 1.11.2, redis 8.2.1, uvicorn 0.58.0). The minimum versions allowed by
`pyproject.toml` were audited separately on 2026-12-24: the lowest allowed
FastAPI (0.100.1) installs Starlette 0.27.0, which has known advisories. Run
current FastAPI and Starlette releases in deployments.
