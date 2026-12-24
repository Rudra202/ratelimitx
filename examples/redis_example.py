"""FastAPI with limits shared through Redis.

    pip install -e ".[dev]"
    uvicorn examples.redis_example:app --no-proxy-headers --workers 4

Set REDIS_URL if Redis is not on redis://127.0.0.1:6379/0. All workers share one
quota of 5 requests per minute per client. While Redis is unreachable, requests
get 503.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ratelimitx import AsyncRateLimiter
from ratelimitx.backends.redis import AsyncRedisBackend
from ratelimitx.integrations.fastapi import RateLimitMiddleware

backend = AsyncRedisBackend.from_url(
    os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
    prefix="ratelimitx-example",
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    await backend.aclose()


app = FastAPI(title="RateLimitX Redis example", lifespan=lifespan)

app.add_middleware(
    RateLimitMiddleware,
    limiter=AsyncRateLimiter(requests=5, window=60, backend=backend),
    exclude_paths=["/health"],
)


@app.get("/")
def index() -> dict[str, str]:
    return {"message": "Hello from a rate-limited endpoint"}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
