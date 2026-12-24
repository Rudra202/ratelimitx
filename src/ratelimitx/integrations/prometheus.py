"""Prometheus metrics for a limiter, passed as its ``observer``."""

from __future__ import annotations

try:
    from prometheus_client import REGISTRY, CollectorRegistry, Counter, Histogram
except ImportError as exc:
    raise ImportError(
        "The Prometheus integration needs the 'prometheus' extra: "
        'from the cloned RateLimitX project directory, run: '
        'pip install -e ".[prometheus]"'
    ) from exc

from ratelimitx.exceptions import ConfigurationError
from ratelimitx.types import RateLimitResult

# Decisions take microseconds in memory and milliseconds over a network, which
# the client library's default buckets (5 ms and up) cannot tell apart.
_LATENCY_BUCKETS = (
    0.00001, 0.000025, 0.00005, 0.0001, 0.00025, 0.0005, 0.001,
    0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0,
)  # fmt: skip


class PrometheusObserver:
    """Count decisions and backend errors, and time decisions.

    Metrics, with the default namespace:

    * ``ratelimitx_decisions_total{outcome="allowed"|"rejected"|"degraded"}``
    * ``ratelimitx_backend_errors_total``
    * ``ratelimitx_decision_latency_seconds`` (histogram)

    A decision made by the ``on_backend_error`` policy counts as ``degraded``,
    whether it allowed or rejected the request. With the ``"raise"`` policy no
    decision is made, so only the error is counted. There are deliberately no
    per-client labels.

    Create one observer per registry and namespace, and share it between
    limiters if you want their totals combined.

    Args:
        registry: Where to register; defaults to the global registry.
        namespace: Prefix of every metric name.

    Raises:
        ConfigurationError: If the metrics cannot be registered, for example
            because they already are.
    """

    def __init__(
        self,
        registry: CollectorRegistry | None = None,
        namespace: str = "ratelimitx",
    ) -> None:
        registry = REGISTRY if registry is None else registry
        try:
            decisions = Counter(
                "decisions",
                "Rate-limit decisions.",
                ["outcome"],
                namespace=namespace,
                registry=registry,
            )
            self._errors = Counter(
                "backend_errors",
                "Failures of the rate-limit storage backend.",
                namespace=namespace,
                registry=registry,
            )
            self._latency = Histogram(
                "decision_latency_seconds",
                "Time taken to make a rate-limit decision.",
                namespace=namespace,
                registry=registry,
                buckets=_LATENCY_BUCKETS,
            )
        except ValueError as exc:
            raise ConfigurationError(f"cannot register metrics: {exc}") from exc

        # Creating every series up front makes them report 0 before first use.
        self._allowed = decisions.labels(outcome="allowed")
        self._rejected = decisions.labels(outcome="rejected")
        self._degraded = decisions.labels(outcome="degraded")

    def on_decision(self, result: RateLimitResult, duration: float) -> None:
        """Record one decision and how long it took, in seconds."""
        if result.degraded:
            self._degraded.inc()
        elif result.allowed:
            self._allowed.inc()
        else:
            self._rejected.inc()
        self._latency.observe(duration)

    def on_backend_error(self, error: Exception) -> None:
        """Record one backend failure."""
        self._errors.inc()
