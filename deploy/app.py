"""Sample API sharing one quota across instances through Redis."""

import os
import socket

from fastapi import FastAPI, Request

from ratelimitx import AsyncRateLimiter
from ratelimitx.backends.redis import AsyncRedisBackend
from ratelimitx.integrations.fastapi import RateLimitMiddleware

# DEMO ONLY: when set, clients choose their own quota key through this header,
# which lets them evade the limit. The smoke test uses it to isolate scenarios.
KEY_HEADER = os.environ.get("DEMO_KEY_HEADER")

limiter = AsyncRateLimiter(
    requests=int(os.environ.get("LIMIT", "10")),
    window=float(os.environ.get("WINDOW", "60")),
    algorithm=os.environ.get("ALGORITHM", "sliding_window"),
    backend=AsyncRedisBackend.from_url(os.environ["REDIS_URL"]),
    on_backend_error=os.environ.get("ON_BACKEND_ERROR", "raise"),
)


def demo_key(request: Request) -> str:
    return request.headers.get(KEY_HEADER) or request.client.host


app = FastAPI()
app.add_middleware(
    RateLimitMiddleware,
    limiter=limiter,
    exclude_paths=["/health"],
    **({"key_func": demo_key} if KEY_HEADER else {}),
)


@app.get("/")
def index():
    return {"instance": socket.gethostname()}


@app.get("/health")
def health():
    return {"status": "ok"}
