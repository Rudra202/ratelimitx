# Benchmarks

Measured on 2026-12-24 with [`benchmarks/bench.py`](../benchmarks/bench.py) on
**one laptop**, with other development sessions open. Treat them as orders of
magnitude, not as what your deployment will do.

## What they show

- In memory, a decision took a few microseconds (p50 2.7 to 7.9 us, p99 under
  20 us), at roughly 150,000 to 330,000 decisions per second. Runs of the same
  scenario varied by up to about 2x, which is more than the difference between
  algorithms, so **speed is no reason to pick one**.
- Memory is: the sliding window used about 850 bytes per client with one hit and
  4.3 KB with 100 hits; the others stayed under 210 bytes.
- Redis through this setup took about 0.3 ms per decision from one caller (a
  plain `PING` was 0.2 ms, so most of it is the round trip to WSL2). Eight
  processes on one key reached about 11,000 decisions per second in total, with
  p99 about 2.5 ms.
- Threads in one Python process add no throughput in memory. With Redis, 8
  threads reached about 5,000 to 7,000 per second, roughly double one thread.
- With all clients idle, the next request took under 0.3 ms even at 500,000
  keys, because idle keys are reclaimed in small batches.

## Method

- Throughput: median of 5 passes (min and max shown). Latency percentiles: one
  further pass timing every call, including the timer's own overhead.
- Samples per pass: 100,000 in memory, 5,000 with Redis (per process in the
  contention table). Accept rows are warmed up with up to 2,000 hits.
- `accept` uses a limit that is never reached; `reject` a limit already spent.
- Memory is the Python heap as seen by `tracemalloc`, not process size. Redis
  server memory was not measured.
- The many-keys table has the key cap turned off; by default at most 65,536
  keys per limit are kept.
- Redis was 7.0.15 in WSL2 on the same machine, reached over localhost.

## Reproduce

```bash
pip install -e ".[dev]"
python benchmarks/bench.py --redis-url redis://127.0.0.1:6379/2 --power-note "..."
```

The Redis and in-memory results below come from separate runs
(`--skip-memory`, then without a Redis URL). The Redis run predates the later
security fixes.

## In-memory results

### Environment

- **date_utc**: 2026-12-24T08:26:30+00:00
- **commit**: ddb1dd6
- **src_modified**: False
- **ratelimitx**: 0.2.0
- **python**: CPython 3.13.17
- **os**: Windows-11-10.0.26300-SP0
- **cpu**: Intel(R) Core(TM) Ultra 9 185H
- **logical_cpus**: 22
- **ram_GiB**: 32.0
- **power**: laptop on AC, Windows Balanced plan; other development sessions open
- **latency_samples_per_row**: operations_per_pass (one timed pass)
- **warmup**: up to 2000 hits before each accept row; reject rows pre-spend every key
- **operations_per_pass**: {'memory': 100000, 'redis': 5000}
- **throughput_passes**: 5
- **concurrency**: 8

### Decisions

