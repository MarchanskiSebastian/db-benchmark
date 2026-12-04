"""Load an engine's SCENARIOS and time them, one CSV row per run.

Every run is setup -> timed run -> cleanup (see docs/scenarios.md, "Implementation contract").
Only run() is timed, with time.perf_counter() on the client side.
"""

import copy
import csv
import importlib.util
import statistics
import sys
import time
from collections import namedtuple
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATABASES = ROOT / "databases"

FIELDS = ["engine", "dataset_size", "scenario_id", "operation", "indexed", "run", "duration_ms",
          "rows_affected", "timestamp"]
OPERATIONS = {"C": "create", "R": "read", "U": "update", "D": "delete"}



def sql_rollback(conn):
    # psycopg2 ignores conn.rollback() in autocommit mode, so a scenario's explicit BEGIN would stay open.
    with conn.cursor() as cur:
        cur.execute("ROLLBACK")


# How each engine's scenarios expect their connection, how to close it and how to undo a
# failed run's open transaction. Engines not listed get load.connect() and .close().
Engine = namedtuple("Engine", "connect close rollback", defaults=(lambda c: c.close(), None))
ENGINES = {
    "mysql": Engine(lambda load: load.connect(autocommit=True), rollback=lambda c: c.rollback()),
    "postgres": Engine(lambda load: load.connect(autocommit=True), rollback=sql_rollback),
    "mongodb": Engine(lambda load: load.connect(), close=lambda db: db.client.close()),
    "neo4j": Engine(lambda load: load.connect()),
}


def available_engines():
    return sorted(p.parent.name for p in DATABASES.glob("*/scenarios.py"))


def load_engine(engine):
    """Import databases/<engine>/scenarios.py and its sibling load.py.

    The engine folders are not packages and every one has its own `load` module, so the folder
    goes first on sys.path and a `load` imported for another engine is dropped first.
    """
    folder = DATABASES / engine
    path = folder / "scenarios.py"
    if not path.exists():
        raise SystemExit(f"{path.relative_to(ROOT)} does not exist (available: {', '.join(available_engines())})")
    sys.modules.pop("load", None)
    sys.path.insert(0, str(folder))
    try:
        spec = importlib.util.spec_from_file_location(f"{engine}_scenarios", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        load = sys.modules["load"]
    finally:
        sys.path.remove(str(folder))
    return module, load


def engine_hooks(engine):
    return ENGINES.get(engine, Engine(lambda load: load.connect()))


def rows_affected(result):
    if isinstance(result, int) and not isinstance(result, bool):
        return result
    try:
        return len(result)
    except TypeError:
        return ""


def rollback(conn, undo):
    """Undo a failed run's open transaction, where the engine has one to undo."""
    if undo:
        try:
            undo(conn)
        except Exception:
            pass


def run_scenario(conn, scenario, runs, warmup=0, undo=None):
    """Yield (run, duration_ms, result_or_exception) for each run of one scenario.

    Warm-up runs come first and are yielded with run <= 0, so callers can drop them.
    """
    for run in range(1 - warmup, runs + 1):
        params = copy.deepcopy(scenario.params)
        if scenario.setup:
            try:
                params = scenario.setup(conn, params)
            except Exception as exc:
                rollback(conn, undo)
                if scenario.cleanup:  # a half-done setup may have left temp rows
                    scenario.cleanup(conn, params)
                yield run, 0.0, RuntimeError(f"setup failed: {type(exc).__name__}: {exc}")
                continue
        start = time.perf_counter()
        try:
            result = scenario.run(conn, params)
        except Exception as exc:  # recorded as a failure, the remaining runs still go
            result = exc
            rollback(conn, undo)
        duration = (time.perf_counter() - start) * 1000
        if scenario.cleanup:
            scenario.cleanup(conn, params)
        yield run, duration, result


def output_path(out_dir, engine, size, indexed):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return out_dir / f"{engine}_{size.lower()}_{'indexed' if indexed else 'noindex'}_{stamp}.csv"


def benchmark(engine, size, ids=None, runs=3, indexed=False, out_dir=ROOT / "results" / "raw", check=False,
              warmup=1, log=print):
    """Run the scenarios of one engine and write results/raw/<engine>_<size>_<phase>_<time>.csv.

    Returns (csv_path, failed scenario ids).
    """
    module, load = load_engine(engine)
    scenarios = module.SCENARIOS
    ids = ids or list(scenarios)
    unknown = [sid for sid in ids if sid not in scenarios]
    if unknown:
        raise SystemExit(f"{engine} has no scenario {', '.join(unknown)}")

    out_dir.mkdir(parents=True, exist_ok=True)
    path = output_path(out_dir, engine, size, indexed)
    failures = []
    hooks = engine_hooks(engine)
    conn = hooks.connect(load)
    try:
        before = module.fingerprint(conn) if check else None
        phase = "indexed" if indexed else "no indexes"
        log(f"{engine} {size.upper()} ({phase}), {warmup} warm-up + {runs} runs -> "
            f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, FIELDS)
            writer.writeheader()
            for sid in ids:
                scenario = scenarios[sid]
                times, errors = [], []
                for run, duration, result in run_scenario(conn, scenario, runs, warmup, hooks.rollback):
                    if isinstance(result, Exception):
                        errors.append(f"run {run}: {type(result).__name__}: {result}")
                        continue
                    if run <= 0:
                        continue
                    times.append(duration)
                    writer.writerow({
                        "engine": engine, "dataset_size": size.upper(), "scenario_id": sid,
                        "operation": OPERATIONS[sid[0]], "indexed": str(indexed).lower(), "run": run,
                        "duration_ms": f"{duration:.3f}", "rows_affected": rows_affected(result),
                        "timestamp": datetime.now().isoformat(timespec="seconds"),
                    })
                    f.flush()
                if errors:
                    failures.append(sid)
                runs_ms = " ".join(f"{t:9.1f}" for t in times)
                median = f"median {statistics.median(times):9.1f} ms" if times else ""
                log(f"{'FAIL' if errors else 'OK  '} {sid} {scenario.name:<32} {runs_ms}  {median}")
                for error in errors:
                    log(f"     {error}")
        if check:
            changed = module.fingerprint(conn) != before
            log("State check: " + ("CHANGED, a setup/cleanup pair is not symmetric" if changed else "unchanged"))
            if changed:
                failures.append("state")
    finally:
        hooks.close(conn)
    return path, failures
