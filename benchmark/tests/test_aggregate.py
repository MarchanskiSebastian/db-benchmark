"""Aggregation and hypothesis checks on synthetic runs, no database needed."""

import math

import pandas as pd

from benchmark import aggregate


def runs(times):
    """times: {(engine, size, sid, indexed): [ms, ...]}"""
    rows = [{"engine": e, "dataset_size": s, "scenario_id": sid, "operation": "read" if sid[0] == "R" else "create",
             "indexed": indexed, "run": n + 1, "duration_ms": ms}
            for (e, s, sid, indexed), values in times.items() for n, ms in enumerate(values)]
    return pd.DataFrame(rows)


def test_welch_matches_definition():
    a, b = [10, 11, 12, 13, 14], [5, 5.5, 6, 6.5, 7]
    t, p = aggregate.welch(a, b)
    va, vb = pd.Series(a).var(), pd.Series(b).var()
    assert math.isclose(t, (12 - 6) / math.sqrt(va / 5 + vb / 5))
    assert p < 0.001
    assert all(math.isnan(x) for x in aggregate.welch([1, 1], [1, 1]))


def test_summary_and_verdicts():
    slow, fast = [10, 10.5, 11, 9.5, 10], [1, 1.1, 0.9, 1, 1.05]
    data = {}
    for size, factor in (("S", 1), ("M", 3)):
        for sid in aggregate.READS:
            data[("pg", size, sid, False)] = [v * factor for v in slow]
            data[("pg", size, sid, True)] = fast
        for sid in aggregate.WRITES:
            data[("pg", size, sid, False)] = fast
            data[("pg", size, sid, True)] = fast if sid == "U2" else [v * 2 for v in fast]
    summary = aggregate.summarize(runs(data))
    r2 = summary[(summary["scenario_id"] == "R2") & (summary["dataset_size"] == "S")].iloc[0]
    assert math.isclose(r2["speedup"], sum(slow) / sum(fast))
    assert r2["change"] == "faster" and r2["n_noindex"] == 5
    assert list(summary["dataset_size"].unique()) == ["S", "M"]

    verdicts = aggregate.hypothesis(summary).set_index(["hypothesis", "dataset_size"])["verdict"]
    assert verdicts[("H1 reads faster", "S")] == "supported"
    assert verdicts[("H2 writes slower", "S")] == "partly supported"
    assert verdicts[("H3 read gain grows with size", "S/M")] == "supported"


def test_newest_file_per_phase(tmp_path):
    header = "engine,dataset_size,scenario_id,operation,indexed,run,duration_ms,rows_affected,timestamp\n"
    (tmp_path / "pg_s_noindex_20260101-000000.csv").write_text(header + "pg,S,R1,read,false,1,99,1,x\n")
    (tmp_path / "pg_s_noindex_20260102-000000.csv").write_text(header + "pg,S,R1,read,false,1,1,1,x\n")
    (tmp_path / "pg_s_indexed_20260101-000000.csv").write_text(header + "pg,S,R1,read,true,1,1,1,x\n")
    loaded = aggregate.load_runs(tmp_path)
    assert sorted(loaded["duration_ms"]) == [1, 1]
    assert len(aggregate.load_runs(tmp_path, all_files=True)) == 3
