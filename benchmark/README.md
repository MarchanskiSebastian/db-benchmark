# Benchmark runner

Runs the same 24 scenarios (6 per CRUD operation) against PostgreSQL, MySQL, MongoDB and
Neo4j. Each scenario runs 3 times per engine and dataset size, timed on the client side
with `time.perf_counter()`.

## Scenarios

The scenarios, their parameters and the `SCENARIOS` contract every engine implements are defined
in [`docs/scenarios.md`](../docs/scenarios.md), the single source of truth.

## Usage

From the repo root, with the engine's container running and a dataset loaded
(see `databases/<engine>/README.md`):

```bash
python -m benchmark --engine mysql --size s                  # all 24 scenarios
python -m benchmark --engine mysql,neo4j --size s --check    # several engines, verify state after
python -m benchmark --engine neo4j --size m --only C1,R4 --runs 5
```

| Option | Default | Meaning |
|--------|---------|---------|
| `--engine` | required | comma-separated folder names under `databases/` that have a `scenarios.py` |
| `--size` | required | `s`, `m`, `l`, `xl`: the size that is loaded, written to `dataset_size` (the runner does not load data) |
| `--only` | all | comma-separated scenario ids |
| `--runs` | 3 | measured runs per scenario |
| `--warmup` | 1 | untimed runs per scenario before the measured ones, not written to the CSV |
| `--indexed` | off | writes `indexed=true`; pass it when running after the index phase |
| `--check` | off | compares the engine's `fingerprint()` before and after, fails if anything was left behind |
| `--out` | `results/raw` | output directory |

For each run the runner calls `setup` (untimed), `run` (timed with `time.perf_counter()`) and
`cleanup` (untimed), with a fresh copy of the scenario's params. A run that raises is rolled back
(where the connection supports it), cleaned up, reported as `FAIL` and left out of the CSV; the
other runs and scenarios continue and the exit code is 1.

The warm-up run exists because the first execution of a query pays for parsing and planning: on
Neo4j it was 10 to 30 times slower than the next two (e.g. R1 157 ms vs 7 ms at size S), which
would skew a 3-run median. Pass `--warmup 0` to measure cold runs.

Engine connections are set up in `CONNECT` in `benchmark/runner.py` (MySQL in autocommit mode);
an engine that is not listed gets `load.connect()` from its own folder.

## Dashboard

```bash
python -m benchmark.dashboard [--port 8000]     # then open http://127.0.0.1:8000
```

A web page that lists the scenarios of every engine with a `scenarios.py`, runs all or the
selected ones on the selected engines (with runs and warm-up per scenario) and compares the
results in two charts and a table. Each run is one `POST /api/run` request (setup, timed run,
cleanup), sent one after another; warm-up runs are left out of the results. Results stay in the
page and can be downloaded as CSV.

Times per run, medians in the charts and table:

| Column | Measured | Includes |
|--------|----------|----------|
| Round trip | browser, `performance.now()` from `fetch` to the parsed response | everything below plus HTTP |
| HTTP | round trip minus API server | browser ↔ API network, JSON, event loop |
| API server | server, around the request handler | setup, run, cleanup, DB-time probe |
| Setup + cleanup | server, untimed parts of the scenario | |
| Query | server, `perf_counter()` around `run()`, same as the CLI | driver, network to the DB, DB engine |
| DB engine | the database's own statistics, read before and after `run()` | execution (and planning) only |

DB engine time per engine (`benchmark/dashboard/timing.py`):

- MySQL: `performance_schema` statement time of the benchmark connection's thread, read over a
  separate `root` connection (`MYSQL_ROOT_PASSWORD`).
- PostgreSQL: `pg_stat_statements` (plan + exec time); needs
  `shared_preload_libraries=pg_stat_statements` in the server config, otherwise shown as `–`.
- MongoDB: `serverStatus` `opLatencies`, minus the probe's own calls (calibrated at connect).
- Neo4j: `result_available_after + result_consumed_after` of each query, whole milliseconds.

## Method

- Dataset is reloaded (or restored from snapshot) before write scenarios so every run
  starts from the same state.
- Scenarios run before and after adding indexes.
- Plans captured with `EXPLAIN` / `explain()` / `PROFILE` for selected scenarios.

## Output

One CSV file per engine and invocation, `results/raw/<engine>_<size>_<indexed|noindex>_<YYYYmmdd-HHMMSS>.csv`
(git-ignored), one row per measured run; aggregated results go to `results/`. `duration_ms` has
microsecond precision, `rows_affected` is the row count or number of rows returned by `run`.

```
engine,dataset_size,scenario_id,operation,indexed,run,duration_ms,rows_affected,timestamp
postgres,1M,R1,read,false,1,42.7,318,2026-11-20T12:00:00
```
