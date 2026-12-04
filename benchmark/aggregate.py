"""Aggregate results/ into summary tables, the hypothesis check and charts.

    python -m benchmark aggregate [--results results] [--all-files] [--no-charts]

Reads results/raw/*.csv (timings), results/indexes/*.csv (build time and size),
results/plans/*/summary.csv (indexes each plan uses) and results/concurrency/*.csv, and writes:

- results/summary.csv     one row per engine, size and scenario: mean, std, median of both phases,
                          speedup = mean without indexes / mean with indexes, Welch t-test on the
                          times (p_value) and on their logs (p_value_log, which decides "change")
- results/hypothesis.csv  verdict per engine and size for H1 (reads faster), H2 (writes slower),
                          plus H3 (read speedup grows with size) per engine
- results/hypothesis.md   the same as tables, for the report
- results/charts/*.png

Only the newest raw file per engine, size and phase is used unless --all-files is given, so an
aborted or older run does not mix into the numbers. The functions are importable (load_runs,
summarize, hypothesis, welch) so other tools reuse the same statistics.
"""

import argparse
import math
from pathlib import Path

import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"

SIZE_ORDER = ["S", "M", "L", "XL"]
READS = ["R2", "R3", "R4", "R5", "R6"]
WRITES = ["C2", "C5", "U2"]
ALPHA = 0.05


def scenario_key(sid):
    return ("CRUDJ".index(sid[0]) if sid[0] in "CRUDJ" else 9, int(sid[1:]) if sid[1:].isdigit() else 0)


def read_csvs(paths):
    frames = [pd.read_csv(path) for path in paths]
    frames = [frame.assign(source=path.name) for frame, path in zip(frames, paths) if not frame.empty]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def newest(paths):
    """Newest file per <engine>_<size>_<phase> prefix (names end in _YYYYmmdd-HHMMSS.csv)."""
    latest = {}
    for path in sorted(paths):
        latest[path.stem.rsplit("_", 1)[0]] = path
    return sorted(latest.values())


def load_runs(raw_dir=RESULTS / "raw", all_files=False):
    paths = sorted(Path(raw_dir).glob("*.csv"))
    runs = read_csvs(paths if all_files else newest(paths))
    if runs.empty:
        return runs
    runs["indexed"] = runs["indexed"].astype(str).str.lower() == "true"
    runs["dataset_size"] = runs["dataset_size"].astype(str).str.upper()
    return runs


def welch(a, b, log=False):
    """Welch's t-test (unequal variances) of two samples; (t, p), NaN when undefined.

    log=True tests the log of the times: timings are right-skewed and an index changes them by a
    factor, so one slow outlier run no longer hides a large, consistent speedup.
    """
    a, b = list(a), list(b)
    if log:
        if min(a + b, default=0) <= 0:
            return math.nan, math.nan
        a, b = [math.log(v) for v in a], [math.log(v) for v in b]
    if len(a) < 2 or len(b) < 2 or (pd.Series(a).std() == 0 and pd.Series(b).std() == 0):
        return math.nan, math.nan
    result = stats.ttest_ind(a, b, equal_var=False)
    return float(result.statistic), float(result.pvalue)


def change(speedup, p, alpha=ALPHA):
    if pd.isna(p) or p >= alpha:
        return "no significant change"
    return "faster" if speedup > 1 else "slower"


def summarize(runs, plans=None, alpha=ALPHA):
    """One row per engine, size and scenario with the statistics of both phases."""
    rows = []
    for (engine, size, sid), group in runs.groupby(["engine", "dataset_size", "scenario_id"]):
        row = {"engine": engine, "dataset_size": size, "scenario_id": sid, "operation": group["operation"].iloc[0]}
        samples = {}
        for indexed, label in ((False, "noindex"), (True, "indexed")):
            times = group.loc[group["indexed"] == indexed, "duration_ms"]
            samples[label] = times
            row[f"n_{label}"] = len(times)
            row[f"mean_{label}"] = times.mean() if len(times) else math.nan
            row[f"std_{label}"] = times.std() if len(times) > 1 else math.nan
            row[f"median_{label}"] = times.median() if len(times) else math.nan
        row["speedup"] = row["mean_noindex"] / row["mean_indexed"] if row["mean_indexed"] else math.nan
        row["t"], row["p_value"] = welch(samples["noindex"], samples["indexed"])
        row["t_log"], row["p_value_log"] = welch(samples["noindex"], samples["indexed"], log=True)
        row["change"] = change(row["speedup"], row["p_value_log"], alpha)
        rows.append(row)
    summary = pd.DataFrame(rows)
    if summary.empty:
        return summary
    if plans is not None and not plans.empty:
        used = plans[plans["indexed"]].set_index(["engine", "dataset_size", "scenario_id"])["indexes_used"]
        summary["indexes_used"] = [used.get(key, "") for key in
                                   zip(summary["engine"], summary["dataset_size"], summary["scenario_id"])]
        summary["indexes_used"] = summary["indexes_used"].fillna("")
    summary["_size"] = summary["dataset_size"].map(lambda s: SIZE_ORDER.index(s) if s in SIZE_ORDER else 99)
    summary["_sid"] = summary["scenario_id"].map(scenario_key)
    return summary.sort_values(["engine", "_size", "_sid"]).drop(columns=["_size", "_sid"]).reset_index(drop=True)


def geomean(values):
    values = [v for v in values if v and v > 0 and not math.isnan(v)]
    return math.exp(sum(map(math.log, values)) / len(values)) if values else math.nan


