"""Benchmark RateLimitX and write what was measured, and on what.

    python benchmarks/bench.py                       # in-memory only
    python benchmarks/bench.py --redis-url redis://127.0.0.1:6379/2

Redis keys go under a random ``rlx-bench:`` prefix and expire on their own;
nothing is flushed. Latency and throughput are measured in separate passes, so
that timing each call does not depress the throughput figure.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
import tracemalloc
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import ratelimitx
from ratelimitx import AsyncRateLimiter, RateLimiter
from ratelimitx.algorithms import ALGORITHMS

WINDOW = 60  # long enough that nothing expires or refills much during a run
UNLIMITED = 10_000_000  # a limit no run reaches: measures the accept path
KEY_COUNT = 1000
perf = time.perf_counter_ns


def build(limiter_class, algorithm, path, backend=None):
    """A limiter that always accepts (``path="accept"``) or always rejects."""
    requests = UNLIMITED if path == "accept" else 1
    options = {"algorithm": algorithm}
    if algorithm.endswith("bucket"):
        options["burst"] = requests
    if backend is not None:
        options["backend"] = backend
    # A rejecting bucket must not refill during the run.
    window = WINDOW if path == "accept" else 3600
    return limiter_class(requests, window, **options)


def keys_for(spread, count):
    keys = ["client"] if spread == "one key" else [f"c{i}" for i in range(KEY_COUNT)]
    return [keys[i % len(keys)] for i in range(count)]


def percentile(ordered, q):
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def summarise(rates, latencies_ns):
    ordered = sorted(latencies_ns)
    return {
        "ops_per_s": round(statistics.median(rates)),
        "ops_per_s_min": round(min(rates)),
        "ops_per_s_max": round(max(rates)),
        "p50_us": round(percentile(ordered, 0.50) / 1000, 2),
        "p95_us": round(percentile(ordered, 0.95) / 1000, 2),
        "p99_us": round(percentile(ordered, 0.99) / 1000, 2),
    }


def measure(hit: Callable, keys, threads, repeats, expect_allowed):
    """Run ``repeats`` throughput passes and one latency pass."""

    def run(timed):
        chunks = [keys[i::threads] for i in range(threads)]
        barrier = threading.Barrier(threads + 1)
        samples, wrong = [], []

        def worker(chunk):
            local, bad = [], 0
            barrier.wait()
            for key in chunk:
                if timed:
                    before = perf()
                    result = hit(key)
                    local.append(perf() - before)
                else:
                    result = hit(key)
                bad += result.allowed is not expect_allowed
            samples.extend(local)
            wrong.append(bad)

        workers = [threading.Thread(target=worker, args=(c,)) for c in chunks]
        for thread in workers:
            thread.start()
        barrier.wait()
        started = perf()
        for thread in workers:
            thread.join()
        elapsed = perf() - started
        # A wrong decision (or a crashed thread) would make the numbers lies.
        if len(wrong) != threads or sum(wrong):
            raise RuntimeError(f"unexpected decisions during benchmark: {wrong}")
        return len(keys) / (elapsed / 1e9), samples

    gc.collect()
    rates = [run(timed=False)[0] for _ in range(repeats)]
    return summarise(rates, run(timed=True)[1])


def measure_async(limiter, keys, concurrency, repeats, expect_allowed):
    async def run(timed):
        samples = []

        async def worker(chunk):
            for key in chunk:
                before = perf()
                result = await limiter.hit(key)
                if timed:
                    samples.append(perf() - before)
                if result.allowed is not expect_allowed:
                    raise RuntimeError("unexpected decision during benchmark")

        started = perf()
        await asyncio.gather(*(worker(keys[i::concurrency]) for i in range(concurrency)))
        return len(keys) / ((perf() - started) / 1e9), samples

    async def all_runs():
        rates = [(await run(False))[0] for _ in range(repeats)]
        return summarise(rates, (await run(True))[1])

    return all_runs()


def scenarios(ops, repeats, threads, make_backend=None, make_async_backend=None):
    """Yield one row per scenario for the backend described by the factories."""
    store = "memory" if make_backend is None else "redis"
    for algorithm in sorted(ALGORITHMS):
        for path in ("accept", "reject"):
            for spread in ("one key", f"{KEY_COUNT} keys"):
                for workers in (1, threads):
                    backend = make_backend() if make_backend else None
                    limiter = build(RateLimiter, algorithm, path, backend)
                    keys = keys_for(spread, ops)
                    if path == "reject":
                        for key in set(keys):
                            limiter.hit(key)  # use up the only slot
                    else:
                        for key in keys[: min(ops, 2000)]:
                            limiter.hit(key)  # warm up
                    stats = measure(
                        limiter.hit, keys, workers, repeats, path == "accept"
                    )
                    if backend is not None:
                        backend.close()
                    yield {
                        "backend": store,
                        "api": "sync",
                        "algorithm": algorithm,
                        "path": path,
                        "keys": spread,
                        "concurrency": workers,
                        **stats,
                    }

        async def async_row(algorithm=algorithm):
            backend = make_async_backend() if make_async_backend else None
            limiter = build(AsyncRateLimiter, algorithm, "accept", backend)
            stats = await measure_async(
                limiter, keys_for("one key", ops), threads, repeats, True
            )
            if backend is not None:
                await backend.aclose()
            return stats

        yield {
            "backend": store,
            "api": "async",
            "algorithm": algorithm,
            "path": "accept",
            "keys": "one key",
            "concurrency": threads,
            **asyncio.run(async_row()),
        }


def memory_footprint(keys=1000, limit=100):
    """Python heap used per key once each key has spent its whole limit."""
    rows = []
    for algorithm in sorted(ALGORITHMS):
        options = {"algorithm": algorithm}
        if algorithm.endswith("bucket"):
            options["burst"] = limit
        names = [f"c{i}" for i in range(keys)]
        gc.collect()
        tracemalloc.start()
        before = tracemalloc.get_traced_memory()[0]
        limiter = RateLimiter(limit, 3600, **options)
        for name in names:
            for _ in range(limit):
                limiter.hit(name)
        after = tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        rows.append(
            {
                "algorithm": algorithm,
                "limit": limit,
                "keys": keys,
                "bytes_per_key": round((after - before) / keys),
            }
        )
    return rows


def scale(sizes=(10_000, 100_000, 500_000)):
    """Memory held for many keys, and how long the cleanup sweep stalls a hit."""
    rows = []
    for algorithm in sorted(ALGORITHMS):
        for count in sizes:
            now = [1000.0]
            names = [f"c{i}" for i in range(count)]

            def fill():
                limiter = RateLimiter(5, WINDOW, clock=lambda: now[0], algorithm=algorithm)
                for name in names:
                    limiter.hit(name)
                return limiter

            gc.collect()
            tracemalloc.start()
            limiter = fill()
            used = tracemalloc.get_traced_memory()[0]
            tracemalloc.stop()

            # Timed separately: tracemalloc slows every allocation.
            stalls = {"all idle": [], "none idle": []}
            for _ in range(5):
                for case, advance in (("all idle", 2 * WINDOW), ("none idle", WINDOW)):
                    now[0] = 1000.0
                    limiter = fill()
                    if case == "none idle":
                        now[0] += WINDOW / 2
                        for name in names:
                            limiter.hit(name)  # still live when the sweep runs
                    now[0] = 1000.0 + advance
                    before = perf()
                    limiter.hit("trigger")
                    stalls[case].append((perf() - before) / 1e6)
            rows.append(
                {
                    "algorithm": algorithm,
                    "keys": count,
                    "total_MiB": round(used / 2**20, 1),
                    "bytes_per_key": round(used / count),
                    "sweep_all_idle_ms": round(statistics.median(stalls["all idle"]), 1),
                    "sweep_none_idle_ms": round(statistics.median(stalls["none idle"]), 1),
                }
            )
    return rows


PROCESS_WORKER = """
import sys, time
from ratelimitx import RateLimiter
from ratelimitx.backends.redis import RedisBackend

