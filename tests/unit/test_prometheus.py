import importlib
import sys

import pytest
from prometheus_client import CollectorRegistry

from ratelimitx import BackendError, ConfigurationError, RateLimiter
from ratelimitx.backends import Backend
from ratelimitx.integrations.prometheus import PrometheusObserver


class BrokenBackend(Backend):
    def hit(self, key, algorithm):
        raise BackendError("down")


@pytest.fixture
def registry() -> CollectorRegistry:
    return CollectorRegistry()


def decisions(registry, namespace="ratelimitx"):
    return {
        outcome: registry.get_sample_value(
            f"{namespace}_decisions_total", {"outcome": outcome}
        )
        for outcome in ("allowed", "rejected", "degraded")
    }


def errors(registry):
    return registry.get_sample_value("ratelimitx_backend_errors_total")


def timed(registry):
    return registry.get_sample_value("ratelimitx_decision_latency_seconds_count")


def test_series_start_at_zero(registry):
    PrometheusObserver(registry)
    assert decisions(registry) == {"allowed": 0, "rejected": 0, "degraded": 0}
    assert errors(registry) == 0
    assert timed(registry) == 0


def test_counts_allowed_and_rejected(registry):
    limiter = RateLimiter(2, 60, observer=PrometheusObserver(registry))
    for _ in range(5):
        limiter.hit("a")
    assert decisions(registry) == {"allowed": 2, "rejected": 3, "degraded": 0}
    assert timed(registry) == 5


@pytest.mark.parametrize("policy", ["allow", "deny"])
def test_policy_decisions_count_as_degraded(registry, policy):
    limiter = RateLimiter(
        1,
        60,
        backend=BrokenBackend(),
        on_backend_error=policy,
        observer=PrometheusObserver(registry),
    )
    limiter.hit("a")
    assert decisions(registry) == {"allowed": 0, "rejected": 0, "degraded": 1}
    assert errors(registry) == 1


def test_raise_policy_counts_only_the_error(registry):
    limiter = RateLimiter(
        1, 60, backend=BrokenBackend(), observer=PrometheusObserver(registry)
    )
    with pytest.raises(BackendError):
        limiter.hit("a")
    assert errors(registry) == 1
    assert timed(registry) == 0


def test_client_keys_never_become_labels(registry):
    limiter = RateLimiter(1, 60, observer=PrometheusObserver(registry))
    limiter.hit("secret-client")
    for metric in registry.collect():
        for sample in metric.samples:
            assert set(sample.labels) <= {"outcome", "le"}
            assert "secret-client" not in sample.labels.values()


def test_custom_namespace(registry):
    PrometheusObserver(registry, namespace="api")
    assert decisions(registry, "api")["allowed"] == 0


def test_registering_twice_is_a_configuration_error(registry):
    PrometheusObserver(registry)
    with pytest.raises(ConfigurationError):
        PrometheusObserver(registry)


def test_missing_dependency_names_the_extra(monkeypatch):
    name = "ratelimitx.integrations.prometheus"
    monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "prometheus_client", None)
    with pytest.raises(ImportError, match=r"\[prometheus\]"):
        importlib.import_module(name)