def verdict(changes, expected):
    """supported: every scenario changed significantly in the expected direction; partly: some did
    and none went the other way; not supported otherwise."""
    if not changes:
        return "no data"
    hits = sum(c == expected for c in changes)
    opposite = sum(c not in (expected, "no significant change") for c in changes)
    if hits == len(changes):
        return "supported"
    if hits and not opposite:
        return "partly supported"
    return "not supported"


def hypothesis(summary):
    """H1/H2 per engine and size, H3 per engine (needs at least two sizes)."""
    rows = []
    for (engine, size), group in summary.groupby(["engine", "dataset_size"]):
        for name, ids, expected in (("H1 reads faster", READS, "faster"), ("H2 writes slower", WRITES, "slower")):
            part = group[group["scenario_id"].isin(ids)]
            rows.append({"hypothesis": name, "engine": engine, "dataset_size": size,
                         "scenarios": " ".join(f"{s}:{c}" for s, c in zip(part["scenario_id"], part["change"])),
                         "geomean_speedup": geomean(part["speedup"]),
                         "verdict": verdict(list(part["change"]), expected)})
    rows.sort(key=lambda r: (r["hypothesis"], r["engine"], SIZE_ORDER.index(r["dataset_size"])
                             if r["dataset_size"] in SIZE_ORDER else 99))
    for engine, group in summary[summary["scenario_id"].isin(READS)].groupby("engine"):
        by_size = {size: geomean(g["speedup"]) for size, g in group.groupby("dataset_size")}
        sizes = [s for s in SIZE_ORDER if s in by_size]
        gains = [by_size[s] for s in sizes]
        if len(sizes) < 2:
            result = "needs two or more sizes"
        elif all(b > a for a, b in zip(gains, gains[1:])):
            result = "supported"
        elif gains[-1] > gains[0]:
            result = "partly supported"
        else:
            result = "not supported"
        rows.append({"hypothesis": "H3 read gain grows with size", "engine": engine, "dataset_size": "/".join(sizes),
                     "scenarios": " ".join(f"{s}:{g:.2f}x" for s, g in zip(sizes, gains)),
                     "geomean_speedup": gains[-1] if gains else math.nan, "verdict": result})
    return pd.DataFrame(rows)


def load_plans(plans_dir=RESULTS / "plans"):
    plans = read_csvs(sorted(Path(plans_dir).glob("*/summary.csv")))
    if not plans.empty:
        plans["indexed"] = plans["indexed"].astype(str).str.lower() == "true"
        plans["indexes_used"] = plans["indexes_used"].fillna("")
    return plans


def load_indexes(index_dir=RESULTS / "indexes"):
    return read_csvs(newest(sorted(Path(index_dir).glob("*.csv"))))


def load_concurrency(concurrency_dir=RESULTS / "concurrency"):
    return read_csvs(newest(sorted(Path(concurrency_dir).glob("*.csv"))))


def markdown_table(frame, floats="{:.3g}"):
    def cell(value):
        if isinstance(value, float):
            return "" if math.isnan(value) else floats.format(value)
        return str(value)
    lines = ["| " + " | ".join(frame.columns) + " |", "|" + "---|" * len(frame.columns)]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in frame.itertuples(index=False)]
    return "\n".join(lines)


def write_markdown(path, summary, verdicts, indexes):
    parts = ["# Indexing study results", "",
             "Generated by `python -m benchmark aggregate`. Speedup = mean time without the secondary "
             f"indexes / mean time with them (> 1: faster with indexes). Change = Welch's t-test on log times, "
             f"alpha = {ALPHA}.", "",
             "## Hypothesis", "", markdown_table(verdicts), ""]
    if not indexes.empty:
        totals = indexes.groupby(["engine", "dataset_size"]).agg(
            indexes=("index", "count"), build_seconds=("seconds", "sum"),
            size_mib=("size_bytes", lambda s: s.sum() / 2**20 if s.notna().any() else math.nan)).reset_index()
        parts += ["## Index build", "", markdown_table(totals), ""]
    columns = ["engine", "dataset_size", "scenario_id", "mean_noindex", "mean_indexed", "speedup", "p_value_log",
               "change"] + (["indexes_used"] if "indexes_used" in summary else [])
    parts += ["## Scenarios (ms)", "", markdown_table(summary[columns]), ""]
    path.write_text("\n".join(parts), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m benchmark aggregate", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", type=Path, default=RESULTS, help="results directory")
    parser.add_argument("--all-files", action="store_true", help="use every raw file, not only the newest")
    parser.add_argument("--no-charts", action="store_true")
    args = parser.parse_args(argv)

    runs = load_runs(args.results / "raw", args.all_files)
    if runs.empty:
        print(f"No results in {args.results / 'raw'}")
        return 1
    plans = load_plans(args.results / "plans")
    indexes = load_indexes(args.results / "indexes")
    summary = summarize(runs, plans)
    verdicts = hypothesis(summary)
    summary.to_csv(args.results / "summary.csv", index=False, float_format="%.6g")
    verdicts.to_csv(args.results / "hypothesis.csv", index=False, float_format="%.4g")
    write_markdown(args.results / "hypothesis.md", summary, verdicts, indexes)
    print(f"Wrote {args.results / 'summary.csv'}, hypothesis.csv, hypothesis.md")
    print(verdicts[["hypothesis", "engine", "dataset_size", "verdict"]].to_string(index=False))
    if not args.no_charts:
        from . import charts
        written = charts.draw_all(summary, indexes, load_concurrency(args.results / "concurrency"),
                                  args.results / "charts")
        print(f"Wrote {len(written)} charts to {args.results / 'charts'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
