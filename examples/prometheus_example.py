"""FastAPI with rate-limit metrics at /metrics.

    pip install -e ".[fastapi,prometheus]" uvicorn
    uvicorn examples.prometheus_example:app --no-proxy-headers
"""

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

from ratelimitx import RateLimiter
from ratelimitx.integrations.fastapi import RateLimitMiddleware
from ratelimitx.integrations.prometheus import PrometheusObserver

registry = CollectorRegistry()
app = FastAPI(title="RateLimitX metrics example")

app.add_middleware(
    RateLimitMiddleware,
    limiter=RateLimiter(5, 60, observer=PrometheusObserver(registry)),
    exclude_paths=["/metrics"],  # scrapes must not use up anyone's quota
)


@app.get("/")
def index() -> dict[str, str]:
    return {"message": "Hello"}


@app.get("/metrics")
def metrics() -> Response:
    # In production, do not expose this to the public.
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
