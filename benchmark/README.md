# Benchmark runner

Runs the same 24 scenarios (6 per CRUD operation) plus the semi-structured J1, J2 against
PostgreSQL, MySQL, MongoDB and Neo4j, with and without secondary indexes. Each scenario runs
5 times per engine, dataset size and index phase, timed on the client side with
`time.perf_counter()`. The study design and hypothesis are in [`docs/indexing.md`](../docs/indexing.md).

## Scenarios

The scenarios, their parameters and the `SCENARIOS` contract every engine implements are defined
in [`docs/scenarios.md`](../docs/scenarios.md), the single source of truth.

## Usage

From the repo root, with the engine's container running and a dataset loaded
(see `databases/<engine>/README.md`):

```bash
python -m benchmark all --size m                             # the whole study, see below
python -m benchmark all --size m --workers 1,4,16            # plus the concurrency test
python -m benchmark aggregate                                # statistics, hypothesis, charts

python -m benchmark --engine mysql --size s                  # one phase: indexes dropped, all scenarios
python -m benchmark --engine mysql --size s --indexed --plans  # indexes built first, plans captured
python -m benchmark --engine mysql,neo4j --size s --check    # several engines, verify state after
python -m benchmark --engine neo4j --size m --only C1,R4 --runs 10
```

`all` runs, for every engine (or `--engine`): drop indexes, capture plans, run all scenarios;
build indexes, capture plans, run all scenarios again; then `aggregate`. It always checks the
fingerprint. Run it once per loaded size.

| Option | Default | Meaning |
|--------|---------|---------|
| `--engine` | required | comma-separated folder names under `databases/` that have a `scenarios.py` |
| `--size` | required | `s`, `m`, `l`, `xl`: the size that is loaded, written to `dataset_size` (the runner does not load data) |
| `--only` | all | comma-separated scenario ids |
| `--runs` | 5 | measured runs per scenario |
| `--warmup` | 1 | untimed runs per scenario before the measured ones, not written to the CSV |
| `--indexed` | off | builds the engine's secondary indexes from scratch first (time and size to `results/indexes/`) and writes `indexed=true`; without it the indexes are dropped first |
| `--keep-indexes` | off | leaves the indexes as they are, only labels the rows |
| `--plans` | off | captures the plans of R2–R6, U2, D2, J1, J2 to `results/plans/` before timing |
| `--check` | off | compares the engine's `fingerprint()` before and after, fails if anything was left behind |
| `--out` | `results/raw` | output directory |

For each run the runner calls `setup` (untimed), `run` (timed with `time.perf_counter()`) and
`cleanup` (untimed), with a fresh copy of the scenario's params. A run that raises is rolled back
(where the connection supports it), cleaned up, reported as `FAIL` and left out of the CSV; the
other runs and scenarios continue and the exit code is 1.

The warm-up run exists because the first execution of a query pays for parsing and planning: on
Neo4j it was 10 to 30 times slower than the next two (e.g. R1 157 ms vs 7 ms at size S), which
would skew a 3-run median. Pass `--warmup 0` to measure cold runs.

Engine connections are set up in `ENGINES` in `benchmark/runner.py` (MySQL and PostgreSQL in
autocommit mode); an engine that is not listed gets `load.connect()` from its own folder.

Besides `scenarios.py`, an engine folder may have `semistructured.py` (`prepare()` and the J
scenarios) and `indexes.py` (`INDEXES`, `create()`, `drop()`, `explain()`, `MARKERS`); the
runner uses them when present.

## Same data in every engine

```bash
python -m benchmark.counts --size s                       # all engines
python -m benchmark.counts --size s --engine neo4j,mongodb
```

Prints rows per table for every engine next to the generator's CSV row counts and exits 1 on a
mismatch. Each `databases/<engine>/load.py` has an `entity_counts(conn)` that maps its model back to
the 12 tables (see "Same data in every engine" in [`docs/scenarios.md`](../docs/scenarios.md)).

## Method

- Every write scenario undoes itself in `cleanup` (temp ids, snapshot / restore), so every run
  starts from the same state; `--check` verifies it.
- Scenarios run before and after building the secondary indexes.
- Plans are captured with `EXPLAIN` / `explain()` / `PROFILE` for R2–R6, U2, D2, J1, J2.
- `aggregate` compares the phases with Welch's t-test; see [`docs/indexing.md`](../docs/indexing.md).

## Output

One CSV file per engine and invocation, `results/raw/<engine>_<size>_<indexed|noindex>_<YYYYmmdd-HHMMSS>.csv`
(git-ignored), one row per measured run; index build stats, plans, concurrency results and the
aggregated tables and charts go to `results/` (all git-ignored, listed in `docs/indexing.md`). `duration_ms` has
microsecond precision, `rows_affected` is the row count or number of rows returned by `run`.

```
engine,dataset_size,scenario_id,operation,indexed,run,duration_ms,rows_affected,timestamp
postgres,1M,R1,read,false,1,42.7,318,2026-11-20T12:00:00
```
