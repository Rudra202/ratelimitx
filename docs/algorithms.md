# Algorithms

All four answer the same question, "may this key make one request now?", and
return the same `RateLimitResult`. In every one, a rejected request consumes
nothing, so retrying early does not lengthen the wait.

Examples below use `requests=10, window=60`.

## Sliding window (`sliding_window`, default)

Remembers the time of each accepted request for `window` seconds. At most 10
requests are accepted in *any* 60-second span.

- Exact and predictable.
- Memory per key grows with `requests`, so it is the expensive choice for large
  limits or many clients (see [Benchmarks](benchmarks.md)).

## Fixed window (`fixed_window`)

A key's window opens at its first request and lasts 60 seconds. Up to 10
requests are accepted in it; then all quota returns at once, and the next window
opens at the next request.

- Constant memory.
- Up to 20 requests can be accepted in a short span: 9 late in one window plus
  10 as soon as the next opens, after the first request that opened it.
- `reset_after` is the time until the window ends.

## Token bucket (`token_bucket`)

The bucket holds `burst` tokens (default: `requests`), starts full and refills
continuously at `requests / window`, here one token every 6 seconds. Each
request takes one token.

- Allows a burst, then holds callers to the average rate.
- Over any `t` seconds at most `burst + t * requests / window` are accepted, so
  a single window can see nearly `burst + requests`.
- `burst` sets the burst size independently of the rate. It may be larger or
  smaller than `requests`.

## Leaky bucket (`leaky_bucket`)

The bucket starts empty, holds `burst` units (default: **1**) and drains at
`requests / window`. A request that would overflow it is rejected. With the
default, accepted requests are at least 6 seconds apart.

- This is the leaky bucket *as a meter*. It never queues or delays a request.
- With the same capacity it makes exactly the same decisions as the token
  bucket. The practical difference is the default capacity.

## Common points

- `limit` is `requests` for the window algorithms and the capacity for the
  bucket algorithms.
- `remaining` is what would be accepted right now; `reset_after` is when it next
  increases.
- `window` may be at most 1e9 seconds.
- Limiters with different settings never share state, even on one backend.
  Limiters with identical settings on one backend do.
