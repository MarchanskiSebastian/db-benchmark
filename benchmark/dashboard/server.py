"""HTTP server for the dashboard: serves static/ and a small JSON API on top of the runner.

GET  /api/scenarios  engines with a scenarios.py and the scenarios of docs/scenarios.md
GET  /api/study      summary and hypothesis verdicts of results/raw (benchmark.aggregate)
GET  /api/status     connects every engine, reports errors and how its DB time is measured
POST /api/run        {"engine", "scenario"}: one setup -> timed run -> cleanup, returns timings

Runs are serialized by a lock, so two browser tabs never time each other's queries.
"""

import copy
import json
import re
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .. import aggregate
from ..runner import (OPERATIONS, ROOT, all_scenarios, available_engines, engine_hooks, load_engine, load_extras,
                      rollback, rows_affected)
from .timing import make_probe

STATIC = Path(__file__).with_name("static")
SCENARIO_ROW = re.compile(r"^\| ([A-Z]\d+) \| ([^|]+) \| ([^|]+) \|")


def scenario_docs():
    """{id: (name, description)} from the scenario tables of docs/scenarios.md."""
    docs = {}
    for line in (ROOT / "docs" / "scenarios.md").read_text(encoding="utf-8").splitlines():
        match = SCENARIO_ROW.match(line)
        if match:
            docs[match[1]] = (match[2].strip(), match[3].strip().replace("`", ""))
    return docs


class Engine:
    def __init__(self, name):
        self.name = name
        self.scenarios = {}
        self.module = self.load = self.raw = self.conn = self.probe = None
        self.hooks = engine_hooks(name)
        self.error = None
        try:
            self.module, self.load = load_engine(name)
            self.scenarios = all_scenarios(self.module, load_extras(name)[0])
        except (Exception, SystemExit) as exc:
            self.error = f"import failed: {type(exc).__name__}: {exc}"

    def ensure_connected(self):
        if self.conn is None:
            self.raw = self.hooks.connect(self.load)
            if callable(getattr(type(self.raw), "verify_connectivity", None)):
                self.raw.verify_connectivity()
            self.probe = make_probe(self.name, self.raw, self.load)
            self.conn = self.probe.wrap(self.raw)

    def disconnect(self):
        for close, target in ((lambda p: p.close(), self.probe), (self.hooks.close, self.raw)):
            if target is not None:
                try:
                    close(target)
                except Exception:
                    pass
        self.raw = self.conn = self.probe = None

    def run_once(self, sid):
        """One setup -> run -> cleanup. Only run() is inside query_ms, as in the CLI runner."""
        scenario = self.scenarios[sid]
        conn, probe = self.conn, self.probe
        params = copy.deepcopy(scenario.params)
        timings = {"setup_ms": 0.0, "query_ms": None, "db_ms": None, "cleanup_ms": 0.0}
        error, rows = None, None

        start = time.perf_counter()
        if scenario.setup:
            try:
                params = scenario.setup(conn, params)
            except Exception as exc:
                rollback(conn, self.hooks.rollback)
                error = f"setup failed: {type(exc).__name__}: {exc}"
        timings["setup_ms"] = (time.perf_counter() - start) * 1000

        if error is None:
            token = probe.begin(conn)
            start = time.perf_counter()
            try:
                rows = rows_affected(scenario.run(conn, params))
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                rollback(conn, self.hooks.rollback)
            timings["query_ms"] = (time.perf_counter() - start) * 1000
            if error is None:
                timings["db_ms"] = probe.end(conn, token)

        start = time.perf_counter()
        if scenario.cleanup:
            try:
                scenario.cleanup(conn, params)
            except Exception as exc:
                rollback(conn, self.hooks.rollback)
                error = error or f"cleanup failed: {type(exc).__name__}: {exc}"
        timings["cleanup_ms"] = (time.perf_counter() - start) * 1000
        return {"ok": error is None, "error": error, "rows": rows, **timings}


