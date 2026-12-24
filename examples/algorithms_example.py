"""Compare how the algorithms treat the same burst of requests.

    python examples/algorithms_example.py
"""

from ratelimitx import RateLimiter

NOW = 1000.0  # a frozen clock, so the output is the same on every run

for name in ("sliding_window", "fixed_window", "token_bucket", "leaky_bucket"):
    limiter = RateLimiter(requests=5, window=60, algorithm=name, clock=lambda: NOW)
    results = [limiter.hit("client-1") for _ in range(7)]
    accepted = sum(result.allowed for result in results)
    print(
        f"{name:15} accepted {accepted} of 7, "
        f"then retry after {results[-1].retry_after:g}s"
    )
