"""Runner tests against a fake engine, no database needed."""

import csv
from collections import namedtuple

import pytest

from benchmark import runner
from benchmark.__main__ import main

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))

LOAD = '''
class Conn:
    def __init__(self):
        self.calls, self.rows, self.closed, self.rollbacks = [], 0, False, 0
    def close(self):
        self.closed = True
    def rollback(self):
        self.rollbacks += 1

LAST = []

def connect():
    LAST.append(Conn())
    return LAST[-1]
'''

SCENARIOS = '''
from collections import namedtuple
from load import connect

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))

def setup(conn, p):
    conn.calls.append("setup")
    conn.rows += 1
    p["ids"].append(len(conn.calls))
    return p

def run(conn, p):
    conn.calls.append("run")
    return 1

def cleanup(conn, p):
    conn.calls.append("cleanup")
    conn.rows -= 1

def read(conn, p):
    conn.calls.append("read")
    return [(1,), (2,)]

def broken(conn, p):
    raise ValueError("boom")

def fingerprint(conn):
    return conn.rows

SCENARIOS = {
    "C1": Scenario("Insert", run, setup, cleanup, {"ids": []}),
    "R1": Scenario("Read", read),
    "U1": Scenario("Broken", broken),
}
'''


INDEXES = '''
import time

MARKERS = {"idx_a": "uses idx_a"}
STATE = []

def drop(conn):
    STATE.append("drop")

def create(conn):
    STATE.append("create")
    return [{"name": "idx_a", "target": "t (a)", "seconds": 0.5, "size_bytes": 8192}]

def explain(conn, scenario, params, analyze):
    return f"plan analyze={analyze} uses idx_a"
'''

SEMISTRUCTURED = '''
from collections import namedtuple

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))

def prepare(conn):
    return False

SCENARIOS = {"J1": Scenario("Json", lambda conn, p: [(1,)])}
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    folder = tmp_path / "databases" / "fake"
    folder.mkdir(parents=True)
    (folder / "load.py").write_text(LOAD)
    (folder / "scenarios.py").write_text(SCENARIOS)
    monkeypatch.setattr(runner, "DATABASES", tmp_path / "databases")
    return tmp_path


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_rows_and_order(fake, monkeypatch):
    conns = []
    monkeypatch.setitem(runner.ENGINES, "fake", runner.Engine(lambda load: conns.append(load.connect()) or conns[-1]))
    path, failures = runner.benchmark("fake", "s", ["C1", "R1"], runs=3, warmup=1, out_dir=fake / "out",
                                      check=True, log=lambda *_: None)
    assert failures == []
    rows = read_csv(path)
    assert list(rows[0]) == runner.FIELDS
    assert [(r["scenario_id"], r["run"]) for r in rows] == [("C1", "1"), ("C1", "2"), ("C1", "3"),
                                                            ("R1", "1"), ("R1", "2"), ("R1", "3")]
    assert {r["engine"] for r in rows} == {"fake"}
    assert {r["dataset_size"] for r in rows} == {"S"}
    assert {r["indexed"] for r in rows} == {"false"}
    assert [r["operation"] for r in rows[::3]] == ["create", "read"]
    assert [r["rows_affected"] for r in rows[::3]] == ["1", "2"]
    assert all(float(r["duration_ms"]) >= 0 for r in rows)

    conn, = conns
    # warm-up + 3 runs, each setup -> run -> cleanup; then 4 reads; connection closed.
    assert conn.calls[:12] == ["setup", "run", "cleanup"] * 4
    assert conn.calls[12:] == ["read"] * 4
    assert conn.closed


def test_params_are_fresh_per_run(fake):
    module, _ = runner.load_engine("fake")
    runner.benchmark("fake", "s", ["C1"], runs=3, warmup=0, out_dir=fake / "out", log=lambda *_: None)
    assert module.SCENARIOS["C1"].params == {"ids": []}


def test_failure_is_reported_not_written(fake, monkeypatch):
    undone = []
    monkeypatch.setitem(runner.ENGINES, "fake", runner.Engine(lambda load: load.connect(), rollback=undone.append))
    path, failures = runner.benchmark("fake", "m", ["U1", "R1"], runs=2, warmup=0, indexed=True,
                                      out_dir=fake / "out", log=lambda *_: None)
    assert failures == ["U1"]
    rows = read_csv(path)
    assert [r["scenario_id"] for r in rows] == ["R1", "R1"]
    assert {r["indexed"] for r in rows} == {"true"}
    assert "_m_indexed_" in path.name
    assert len(undone) == 2


def test_cli_exit_code(fake, capsys):
    with pytest.raises(SystemExit) as exit_:
        main(["--engine", "fake", "--size", "S", "--only", "r1", "--out", str(fake / "out")])
    assert exit_.value.code == 0
    with pytest.raises(SystemExit) as exit_:
        main(["--engine", "fake", "--size", "s", "--out", str(fake / "out")])
    assert exit_.value.code == 1
    assert "failed U1" in capsys.readouterr().out


def test_unknown_scenario(fake):
    with pytest.raises(SystemExit, match="no scenario X9"):
        runner.benchmark("fake", "s", ["X9"], out_dir=fake / "out", log=lambda *_: None)


def test_index_phase_and_plans(fake):
    folder = fake / "databases" / "fake"
    (folder / "indexes.py").write_text(INDEXES)
    (folder / "semistructured.py").write_text(SEMISTRUCTURED)
    out = fake / "results" / "raw"
    runner.benchmark("fake", "s", ["R1", "J1"], runs=1, warmup=0, out_dir=out, log=lambda *_: None)
    path, failures = runner.benchmark("fake", "s", ["R1", "J1"], runs=1, warmup=0, indexed=True, out_dir=out,
                                      plans=True, log=lambda *_: None)
    assert failures == []
    assert [r["operation"] for r in read_csv(path)] == ["read", "read"]
    built, = (fake / "results" / "indexes").glob("indexes_fake_s_indexed_*.csv")
    assert read_csv(built)[0]["size_bytes"] == "8192"
    plans = fake / "results" / "plans" / "fake_s_indexed"
    assert (plans / "J1.txt").read_text().startswith("plan analyze=True")
    assert [r["indexes_used"] for r in read_csv(plans / "summary.csv")] == ["idx_a"]