| backend | api | algorithm | path | keys | concurrency | ops_per_s | ops_per_s_min | ops_per_s_max | p50_us | p95_us | p99_us |
|---|---|---|---|---|---|---|---|---|---|---|---|
| memory | sync | fixed_window | accept | one key | 1 | 325484 | 301536 | 348297 | 2.8 | 5.1 | 5.8 |
| memory | sync | fixed_window | accept | one key | 8 | 300034 | 199568 | 309005 | 3.0 | 6.7 | 10.2 |
| memory | sync | fixed_window | accept | 1000 keys | 1 | 229312 | 191462 | 278996 | 4.1 | 4.6 | 5.4 |
| memory | sync | fixed_window | accept | 1000 keys | 8 | 232402 | 216255 | 269636 | 2.8 | 5.9 | 8.1 |
| memory | sync | fixed_window | reject | one key | 1 | 309087 | 268953 | 330749 | 4.5 | 7.8 | 10.4 |
| memory | sync | fixed_window | reject | one key | 8 | 219116 | 187757 | 249087 | 2.8 | 7.9 | 16.8 |
| memory | sync | fixed_window | reject | 1000 keys | 1 | 246874 | 190861 | 303466 | 4.2 | 6.1 | 8.4 |
| memory | sync | fixed_window | reject | 1000 keys | 8 | 248802 | 200529 | 280616 | 2.7 | 5.7 | 8.3 |
| memory | async | fixed_window | accept | one key | 8 | 233415 | 208921 | 287771 | 4.8 | 9.2 | 11.6 |
| memory | sync | leaky_bucket | accept | one key | 1 | 260617 | 245985 | 300609 | 2.9 | 5.9 | 9.2 |
| memory | sync | leaky_bucket | accept | one key | 8 | 184420 | 163998 | 241274 | 3.0 | 6.6 | 11.9 |
| memory | sync | leaky_bucket | accept | 1000 keys | 1 | 216538 | 174632 | 226885 | 4.3 | 6.7 | 11.9 |
| memory | sync | leaky_bucket | accept | 1000 keys | 8 | 171969 | 155085 | 200179 | 3.8 | 7.3 | 19.2 |
| memory | sync | leaky_bucket | reject | one key | 1 | 252240 | 164954 | 287060 | 3.1 | 8.6 | 9.4 |
| memory | sync | leaky_bucket | reject | one key | 8 | 180140 | 150755 | 283853 | 6.3 | 9.6 | 11.4 |
| memory | sync | leaky_bucket | reject | 1000 keys | 1 | 152264 | 138959 | 166353 | 3.2 | 4.3 | 10.1 |
| memory | sync | leaky_bucket | reject | 1000 keys | 8 | 254332 | 202133 | 257300 | 3.2 | 5.7 | 10.9 |
| memory | async | leaky_bucket | accept | one key | 8 | 174414 | 131323 | 248045 | 7.0 | 11.9 | 13.7 |
| memory | sync | sliding_window | accept | one key | 1 | 192039 | 153427 | 292063 | 5.9 | 10.2 | 14.0 |
| memory | sync | sliding_window | accept | one key | 8 | 274246 | 169951 | 300765 | 2.9 | 5.5 | 9.8 |
| memory | sync | sliding_window | accept | 1000 keys | 1 | 251140 | 148538 | 265259 | 6.1 | 10.7 | 13.4 |
| memory | sync | sliding_window | accept | 1000 keys | 8 | 229260 | 208691 | 256875 | 4.3 | 9.0 | 10.3 |
| memory | sync | sliding_window | reject | one key | 1 | 312108 | 213464 | 321144 | 2.8 | 5.5 | 8.5 |
| memory | sync | sliding_window | reject | one key | 8 | 259136 | 230221 | 297976 | 2.8 | 6.7 | 11.8 |
| memory | sync | sliding_window | reject | 1000 keys | 1 | 206926 | 155446 | 310923 | 2.8 | 5.6 | 11.4 |
| memory | sync | sliding_window | reject | 1000 keys | 8 | 268918 | 208786 | 299126 | 2.8 | 9.0 | 11.4 |
| memory | async | sliding_window | accept | one key | 8 | 206019 | 137008 | 225971 | 7.9 | 12.6 | 16.8 |
| memory | sync | token_bucket | accept | one key | 1 | 228182 | 190563 | 252613 | 4.6 | 7.0 | 12.6 |
| memory | sync | token_bucket | accept | one key | 8 | 204103 | 199789 | 271903 | 4.8 | 8.7 | 13.8 |
| memory | sync | token_bucket | accept | 1000 keys | 1 | 184942 | 183363 | 203589 | 3.9 | 7.3 | 12.6 |
| memory | sync | token_bucket | accept | 1000 keys | 8 | 184602 | 161801 | 203804 | 4.1 | 8.1 | 14.5 |
| memory | sync | token_bucket | reject | one key | 1 | 244060 | 216701 | 263846 | 3.4 | 9.1 | 12.4 |
| memory | sync | token_bucket | reject | one key | 8 | 230644 | 194217 | 250038 | 3.4 | 6.5 | 12.7 |
| memory | sync | token_bucket | reject | 1000 keys | 1 | 246979 | 227412 | 250324 | 3.2 | 4.9 | 8.9 |
| memory | sync | token_bucket | reject | 1000 keys | 8 | 213641 | 195822 | 255066 | 3.2 | 9.5 | 18.2 |
| memory | async | token_bucket | accept | one key | 8 | 198617 | 185083 | 228689 | 3.5 | 10.2 | 16.1 |

### Python heap per key, limit fully used (in-memory)

| algorithm | limit | keys | bytes_per_key |
|---|---|---|---|
| fixed_window | 100 | 1000 | 196 |
| leaky_bucket | 100 | 1000 | 184 |
| sliding_window | 100 | 1000 | 4292 |
| token_bucket | 100 | 1000 | 184 |

### Many keys, one hit each (in-memory)

