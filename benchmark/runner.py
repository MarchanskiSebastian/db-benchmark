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
OPERATIONS = {"C": "create", "R": "read", "U": "update", "D": "delete", "J": "read"}
# Scenarios whose query plans are captured before and after the index phase.
PLAN_IDS = ["R2", "R3", "R4", "R5", "R6", "U2", "D2", "J1", "J2"]
INDEX_FIELDS = ["engine", "dataset_size", "index", "target", "seconds", "size_bytes", "timestamp"]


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


# Sibling modules every engine folder may have under the same name.
SHARED_NAMES = ("load", "semistructured")


def import_file(engine, name):
    """Import databases/<engine>/<name>.py, or return None if the engine has no such file.

    The engine folders are not packages and share module names (load, semistructured), so the
    folder goes first on sys.path and those modules imported for another engine are dropped first.
    """
    folder = DATABASES / engine
    path = folder / f"{name}.py"
    if not path.exists():
        return None
    for shared in SHARED_NAMES:
        sys.modules.pop(shared, None)
    sys.path.insert(0, str(folder))
    try:
        spec = importlib.util.spec_from_file_location(f"{engine}_{name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(folder))
    return module


def load_engine(engine):
    """Import databases/<engine>/scenarios.py and return it with its sibling load.py."""
    module = import_file(engine, "scenarios")
    if module is None:
        raise SystemExit(f"databases/{engine}/scenarios.py does not exist (available: {', '.join(available_engines())})")
    return module, sys.modules["load"]


def load_extras(engine):
    """The engine's optional semistructured.py (J scenarios) and indexes.py (index phase)."""
    return import_file(engine, "semistructured"), import_file(engine, "indexes")


def all_scenarios(module, semistructured):
    return {**module.SCENARIOS, **(semistructured.SCENARIOS if semistructured else {})}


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


def output_path(out_dir, engine, size, indexed, kind=""):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return out_dir / f"{kind}{engine}_{size.lower()}_{'indexed' if indexed else 'noindex'}_{stamp}.csv"


def show(path):
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def index_phase(conn, engine, size, indexes, indexed, out_dir, log):
    """Drop the secondary indexes, or build them from scratch and record time and size per index."""
    if not indexed:
        indexes.drop(conn)
        log(f"{engine}: secondary indexes dropped")
        return None
    built = indexes.create(conn)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = output_path(out_dir, engine, size, True, "indexes_")
    stamp = datetime.now().isoformat(timespec="seconds")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, INDEX_FIELDS)
        writer.writeheader()
        for row in built:
            writer.writerow({"engine": engine, "dataset_size": size.upper(), "index": row["name"],
                             "target": row["target"], "seconds": f"{row['seconds']:.4f}",
                             "size_bytes": "" if row["size_bytes"] is None else row["size_bytes"],
                             "timestamp": stamp})
    total = sum(row["seconds"] for row in built)
    size_bytes = sum(row["size_bytes"] or 0 for row in built)
    log(f"{engine}: built {len(built)} indexes in {total:.2f}s, {size_bytes / 2**20:.1f} MiB -> {show(path)}")
    return path


def capture_plans(conn, engine, size, indexed, scenarios, indexes, ids, out_dir, log):
    """Write the plan of each PLAN_IDS scenario to <out_dir>/<engine>_<size>_<phase>/<id>.txt.

    Reads (R, J) are executed with EXPLAIN ANALYZE / executionStats / PROFILE; writes only get
    the estimated plan, so the data is not changed. summary.csv lists which indexes each plan uses.
    """
    folder = out_dir / f"{engine}_{size.lower()}_{'indexed' if indexed else 'noindex'}"
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for sid in [sid for sid in PLAN_IDS if sid in ids]:
        scenario = scenarios[sid]
        params = copy.deepcopy(scenario.params)
        if scenario.setup:
            params = scenario.setup(conn, params)
        try:
            text = indexes.explain(conn, scenario, params, analyze=sid[0] in "RJ")
        finally:
            if scenario.cleanup:
                scenario.cleanup(conn, params)
        (folder / f"{sid}.txt").write_text(text + "\n", encoding="utf-8")
        used = [name for name, marker in indexes.MARKERS.items() if marker in text]
        rows.append({"engine": engine, "dataset_size": size.upper(), "indexed": str(indexed).lower(),
                     "scenario_id": sid, "indexes_used": " ".join(used)})
    with open(folder / "summary.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, ["engine", "dataset_size", "indexed", "scenario_id", "indexes_used"])
        writer.writeheader()
        writer.writerows(rows)
    log(f"{engine}: {len(rows)} plans -> {show(folder)}")
    return folder


def prime(engine, ids=None, rounds=3, log=print):
    """Untimed rounds over every scenario before the first phase.

    Caches and Neo4j's JIT warm up during the first minutes of a run; without this the phase that
    runs first (no indexes) would pay for it and look slower than it is.
    """
    module, load = load_engine(engine)
    semistructured, _ = load_extras(engine)
    scenarios = all_scenarios(module, semistructured)
    hooks = engine_hooks(engine)
    conn = hooks.connect(load)
    try:
        if semistructured:
            semistructured.prepare(conn)
        for sid in ids or scenarios:
            for _ in run_scenario(conn, scenarios[sid], rounds, 0, hooks.rollback):
                pass
    finally:
        hooks.close(conn)
    log(f"{engine}: primed with {rounds} untimed rounds of every scenario")


def benchmark(engine, size, ids=None, runs=5, indexed=False, out_dir=ROOT / "results" / "raw", check=False,
              warmup=1, log=print, index_change=True, plans=False):
    """Run the scenarios of one engine and write results/raw/<engine>_<size>_<phase>_<time>.csv.

    With an indexes.py for the engine, the secondary indexes are first dropped (indexed=False) or
    built from scratch (indexed=True, build time and size go to results/indexes/), unless
    index_change is False. plans=True captures query plans to results/plans/ before timing.
    Returns (csv_path, failed scenario ids).
    """
    module, load = load_engine(engine)
    semistructured, indexes = load_extras(engine)
    scenarios = all_scenarios(module, semistructured)
    ids = ids or list(scenarios)
    unknown = [sid for sid in ids if sid not in scenarios]
    if unknown:
        raise SystemExit(f"{engine} has no scenario {', '.join(unknown)}")

    results = out_dir.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    failures = []
    hooks = engine_hooks(engine)
    conn = hooks.connect(load)
    try:
        if semistructured and semistructured.prepare(conn):
            log(f"{engine}: built the semi-structured product_specs data")
        if indexes and index_change:
            index_phase(conn, engine, size, indexes, indexed, results / "indexes", log)
        if indexes and plans:
            capture_plans(conn, engine, size, indexed, scenarios, indexes, ids, results / "plans", log)
        path = output_path(out_dir, engine, size, indexed)
        before = module.fingerprint(conn) if check else None
        phase = "indexed" if indexed else "no indexes"
        log(f"{engine} {size.upper()} ({phase}), {warmup} warm-up + {runs} runs -> {show(path)}")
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
