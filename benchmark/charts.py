"""PNG charts of the aggregated results (matplotlib, no display needed).

Colors follow the entity: each engine keeps its color in every chart, the two phases are a
fixed pair, and speedup uses a diverging scale (blue faster, red slower, gray no change).
"""

import math

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm  # noqa: E402

from .aggregate import READS, SIZE_ORDER, scenario_key  # noqa: E402

ENGINE_COLORS = {"postgres": "#257de0", "mysql": "#f47230", "mongodb": "#00b894", "neo4j": "#6a4ce2"}
PHASE_COLORS = {"noindex": "#9c9c9c", "indexed": "#257de0"}
DIVERGING = LinearSegmentedColormap.from_list("speedup", ["#ec4647", "#efefef", "#257de0"])
TEXT, MUTED, GRID = "#191919", "#666666", "#e5e5e5"

plt.rcParams.update({
    "figure.dpi": 150, "savefig.bbox": "tight", "font.size": 9, "axes.edgecolor": GRID,
    "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED, "axes.titlesize": 11,
    "axes.titleweight": "bold", "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
})


def engine_color(engine):
    return ENGINE_COLORS.get(engine, MUTED)


def sizes_in(frame):
    return [s for s in SIZE_ORDER if s in set(frame["dataset_size"])]


def phase_times(summary, engine, size, path):
    """Mean +- std per scenario, both phases side by side, log scale."""
    data = summary[(summary["engine"] == engine) & (summary["dataset_size"] == size)]
    data = data.iloc[sorted(range(len(data)), key=lambda i: scenario_key(data["scenario_id"].iloc[i]))]
    fig, ax = plt.subplots(figsize=(max(6, 0.42 * len(data)), 3.6))
    x = range(len(data))
    width = 0.4
    for offset, phase, label in ((-width / 2, "noindex", "no secondary indexes"), (width / 2, "indexed", "indexed")):
        ax.bar([i + offset for i in x], data[f"mean_{phase}"], width * 0.9, yerr=data[f"std_{phase}"].fillna(0),
               color=PHASE_COLORS[phase], label=label, error_kw={"elinewidth": 0.8, "ecolor": TEXT, "capsize": 1.5})
    ax.set_yscale("log")
    ax.set_xticks(list(x), data["scenario_id"])
    ax.set_ylabel("mean time per run (ms, log)")
    ax.set_title(f"{engine}, size {size}: mean ± std per scenario", loc="left")
    ax.legend(frameon=False, loc="upper left", ncols=2)
    ax.grid(axis="x", visible=False)
    fig.savefig(path)
    plt.close(fig)


def speedup_heatmap(summary, size, path):
    """Engines x scenarios, color = speedup on a log scale centered at 1, value printed in each cell."""
    data = summary[summary["dataset_size"] == size]
    table = data.pivot(index="engine", columns="scenario_id", values="speedup")
    table = table[sorted(table.columns, key=scenario_key)]
    changes = data.pivot(index="engine", columns="scenario_id", values="change").reindex_like(table)
    logs = table.map(lambda v: math.log2(v) if v and v > 0 else math.nan)
    limit = max(1.0, float(logs.abs().max().max()) if logs.notna().any().any() else 1.0)
    fig, ax = plt.subplots(figsize=(max(6, 0.5 * len(table.columns)), 0.55 * len(table) + 1.4))
    image = ax.imshow(logs.values, cmap=DIVERGING, norm=TwoSlopeNorm(0, -limit, limit), aspect="auto")
    for i, engine in enumerate(table.index):
        for j, sid in enumerate(table.columns):
            value = table.loc[engine, sid]
            if value == value:
                marker = "" if changes.loc[engine, sid] == "no significant change" else "*"
                ax.text(j, i, f"{value:.2g}{marker}", ha="center", va="center", fontsize=7, color=TEXT)
    ax.set_xticks(range(len(table.columns)), table.columns)
    ax.set_yticks(range(len(table.index)), table.index)
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_visible(False)
    bar = fig.colorbar(image, ax=ax, shrink=0.8, pad=0.01)
    bar.set_label("log2 speedup (> 0 faster with indexes)", color=MUTED)
    bar.outline.set_visible(False)
    ax.set_title(f"Speedup from secondary indexes, size {size} (* p < 0.05)", loc="left")
    fig.savefig(path)
    plt.close(fig)