url, prefix, algorithm, start_at, ops = sys.argv[1:]
extra = {"burst": 10**7} if algorithm.endswith("bucket") else {}
backend = RedisBackend.from_url(url, prefix=prefix, timeout=10)
limiter = RateLimiter(10**7, 60, algorithm=algorithm, backend=backend, **extra)
for _ in range(100):
    limiter.hit("warmup")
time.sleep(max(0, float(start_at) - time.time()))
samples, started = [], time.time()
for _ in range(int(ops)):
    before = time.perf_counter_ns()
    limiter.hit("shared")
    samples.append(time.perf_counter_ns() - before)
print(started, time.time(), *samples)
"""


def contention(url, prefix, ops, processes=(1, 4, 8)):
    """Separate processes hammering one key on one Redis server."""
    rows = []
    for algorithm in sorted(ALGORITHMS):
        for count in processes:
            command = [sys.executable, "-c", PROCESS_WORKER, url,
                       f"{prefix}:mp:{algorithm}:{count}", algorithm,
                       str(time.time() + 3), str(ops)]
            running = [
                subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
                for _ in range(count)
            ]
            starts, ends, samples = [], [], []
            for process in running:
                output = process.communicate(timeout=300)[0].split()
                if process.returncode:
                    raise RuntimeError("benchmark worker failed")
                starts.append(float(output[0]))
                ends.append(float(output[1]))
                samples += map(int, output[2:])
            rate = len(samples) / (max(ends) - min(starts))
            stats = summarise([rate], samples)
            del stats["ops_per_s_min"], stats["ops_per_s_max"]
            rows.append({"algorithm": algorithm, "processes": count,
                         "samples": len(samples), **stats})
    return rows


def ram_gib():
    if sys.platform == "win32":
        import ctypes

        kib = ctypes.c_ulonglong()
        ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib))
        return round(kib.value / 2**20, 1)
    return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)


def cpu_name():
    if sys.platform == "win32":
        import winreg

        path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def git(*args):
    try:
        return subprocess.check_output(
            ["git", *args], text=True, cwd=Path(__file__).parent
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def environment(args):
    return {
        "date_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": git("rev-parse", "--short", "HEAD"),
        "src_modified": bool(git("status", "--porcelain", "--", "../src")),
        "ratelimitx": ratelimitx.__version__,
        "python": f"{platform.python_implementation()} {platform.python_version()}",
        "os": platform.platform(),
        "cpu": cpu_name(),
        "logical_cpus": os.cpu_count(),
        "ram_GiB": ram_gib(),
        "power": args.power_note,
        "latency_samples_per_row": "operations_per_pass (one timed pass)",
        "warmup": "up to 2000 hits before each accept row; reject rows pre-spend every key",
        "operations_per_pass": {"memory": args.ops, "redis": args.redis_ops},
        "throughput_passes": args.repeats,
        "concurrency": args.threads,
    }


def table(rows):
    columns = list(rows[0])
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(str(r[c]) for c in columns) + " |" for r in rows]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--redis-url", default=os.environ.get("RATELIMITX_REDIS_URL"))
    parser.add_argument("--ops", type=int, default=100_000)
    parser.add_argument("--redis-ops", type=int, default=5_000)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--out", type=Path, default=Path("benchmark-results"))
    parser.add_argument("--power-note", default="not recorded")
    parser.add_argument("--skip-memory", action="store_true", help="Redis only")
    args = parser.parse_args()

    report = {"environment": environment(args), "results": []}
    if not args.skip_memory:
        report["results"] += scenarios(args.ops, args.repeats, args.threads)
        report["memory_per_key"] = memory_footprint()
        report["scale"] = scale()

    if args.redis_url:
        import redis

        from ratelimitx.backends.redis import AsyncRedisBackend, RedisBackend

        with redis.Redis.from_url(args.redis_url) as client:
            server = client.info("server")
            client.ping()
            samples = []
            for _ in range(2000):
                before = perf()
                client.ping()
                samples.append(perf() - before)
        report["environment"]["redis_server"] = server["redis_version"]
        report["environment"]["redis_os"] = server.get("os", "unknown")
        report["environment"]["redis_py"] = redis.__version__
        report["environment"]["redis_ping_p50_us"] = round(
            statistics.median(samples) / 1000, 2
        )
        prefix = f"rlx-bench:{uuid.uuid4().hex[:12]}"
        counter = iter(range(10**9))

        def options():
            # A fresh prefix per scenario: no scenario sees another's counts.
            return {"prefix": f"{prefix}:{next(counter)}", "timeout": 5}

        report["results"] += scenarios(
            args.redis_ops,
            args.repeats,
            args.threads,
            lambda: RedisBackend.from_url(args.redis_url, **options()),
            lambda: AsyncRedisBackend.from_url(args.redis_url, **options()),
        )
        report["contention"] = contention(args.redis_url, prefix, args.redis_ops)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    sections = [
        ("Decisions", "results"),
        ("Python heap per key, limit fully used (in-memory)", "memory_per_key"),
        ("Many keys, one hit each (in-memory)", "scale"),
        ("Processes contending for one key (Redis)", "contention"),
    ]
    env = "\n".join(f"- **{k}**: {v}" for k, v in report["environment"].items())
    body = "".join(
        f"\n\n## {title}\n\n{table(report[name])}"
        for title, name in sections
        if report.get(name)
    )
    (args.out / "results.md").write_text(
        f"# Benchmark results\n\n## Environment\n\n{env}{body}\n", encoding="utf-8"
    )
    print((args.out / "results.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
