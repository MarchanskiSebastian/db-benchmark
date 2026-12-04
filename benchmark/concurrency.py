"""Concurrency mode: read scenarios from N parallel workers, throughput and latency percentiles.

    python -m benchmark concurrency --engine mysql --size s [--indexed] [--workers 1,4,16] [--duration 10]

Each worker is a thread with its own connection that cycles through the read scenarios
(R1-R6, J1, J2; writes would collide on the reserved temp ids) for --duration seconds.
Writes results/concurrency/concurrency_<engine>_<size>_<phase>_<time>.csv, one row per worker
count and scenario: completed operations, operations per second, mean / p50 / p95 / p99 latency.
"""

import argparse
import copy
import csv
import statistics
import threading
import time
from datetime import datetime
from pathlib import Path

from .runner import ROOT, all_scenarios, engine_hooks, index_phase, load_engine, load_extras, output_path, show

FIELDS = ["engine", "dataset_size", "indexed", "workers", "scenario_id", "operations", "errors", "seconds",
          "ops_per_s", "mean_ms", "p50_ms", "p95_ms", "p99_ms", "timestamp"]


def percentile(values, q):
    values = sorted(values)
    if not values:
        return float("nan")
    k = (len(values) - 1) * q
    low, high = int(k), min(int(k) + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (k - low)


def worker(hooks, load, scenarios, ids, offset, deadline, latencies, errors, ready):
    conn = hooks.connect(load)
    try:
        ready.wait()
        i = offset
        while time.perf_counter() < deadline[0]:
            sid = ids[i % len(ids)]
            i += 1
            params = copy.deepcopy(scenarios[sid].params)
            start = time.perf_counter()
            try:
                scenarios[sid].run(conn, params)
            except Exception:
                errors[sid] = errors.get(sid, 0) + 1
                if hooks.rollback:
                    try:
                        hooks.rollback(conn)
                    except Exception:
                        pass
                continue
            latencies.setdefault(sid, []).append((time.perf_counter() - start) * 1000)
    finally:
        hooks.close(conn)


def step(hooks, load, scenarios, ids, workers, duration):
    """Run one worker count; returns ({sid: [ms]}, {sid: errors}, elapsed seconds)."""
    per_worker = [({}, {}) for _ in range(workers)]
    deadline = [float("inf")]
    ready = threading.Barrier(workers + 1)
    threads = [threading.Thread(target=worker, args=(hooks, load, scenarios, ids, n, deadline, *per_worker[n],
                                                      ready)) for n in range(workers)]
    for thread in threads:
        thread.start()
    start = time.perf_counter()
    deadline[0] = start + duration
    ready.wait()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - start
    latencies, errors = {}, {}
    for lat, err in per_worker:
        for sid, values in lat.items():
            latencies.setdefault(sid, []).extend(values)
        for sid, count in err.items():
            errors[sid] = errors.get(sid, 0) + count
    return latencies, errors, elapsed


def run(engine, size, indexed, worker_counts, duration=10, ids=None, out_dir=ROOT / "results" / "concurrency",
        index_change=True, log=print):
    module, load = load_engine(engine)
    semistructured, indexes = load_extras(engine)
    scenarios = all_scenarios(module, semistructured)
    ids = [sid for sid in (ids or scenarios) if sid[0] in "RJ" and sid in scenarios]
    hooks = engine_hooks(engine)
    conn = hooks.connect(load)
    try:
        if semistructured:
            semistructured.prepare(conn)
        if indexes and index_change:
            index_phase(conn, engine, size, indexes, indexed, out_dir.parent / "indexes", log)
        for sid in ids:  # warm the plan caches once
            scenarios[sid].run(conn, copy.deepcopy(scenarios[sid].params))
    finally:
        hooks.close(conn)

    out_dir.mkdir(parents=True, exist_ok=True)
    path = output_path(out_dir, engine, size, indexed, "concurrency_")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, FIELDS)
        writer.writeheader()
        for workers in worker_counts:
            latencies, errors, elapsed = step(hooks, load, scenarios, ids, workers, duration)
            stamp = datetime.now().isoformat(timespec="seconds")
            for sid in ids:
                values = latencies.get(sid, [])
                writer.writerow({
                    "engine": engine, "dataset_size": size.upper(), "indexed": str(indexed).lower(),
                    "workers": workers, "scenario_id": sid, "operations": len(values),
                    "errors": errors.get(sid, 0), "seconds": f"{elapsed:.3f}",
                    "ops_per_s": f"{len(values) / elapsed:.2f}",
                    "mean_ms": f"{statistics.fmean(values):.3f}" if values else "",
                    "p50_ms": f"{percentile(values, 0.5):.3f}", "p95_ms": f"{percentile(values, 0.95):.3f}",
                    "p99_ms": f"{percentile(values, 0.99):.3f}", "timestamp": stamp,
                })
            total = sum(len(v) for v in latencies.values())
            worst = max((percentile(v, 0.95) for v in latencies.values() if v), default=float("nan"))
            failed = sum(errors.values())
            log(f"{engine} {size.upper()} {'indexed' if indexed else 'no index'} {workers:>3} workers: "
                f"{total / elapsed:9.1f} ops/s, worst p95 {worst:8.1f} ms" + (f", {failed} errors" if failed else ""))
    log(f"Wrote {show(path)}")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m benchmark concurrency", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", required=True, help="comma-separated engines")
    parser.add_argument("--size", required=True, type=str.lower, choices=("s", "m", "l", "xl"))
    parser.add_argument("--only", help="comma-separated read scenario ids (default: R1-R6, J1, J2)")
    parser.add_argument("--indexed", action="store_true", help="build the secondary indexes first")
    parser.add_argument("--keep-indexes", action="store_true", help="leave the indexes as they are")
    parser.add_argument("--workers", default="1,4,16", help="comma-separated worker counts (default: 1,4,16)")
    parser.add_argument("--duration", type=float, default=10, help="seconds per worker count (default: 10)")
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "concurrency")
    args = parser.parse_args(argv)
    ids = args.only.upper().split(",") if args.only else None
    for engine in args.engine.lower().split(","):
        run(engine, args.size, args.indexed, [int(n) for n in args.workers.split(",")], args.duration, ids,
            args.out, index_change=not args.keep_indexes)
    return 0