| algorithm | keys | total_MiB | bytes_per_key | first_hit_after_idle_ms |
|---|---|---|---|---|
| fixed_window | 10000 | 1.5 | 154 | 0.051 |
| fixed_window | 100000 | 17.1 | 179 | 0.095 |
| fixed_window | 500000 | 79.9 | 168 | 0.104 |
| leaky_bucket | 10000 | 1.4 | 146 | 0.105 |
| leaky_bucket | 100000 | 16.3 | 171 | 0.115 |
| leaky_bucket | 500000 | 76.1 | 160 | 0.121 |
| sliding_window | 10000 | 8.1 | 850 | 0.057 |
| sliding_window | 100000 | 83.5 | 875 | 0.136 |
| sliding_window | 500000 | 411.8 | 864 | 0.248 |
| token_bucket | 10000 | 1.7 | 178 | 0.061 |
| token_bucket | 100000 | 19.4 | 203 | 0.142 |
| token_bucket | 500000 | 91.3 | 192 | 0.124 |

## Redis results

### Environment

- **date_utc**: 2026-12-24T08:16:39+00:00
- **commit**: 77cd18e
- **src_modified**: False
- **ratelimitx**: 0.2.0
- **python**: CPython 3.13.17
- **os**: Windows-11-10.0.26300-SP0
- **cpu**: Intel(R) Core(TM) Ultra 9 185H
- **logical_cpus**: 22
- **ram_GiB**: 32.0
- **power**: laptop on AC, Windows Balanced plan; Redis 7 in WSL2 on the same machine; other development sessions open
- **latency_samples_per_row**: operations_per_pass (one timed pass)
- **warmup**: up to 2000 hits before each accept row; reject rows pre-spend every key
- **operations_per_pass**: {'memory': 100000, 'redis': 5000}
- **throughput_passes**: 5
- **concurrency**: 8
- **redis_server**: 7.0.15
- **redis_os**: Linux 6.18.58.1-microsoft-standard-WSL2 x86_64
- **redis_py**: 8.2.1
- **redis_ping_p50_us**: 195.5

### Decisions

