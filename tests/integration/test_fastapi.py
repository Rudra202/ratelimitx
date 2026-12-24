import pytest
from fastapi import FastAPI, WebSocket
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from ratelimitx import ConfigurationError, RateLimiter
from ratelimitx.integrations.fastapi import RateLimitMiddleware


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def build_app(clock, requests=2, window=60, **options) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        limiter=RateLimiter(requests=requests, window=window, clock=clock),
        **options,
    )

    @app.get("/")
    def root():
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/stream")
    def stream():
        return StreamingResponse(iter([b"a", b"b"]), media_type="text/plain")

    @app.websocket("/ws")
    async def websocket(ws: WebSocket):
        await ws.accept()
        await ws.send_text("hi")
        await ws.close()

    return app


def client_for(app, host="203.0.113.1", **options) -> TestClient:
    """A test client whose requests appear to come from ``host``.

    Set on the ASGI scope because older TestClient versions have no ``client``
    argument. ``host=None`` simulates a connection without an address.
    """

    async def from_host(scope, receive, send):
        if scope["type"] != "lifespan":
            scope = {**scope, "client": None if host is None else (host, 5000)}
        await app(scope, receive, send)

    return TestClient(from_host, **options)


def limit_headers(response):
    return tuple(
        response.headers[f"x-ratelimit-{name}"]
        for name in ("limit", "remaining", "reset")
    )


def test_successful_requests_carry_headers(clock):
    client = client_for(build_app(clock))
    first = client.get("/")
    assert first.status_code == 200
    assert first.json() == {"ok": True}
    assert limit_headers(first) == ("2", "1", "60")
    assert "retry-after" not in first.headers
    clock.now += 15
    assert limit_headers(client.get("/")) == ("2", "0", "45")


def test_over_limit_returns_429(clock):
    client = client_for(build_app(clock))
    client.get("/")
    client.get("/")
    clock.now += 20
    response = client.get("/")
    assert response.status_code == 429
    assert response.json() == {
        "detail": "Rate limit exceeded. Try again in 40 seconds."
    }
    assert response.headers["retry-after"] == "40"
    assert limit_headers(response) == ("2", "0", "40")


def test_rejected_request_does_not_reach_the_route(clock):
    app = FastAPI()
    calls = []
    app.add_middleware(
        RateLimitMiddleware, limiter=RateLimiter(1, 60, clock=clock)
    )

    @app.get("/")
    def root():
        calls.append(1)

    client = client_for(app)
    client.get("/")
    client.get("/")
    assert len(calls) == 1


def test_retry_after_rounds_up_and_is_sufficient(clock):
    client = client_for(build_app(clock, requests=1, window=10))
    client.get("/")
    clock.now += 9.5
    response = client.get("/")
    assert response.headers["retry-after"] == "1"
    clock.now += int(response.headers["retry-after"])
    assert client.get("/").status_code == 200


def test_multiple_requests_across_windows(clock):
    client = client_for(build_app(clock, window=10))
    statuses = []
    for _ in range(3):
        statuses.append([client.get("/").status_code for _ in range(3)])
        clock.now += 10
    assert statuses == [[200, 200, 429]] * 3


def test_requests_without_an_address_share_one_quota(clock):
    client = client_for(build_app(clock, requests=1), host=None)
    assert client.get("/").status_code == 200
    assert client.get("/").status_code == 429


def test_ipv4_mapped_proxy_address_is_recognised(clock):
    app = build_app(clock, requests=1, trusted_proxies=["10.0.0.0/8"])
    proxy = client_for(app, "::ffff:10.0.0.5")

    def get(forwarded):
        return proxy.get("/", headers={"X-Forwarded-For": forwarded}).status_code

    assert get("198.51.100.1") == 200
    assert get("198.51.100.2") == 200


def test_different_ips_have_separate_limits(clock):
    app = build_app(clock, requests=1)
    first = client_for(app, "203.0.113.1")
    second = client_for(app, "203.0.113.2")
    assert first.get("/").status_code == 200
    assert first.get("/").status_code == 429
    assert second.get("/").status_code == 200


def test_limit_applies_across_routes_and_unknown_paths(clock):
    client = client_for(build_app(clock))
    assert client.get("/").status_code == 200
    assert client.get("/missing").status_code == 404
    assert client.get("/health").status_code == 429


def test_excluded_paths_are_not_limited(clock):
    client = client_for(build_app(clock, requests=1, exclude_paths=["/health"]))
    client.get("/")
    for _ in range(3):
        response = client.get("/health")
        assert response.status_code == 200
        assert "x-ratelimit-limit" not in response.headers
    assert client.get("/").status_code == 429


def test_excluded_paths_match_exactly(clock):
    client = client_for(build_app(clock, requests=1, exclude_paths=["/health"]))
    client.get("/")
    assert client.get("/health/deep").status_code == 429


