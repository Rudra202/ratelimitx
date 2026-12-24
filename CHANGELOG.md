# Changelog

## 0.2.0 - 2026-12-24

### Added

- Fixed-window, token-bucket and leaky-bucket algorithms (`algorithm=`, `burst=`)
- Redis backend, sync and async (`[redis]` extra)
- `AsyncRateLimiter`
- `on_backend_error` policy, `BackendError` and `RateLimitResult.degraded`
- Observer hook and `PrometheusObserver` (`[prometheus]` extra)
- `MemoryBackend`, and the `Backend`, `AsyncBackend` and `Algorithm` interfaces
- The middleware accepts either limiter and answers `503` when storage fails

### Changed

- A `window` longer than 1e9 seconds now raises `ConfigurationError`
- In-memory storage is capped at 65,536 keys per limit and reclaims idle keys
  incrementally
- Keys must be strings of at most 1024 characters
- `trusted_proxies` rejects ranges that trust everyone
- Backend failure logging is throttled
- `RateLimitResult.reset_after` is described as the time until `remaining` next
  increases; for the default sliding window the value is unchanged

The 0.1.0 API otherwise works as before, with the sliding window as the default.

## 0.1.0

- In-memory sliding-window rate limiter and FastAPI/Starlette middleware
