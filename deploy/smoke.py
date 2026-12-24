"""Black-box checks run from a separate client container (stdlib only)."""

import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

APPS = ["http://app1:8000/", "http://app2:8000/"]
LIMIT = 10
WINDOW = 20


def get(url, key):
    request = urllib.request.Request(url, headers={"X-Demo-Key": key})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.headers, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, error.headers, json.load(error)


def check(name, condition, detail=""):
    print(f"{'PASS' if condition else 'FAIL'}  {name} {detail}")
    if not condition:
        sys.exit(1)


def limits():
    key = uuid.uuid4().hex
    results = [get(APPS[i % 2], key) for i in range(20)]
    statuses = [r[0] for r in results]
    served = {r[2]["instance"] for r in results if r[0] == 200}
    check("two instances share one quota", statuses == [200] * 10 + [429] * 10, statuses)
    check("both instances served requests", len(served) == 2, sorted(served))
    status, headers, body = get(APPS[0], key)
    retry = int(headers["Retry-After"])
    check("429 has Retry-After", status == 429 and 1 <= retry <= 20, f"{retry}s {body}")
    check("remaining is 0", headers["X-RateLimit-Remaining"] == "0")
    time.sleep(retry)
    check("accepted after Retry-After", get(APPS[1], key)[0] == 200)

    key = uuid.uuid4().hex
    started = time.monotonic()
    with ThreadPoolExecutor(50) as pool:
        statuses = list(pool.map(lambda i: get(APPS[i % 2], key)[0], range(400)))
    ok, limited = statuses.count(200), statuses.count(429)
    # A token bucket refills while the requests run; windows must be exact.
    elapsed = time.monotonic() - started
    refill = int(elapsed * LIMIT / WINDOW) if "token_bucket" in sys.argv else 0
    check(
        "400 concurrent requests stay within the limit",
        LIMIT <= ok <= LIMIT + refill and ok + limited == 400,
        f"accepted={ok} rejected={limited} elapsed={elapsed:.2f}s",
    )


def expect(status):
    for url in APPS:
        code, headers, body = get(url, uuid.uuid4().hex)
        check(f"{url} answers {status}", code == status, f"got {code} {body}")


if sys.argv[1] == "limits":
    limits()
else:
    expect(int(sys.argv[1]))