def test_excluded_paths_work_behind_root_path(clock):
    app = build_app(clock, requests=1, exclude_paths=["/health"])
    client = client_for(app, root_path="/api")
    client.get("/")
    response = client.get("/api/health")
    # Only limiter behaviour is asserted: routing under root_path varies
    # between Starlette versions.
    assert response.status_code != 429
    assert "x-ratelimit-limit" not in response.headers


def test_forwarded_headers_are_ignored_by_default(clock):
    client = client_for(build_app(clock, requests=1))
    client.get("/", headers={"X-Forwarded-For": "198.51.100.1"})
    spoofed = client.get("/", headers={"X-Forwarded-For": "198.51.100.2"})
    assert spoofed.status_code == 429


def test_forwarded_header_from_untrusted_peer_is_ignored(clock):
    app = build_app(clock, requests=1, trusted_proxies=["10.0.0.0/8"])
    client = client_for(app, "203.0.113.1")
    client.get("/", headers={"X-Forwarded-For": "198.51.100.1"})
    spoofed = client.get("/", headers={"X-Forwarded-For": "198.51.100.2"})
    assert spoofed.status_code == 429


def test_trusted_proxy_separates_real_clients(clock):
    app = build_app(clock, requests=1, trusted_proxies=["10.0.0.0/8"])
    proxy = client_for(app, "10.0.0.5")

    def get(forwarded):
        return proxy.get("/", headers={"X-Forwarded-For": forwarded}).status_code

    assert get("198.51.100.1") == 200
    assert get("198.51.100.2") == 200
    assert get("198.51.100.1") == 429


def test_spoofed_left_entries_cannot_evade_the_limit(clock):
    app = build_app(clock, requests=1, trusted_proxies=["10.0.0.0/8"])
    proxy = client_for(app, "10.0.0.5")

    def get(forwarded):
        return proxy.get("/", headers={"X-Forwarded-For": forwarded}).status_code

    assert get("1.1.1.1, 198.51.100.1, 10.0.0.9") == 200
    assert get("2.2.2.2, 198.51.100.1, 10.0.0.9") == 429


def test_multiple_forwarded_header_lines_are_combined(clock):
    app = build_app(clock, requests=1, trusted_proxies=["10.0.0.5"])
    proxy = client_for(app, "10.0.0.5")

    def get(spoof):
        headers = [("X-Forwarded-For", spoof), ("X-Forwarded-For", "198.51.100.1")]
        return proxy.get("/", headers=headers).status_code

    assert get("1.1.1.1") == 200
    assert get("2.2.2.2") == 429


def test_malformed_forwarded_value_falls_back_to_the_proxy(clock):
    app = build_app(clock, requests=1, trusted_proxies=["10.0.0.5"])
    proxy = client_for(app, "10.0.0.5")
    assert proxy.get("/", headers={"X-Forwarded-For": "junk-1"}).status_code == 200
    assert proxy.get("/", headers={"X-Forwarded-For": "junk-2"}).status_code == 429


def test_custom_key_function(clock):
    app = build_app(
        clock, requests=1, key_func=lambda request: request.headers["x-api-key"]
    )
    client = client_for(app)
    assert client.get("/", headers={"X-API-Key": "a"}).status_code == 200
    assert client.get("/", headers={"X-API-Key": "b"}).status_code == 200
    assert client.get("/", headers={"X-API-Key": "a"}).status_code == 429


def test_async_key_function(clock):
    async def key_func(request):
        return "everyone"

    app = build_app(clock, requests=1, key_func=key_func)
    assert client_for(app, "203.0.113.1").get("/").status_code == 200
    assert client_for(app, "203.0.113.2").get("/").status_code == 429


def test_key_function_must_return_a_string(clock):
    client = client_for(build_app(clock, key_func=lambda request: None))
    with pytest.raises(TypeError, match="key_func"):
        client.get("/")


def test_streaming_response_is_preserved(clock):
    response = client_for(build_app(clock)).get("/stream")
    assert response.text == "ab"
    assert response.headers["x-ratelimit-remaining"] == "1"


def test_websockets_pass_through(clock):
    client = client_for(build_app(clock, requests=1))
    client.get("/")
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_text() == "hi"


@pytest.mark.parametrize(
    "options",
    [
        {"limiter": None},
        {"key_func": "ip"},
        {"exclude_paths": "/health"},
        {"exclude_paths": ["health"]},
        {"trusted_proxies": "10.0.0.1"},
        {"trusted_proxies": ["not-an-ip"]},
        {"key_func": str, "trusted_proxies": ["10.0.0.1"]},
    ],
)
def test_invalid_middleware_configuration(options):
    options = {"limiter": RateLimiter(1, 1), **options}
    with pytest.raises(ConfigurationError):
        RateLimitMiddleware(FastAPI(), **options)