| backend | api | algorithm | path | keys | concurrency | ops_per_s | ops_per_s_min | ops_per_s_max | p50_us | p95_us | p99_us |
|---|---|---|---|---|---|---|---|---|---|---|---|
| redis | sync | fixed_window | accept | one key | 1 | 3100 | 2428 | 3347 | 335.8 | 571.5 | 740.9 |
| redis | sync | fixed_window | accept | one key | 8 | 6004 | 5625 | 6133 | 1190.2 | 2498.7 | 3207.4 |
| redis | sync | fixed_window | accept | 1000 keys | 1 | 2545 | 2141 | 2802 | 303.1 | 506.6 | 724.0 |
| redis | sync | fixed_window | accept | 1000 keys | 8 | 6329 | 6156 | 6572 | 1135.0 | 2397.9 | 3263.0 |
| redis | sync | fixed_window | reject | one key | 1 | 2857 | 2799 | 3036 | 315.3 | 446.3 | 719.7 |
| redis | sync | fixed_window | reject | one key | 8 | 6422 | 6062 | 7250 | 1173.5 | 2463.8 | 3368.4 |
| redis | sync | fixed_window | reject | 1000 keys | 1 | 2766 | 2571 | 2972 | 334.0 | 568.1 | 752.2 |
| redis | sync | fixed_window | reject | 1000 keys | 8 | 5480 | 4668 | 5779 | 1335.8 | 2795.6 | 3739.7 |
| redis | async | fixed_window | accept | one key | 8 | 5337 | 4814 | 5898 | 1418.6 | 2349.8 | 2652.7 |
| redis | sync | leaky_bucket | accept | one key | 1 | 2828 | 2394 | 3460 | 283.2 | 413.8 | 612.4 |
| redis | sync | leaky_bucket | accept | one key | 8 | 5834 | 5513 | 6164 | 1400.8 | 2949.5 | 3897.9 |
| redis | sync | leaky_bucket | accept | 1000 keys | 1 | 2371 | 2339 | 2940 | 328.6 | 453.5 | 633.3 |
| redis | sync | leaky_bucket | accept | 1000 keys | 8 | 5464 | 4161 | 6994 | 1187.5 | 2447.5 | 3239.8 |
| redis | sync | leaky_bucket | reject | one key | 1 | 2727 | 2409 | 2813 | 343.3 | 520.5 | 664.9 |
| redis | sync | leaky_bucket | reject | one key | 8 | 5529 | 4849 | 6219 | 1147.8 | 2397.0 | 3293.9 |
| redis | sync | leaky_bucket | reject | 1000 keys | 1 | 2983 | 2932 | 3323 | 303.6 | 455.7 | 703.2 |
| redis | sync | leaky_bucket | reject | 1000 keys | 8 | 6882 | 6555 | 6980 | 1075.1 | 2257.8 | 3021.3 |
| redis | async | leaky_bucket | accept | one key | 8 | 5015 | 4761 | 5511 | 1454.4 | 2232.4 | 2510.5 |
| redis | sync | sliding_window | accept | one key | 1 | 3005 | 2825 | 3056 | 309.4 | 424.3 | 635.4 |
| redis | sync | sliding_window | accept | one key | 8 | 7306 | 6686 | 7386 | 962.2 | 2128.4 | 2926.4 |
| redis | sync | sliding_window | accept | 1000 keys | 1 | 2912 | 2682 | 3109 | 312.9 | 391.4 | 607.8 |
| redis | sync | sliding_window | accept | 1000 keys | 8 | 7039 | 6996 | 7176 | 999.3 | 2033.8 | 2684.3 |
| redis | sync | sliding_window | reject | one key | 1 | 3140 | 3027 | 3529 | 290.5 | 366.0 | 480.9 |
| redis | sync | sliding_window | reject | one key | 8 | 7062 | 6989 | 7738 | 1031.0 | 2139.9 | 2738.5 |
| redis | sync | sliding_window | reject | 1000 keys | 1 | 3148 | 2934 | 3202 | 303.8 | 468.4 | 642.1 |
| redis | sync | sliding_window | reject | 1000 keys | 8 | 7162 | 6846 | 7606 | 1015.3 | 2059.7 | 2608.8 |
| redis | async | sliding_window | accept | one key | 8 | 4851 | 4650 | 5439 | 1902.0 | 2192.3 | 2555.7 |
| redis | sync | token_bucket | accept | one key | 1 | 2907 | 2569 | 3509 | 331.1 | 514.2 | 743.1 |
| redis | sync | token_bucket | accept | one key | 8 | 6297 | 5801 | 6346 | 1147.1 | 2303.8 | 3011.4 |
| redis | sync | token_bucket | accept | 1000 keys | 1 | 3203 | 2895 | 3326 | 303.0 | 387.4 | 548.9 |
| redis | sync | token_bucket | accept | 1000 keys | 8 | 6314 | 5897 | 6350 | 1173.4 | 2300.2 | 3021.4 |
| redis | sync | token_bucket | reject | one key | 1 | 3097 | 2562 | 3169 | 305.6 | 545.3 | 796.6 |
| redis | sync | token_bucket | reject | one key | 8 | 6259 | 5866 | 6486 | 1233.6 | 2604.2 | 3495.4 |
| redis | sync | token_bucket | reject | 1000 keys | 1 | 2788 | 2083 | 3007 | 365.4 | 501.1 | 671.5 |
| redis | sync | token_bucket | reject | 1000 keys | 8 | 5050 | 4570 | 5566 | 1323.8 | 2838.0 | 3825.2 |
| redis | async | token_bucket | accept | one key | 8 | 6392 | 5417 | 6766 | 1245.2 | 2201.9 | 2517.9 |

### Processes contending for one key (Redis)

| algorithm | processes | samples | ops_per_s | p50_us | p95_us | p99_us |
|---|---|---|---|---|---|---|
| fixed_window | 1 | 5000 | 2719 | 335.2 | 576.8 | 894.0 |
| fixed_window | 4 | 20000 | 8013 | 469.9 | 672.5 | 1062.2 |
| fixed_window | 8 | 40000 | 11264 | 607.3 | 1311.0 | 2455.4 |
| leaky_bucket | 1 | 5000 | 2919 | 316.3 | 513.4 | 797.3 |
| leaky_bucket | 4 | 20000 | 8628 | 444.2 | 612.0 | 812.8 |
| leaky_bucket | 8 | 40000 | 10935 | 624.0 | 1397.9 | 2427.6 |
| sliding_window | 1 | 5000 | 2544 | 365.1 | 640.1 | 913.1 |
| sliding_window | 4 | 20000 | 7842 | 488.9 | 686.8 | 857.3 |
| sliding_window | 8 | 40000 | 11033 | 626.2 | 1274.2 | 2412.6 |
| token_bucket | 1 | 5000 | 2765 | 339.6 | 513.7 | 684.2 |
| token_bucket | 4 | 20000 | 8513 | 451.0 | 610.2 | 749.5 |
| token_bucket | 8 | 40000 | 11415 | 607.9 | 1216.5 | 2106.0 |
