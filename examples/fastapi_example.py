"""Runnable FastAPI example.

    uvicorn examples.fastapi_example:app --no-proxy-headers

Then request http://127.0.0.1:8000/ six times; the sixth returns 429.
"""

from fastapi import FastAPI

from ratelimitx import RateLimiter
from ratelimitx.integrations.fastapi import RateLimitMiddleware

app = FastAPI(title="RateLimitX example")

app.add_middleware(
    RateLimitMiddleware,
    limiter=RateLimiter(requests=5, window=60),
    exclude_paths=["/health"],
)


@app.get("/")
def index() -> dict[str, str]:
    return {"message": "Hello from a rate-limited endpoint"}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