class Dashboard:
    def __init__(self):
        self.engines = {name: Engine(name) for name in available_engines()}
        self.docs = scenario_docs()
        self.lock = threading.Lock()

    def scenarios(self):
        ids = sorted({sid for e in self.engines.values() for sid in e.scenarios}, key=aggregate.scenario_key)
        return {
            "engines": [{"name": e.name, "error": e.error} for e in self.engines.values()],
            "scenarios": [{
                "id": sid, "operation": OPERATIONS.get(sid[0], "other"),
                "name": self.docs.get(sid, (self.name_from_engines(sid), ""))[0],
                "description": self.docs.get(sid, ("", ""))[1],
                "engines": [e.name for e in self.engines.values() if sid in e.scenarios],
            } for sid in ids],
        }

    def name_from_engines(self, sid):
        return next(e.scenarios[sid].name for e in self.engines.values() if sid in e.scenarios)

    def status(self):
        report = {}
        with self.lock:
            for engine in self.engines.values():
                if engine.error and not engine.module:
                    report[engine.name] = {"ok": False, "error": engine.error}
                    continue
                try:
                    engine.ensure_connected()
                    report[engine.name] = {"ok": True, "db_time": engine.probe.note}
                except Exception as exc:
                    engine.disconnect()
                    report[engine.name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return report

    def run(self, engine_name, sid):
        engine = self.engines.get(engine_name)
        if engine is None or engine.module is None:
            return 404, {"ok": False, "error": f"unknown engine {engine_name}"}
        if sid not in engine.scenarios:
            return 404, {"ok": False, "error": f"{engine_name} has no scenario {sid}"}
        with self.lock:
            try:
                engine.ensure_connected()
            except Exception as exc:
                engine.disconnect()
                return 503, {"ok": False, "error": f"cannot connect: {type(exc).__name__}: {exc}"}
            try:
                return 200, engine.run_once(sid)
            except Exception as exc:  # e.g. the connection dropped mid-run; reconnect next time
                engine.disconnect()
                return 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    raw_dir = aggregate.RESULTS / "raw"

    def study(self):
        """The index study from results/raw, with the statistics of benchmark.aggregate."""
        runs = aggregate.load_runs(self.raw_dir)
        if runs.empty:
            return {"summary": [], "hypothesis": []}
        summary = aggregate.summarize(runs)
        return {"summary": records(summary), "hypothesis": records(aggregate.hypothesis(summary))}

    def close(self):
        for engine in self.engines.values():
            engine.disconnect()


def records(frame):
    """DataFrame rows as JSON-safe dicts (NaN -> None)."""
    return json.loads(frame.to_json(orient="records"))


class Handler(SimpleHTTPRequestHandler):
    dashboard = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def send_json(self, status, body, server_ms=None, extra_timing=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if server_ms is not None:
            parts = [f"{name};dur={value:.3f}" for name, value in (extra_timing or {}).items() if value is not None]
            self.send_header("Server-Timing", ", ".join(parts + [f"total;dur={server_ms:.3f}"]))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/scenarios":
            return self.send_json(200, self.dashboard.scenarios())
        if self.path == "/api/study":
            return self.send_json(200, self.dashboard.study())
        if self.path == "/api/status":
            return self.send_json(200, self.dashboard.status())
        return super().do_GET()

    def do_POST(self):
        if self.path != "/api/run":
            return self.send_json(404, {"error": "not found"})
        start = time.perf_counter()
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            engine, sid = request["engine"], request["scenario"]
        except (ValueError, KeyError, TypeError):
            return self.send_json(400, {"error": 'expected {"engine": ..., "scenario": ...}'})
        status, body = self.dashboard.run(engine, sid)
        server_ms = (time.perf_counter() - start) * 1000
        body["server_ms"] = server_ms
        self.send_json(status, body, server_ms, {"setup": body.get("setup_ms"), "query": body.get("query_ms"),
                                                 "db": body.get("db_ms"), "cleanup": body.get("cleanup_ms")})


def serve(host="127.0.0.1", port=8000):
    Handler.dashboard = Dashboard()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Dashboard on http://{host}:{port} (engines: {', '.join(Handler.dashboard.engines)}), Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        Handler.dashboard.close()
