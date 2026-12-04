"""Dashboard API tests against the fake engine of test_runner, no database needed."""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from benchmark.dashboard import server
from benchmark.dashboard.timing import TimedDriver
from benchmark.tests.test_runner import fake  # noqa: F401  (fixture)


@pytest.fixture
def api(fake):  # noqa: F811
    server.Handler.dashboard = server.Dashboard()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(base + path, data=data)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response), response.headers
        except urllib.error.HTTPError as err:
            return err.code, json.load(err), err.headers

    yield call
    httpd.shutdown()
    server.Handler.dashboard.close()


def test_scenarios_use_docs_names(api):
    status, body, _ = api("/api/scenarios")
    assert status == 200
    assert body["engines"] == [{"name": "fake", "error": None}]
    c1 = body["scenarios"][0]
    assert [s["id"] for s in body["scenarios"]] == ["C1", "R1", "U1"]
    assert c1["name"] == "Single insert" and c1["description"] == "Insert one customer."
    assert c1["operation"] == "create" and c1["engines"] == ["fake"]


def test_run_returns_timings(api):
    status, body, headers = api("/api/run", {"engine": "fake", "scenario": "C1"})
    assert status == 200 and body["ok"] and body["rows"] == 1
    assert body["db_ms"] is None
    assert 0 <= body["query_ms"] <= body["server_ms"]
    assert "query;dur=" in headers["Server-Timing"] and "total;dur=" in headers["Server-Timing"]
    conn = server.Handler.dashboard.engines["fake"].conn
    assert conn.calls == ["setup", "run", "cleanup"] and conn.rows == 0


def test_failures(api):
    status, body, _ = api("/api/run", {"engine": "fake", "scenario": "U1"})
    assert status == 200 and not body["ok"] and body["error"] == "ValueError: boom"
    assert api("/api/run", {"engine": "fake", "scenario": "X9"})[0] == 404
    assert api("/api/run", {"engine": "nope", "scenario": "C1"})[0] == 404
    assert api("/api/run", {"scenario": "C1"})[0] == 400


def test_study_reads_saved_runs(api, tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    server.Handler.dashboard.raw_dir = raw
    status, body, _ = api("/api/study")
    assert status == 200 and body == {"summary": [], "hypothesis": []}

    header = "engine,dataset_size,scenario_id,operation,indexed,run,duration_ms,rows_affected,timestamp\n"
    for indexed, times in (("false", (10, 11, 12)), ("true", (1, 1.1, 1.2))):
        rows = "".join(f"fake,S,R2,read,{indexed},{n},{t},5,2026-12-04T00:00:00\n" for n, t in enumerate(times, 1))
        (raw / f"fake_s_{'indexed' if indexed == 'true' else 'noindex'}_20261204-000000.csv").write_text(header + rows)
    body = api("/api/study")[1]
    row, = body["summary"]
    assert row["scenario_id"] == "R2" and row["change"] == "faster" and round(row["speedup"]) == 10
    assert any(h["hypothesis"].startswith("H1") for h in body["hypothesis"])


def test_status(api):
    status, body, _ = api("/api/status")
    assert status == 200 and body["fake"]["ok"]


def test_neo4j_driver_adds_server_times():
    summary = SimpleNamespace(result_available_after=3, result_consumed_after=2)
    inner = SimpleNamespace(execute_query=lambda *a, **k: SimpleNamespace(summary=summary), session=None)
    driver = TimedDriver(inner)
    driver.execute_query("RETURN 1")
    driver.execute_query("RETURN 2")
    assert driver.server_ms == 10 and driver.complete
    driver.session
    assert not driver.complete