def read_gain_by_size(summary, path):
    """Geometric-mean speedup of R2-R6 per engine across dataset sizes."""
    data = summary[summary["scenario_id"].isin(READS)]
    sizes = sizes_in(data)
    fig, ax = plt.subplots(figsize=(5.5, 3.4))
    for engine, group in data.groupby("engine"):
        gains = []
        for size in sizes:
            values = [v for v in group.loc[group["dataset_size"] == size, "speedup"] if v and v > 0]
            gains.append(math.exp(sum(map(math.log, values)) / len(values)) if values else math.nan)
        ax.plot(sizes, gains, marker="o", markersize=5, linewidth=2, color=engine_color(engine), label=engine)
        ax.annotate(engine, (len(sizes) - 1, gains[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", color=TEXT, fontsize=8)
    ax.axhline(1, color=MUTED, linewidth=0.8, linestyle="--")
    ax.set_yscale("log")
    ax.set_xlabel("dataset size")
    ax.set_ylabel("speedup, geometric mean R2–R6 (log)")
    ax.set_title("Read gain from indexes by dataset size", loc="left")
    ax.legend(frameon=False, loc="upper left")
    fig.savefig(path)
    plt.close(fig)


def index_build(indexes, path):
    """Total build time per engine and size."""
    totals = indexes.groupby(["dataset_size", "engine"])["seconds"].sum().unstack("engine")
    totals = totals.reindex([s for s in SIZE_ORDER if s in totals.index])
    fig, ax = plt.subplots(figsize=(5.5, 3.2))
    engines = list(totals.columns)
    width = 0.8 / max(len(engines), 1)
    for k, engine in enumerate(engines):
        ax.bar([i + (k - (len(engines) - 1) / 2) * width for i in range(len(totals))], totals[engine],
               width * 0.9, color=engine_color(engine), label=engine)
    ax.set_xticks(range(len(totals)), totals.index)
    ax.set_yscale("log")
    ax.set_ylabel("seconds to build all indexes (log)")
    ax.set_title("Index build time", loc="left")
    ax.legend(frameon=False, ncols=len(engines), loc="upper left")
    ax.grid(axis="x", visible=False)
    fig.savefig(path)
    plt.close(fig)


def concurrency(results, size, path):
    """Throughput and p95 latency against worker count, one panel each, per engine and phase."""
    data = results[results["dataset_size"].astype(str).str.upper() == size]
    fig, (left, right) = plt.subplots(1, 2, figsize=(9, 3.4))
    for (engine, indexed), group in data.groupby(["engine", "indexed"]):
        group = group.groupby("workers").agg(ops=("ops_per_s", "sum"), p95=("p95_ms", "max")).reset_index()
        style = {"color": engine_color(engine), "marker": "o", "markersize": 5, "linewidth": 2,
                 "linestyle": "-" if str(indexed).lower() == "true" else ":"}
        label = f"{engine} {'indexed' if str(indexed).lower() == 'true' else 'no index'}"
        left.plot(group["workers"], group["ops"], label=label, **style)
        right.plot(group["workers"], group["p95"], label=label, **style)
    counts = sorted(set(data["workers"]))
    for ax, ylabel in ((left, "operations per second (all read scenarios)"), (right, "worst p95 latency (ms)")):
        ax.set_xscale("log", base=2)
        ax.set_xticks(counts, [str(n) for n in counts])
        ax.minorticks_off()
        ax.set_yscale("log")
        ax.set_xlabel("concurrent workers")
        ax.set_ylabel(ylabel)
    left.set_title(f"Concurrent reads, size {size}", loc="left")
    right.legend(frameon=False, fontsize=7, loc="upper left")
    fig.savefig(path)
    plt.close(fig)


def draw_all(summary, indexes, concurrency_results, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for size in sizes_in(summary):
        path = out_dir / f"speedup_{size.lower()}.png"
        speedup_heatmap(summary, size, path)
        written.append(path)
        for engine in sorted(set(summary.loc[summary["dataset_size"] == size, "engine"])):
            path = out_dir / f"times_{engine}_{size.lower()}.png"
            phase_times(summary, engine, size, path)
            written.append(path)
    if len(sizes_in(summary)) > 1:
        path = out_dir / "read_gain_by_size.png"
        read_gain_by_size(summary, path)
        written.append(path)
    if not indexes.empty:
        path = out_dir / "index_build.png"
        index_build(indexes, path)
        written.append(path)
    if not concurrency_results.empty:
        for size in sizes_in(concurrency_results.assign(dataset_size=concurrency_results["dataset_size"].astype(str))):
            path = out_dir / f"concurrency_{size.lower()}.png"
            concurrency(concurrency_results, size, path)
            written.append(path)
    return written
