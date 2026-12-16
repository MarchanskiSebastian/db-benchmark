# db-benchmark

University project comparing the performance of four database engines on the same dataset:

| Model      | Engine      |
|------------|-------------|
| Relational | PostgreSQL 16 |
| Relational | MySQL 8     |
| Document   | MongoDB 7   |
| Graph      | Neo4j 5     |

## Scenario

The dataset is an online store selling computer parts and consumer electronics:
CPUs, GPUs, motherboards, RAM, SSDs, monitors, laptops and peripherals.

Product specifications differ per category (GPU: VRAM, CPU: cores and socket, SSD: capacity
and interface), so each engine stores them in its natural way:

- **PostgreSQL / MySQL** – a `product_attributes` table (or a JSON column).
- **MongoDB** – nested `specs` sub-documents inside product documents (semi-structured data).
- **Neo4j** – properties on `Product` nodes, plus compatibility as relationships, e.g.
  `(CPU)-[:COMPATIBLE_WITH]->(Motherboard)` via socket, and
  `(Customer)-[:PLACED]->(Order)-[:CONTAINS]->(Product)`.

## Scope

- Relational schema with 12 tables
- CRUD performance tests (24 scenarios, 6 per operation, 5 runs each)
- Index comparison (before / after) with a tested hypothesis: [`docs/indexing.md`](docs/indexing.md)
- `EXPLAIN` / query plan analysis
- Semi-structured data: JSON spec queries (J1, J2) in every engine
- Concurrency test (1 / 4 / 16 workers, throughput and p95)
- Scalability tests at 10k / 500k / 1M / 10M rows in the largest table (sizes S / M / L / XL)

## Tech stack

- Docker Compose (one stack per engine, identical CPU / memory limits)
- Python 3: `faker` (data generation), `psycopg2-binary`, `mysql-connector-python`,
  `pymongo`, `neo4j` (drivers), `pandas` + `scipy` + `matplotlib` (statistics and charts)

## Folder structure

```
db-benchmark/
├── data/          generated datasets (git-ignored)
├── databases/
│   ├── postgres/  docker-compose + schema
│   ├── mysql/     docker-compose + schema
│   ├── mongodb/   docker-compose + collections
│   └── neo4j/     docker-compose + graph model
├── generator/     data generator
├── benchmark/     benchmark runner and scenarios
├── results/       CSV results and charts (S-XL study committed)
└── docs/          report and analysis
```

## Getting started

Prerequisites: Docker with Compose, Python 3.11+, about 16 GB of RAM for all four engines at once
(each container is limited to `DB_CPUS` / `DB_MEMORY` from `.env`).

1. Install and configure, from the repo root:

   ```bash
   cp .env.example .env                 # change the passwords if you like
   python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. Start the databases (Neo4j takes about 30 s to become healthy):

   ```bash
   for e in postgres mysql mongodb neo4j; do
     docker compose -f databases/$e/docker-compose.yml --env-file .env up -d
   done
   ```

3. Generate a dataset (`s`, `m`, `l`, `xl`, see [`generator/README.md`](generator/README.md)):

   ```bash
   python -m generator --size s --out data/s --seed 42
   ```

4. Load it into every engine and check that all four hold the same rows:

   ```bash
   for e in postgres mysql mongodb neo4j; do python databases/$e/load.py --size s; done
   python -m benchmark.counts --size s
   ```

5. Run the benchmark ([`benchmark/README.md`](benchmark/README.md)):

   ```bash
   python -m benchmark all --size s                # whole study: no indexes, then indexes, then aggregate
   python -m benchmark --engine mysql --size s     # or a single engine and phase
   ```

6. Or use the web dashboard to pick scenarios, run them and compare timings in the browser:

   ```bash
   python -m benchmark.dashboard                   # open http://127.0.0.1:8000
   ```

7. Run the tests (no database needed): `pytest`

To move to a bigger size, repeat steps 3 to 5 with `--size m` (and so on); `aggregate` keeps the
newest run of every engine, size and phase.

### Where the results go

All under `results/` (the full S-XL study is committed, details in [`docs/indexing.md`](docs/indexing.md)):

| Path | Content |
|------|---------|
| `raw/*.csv` | one row per measured run, per engine, size and phase |
| `summary.csv` | means, medians, speedup and Welch t-test per engine, size and scenario |
| `hypothesis.csv`, `hypothesis.md` | verdicts for H1 to H3 |
| `charts/*.png` | charts for the report |
| `plans/`, `indexes/` | query plans, index build times and sizes |

The dashboard keeps its live runs in the page (Download CSV to save them) and shows the saved
study from `results/raw` in its "Index study" section.

## Shortcut commands

Optional `yarn` scripts wrap the steps above (no Node dependencies, see `package.json`). They work
on Windows, macOS and Linux: Python is picked automatically (`.venv`, else `python3`, `python` or
`py`), so no activation is needed. `yarn <name>` runs size `s`; the `:m` variants run size `m`.

First time: `yarn setup` (creates `.venv` and `.env`, installs the dependencies), then
`yarn docker:dev`, `yarn generate`, `yarn load`, `yarn bench`. On Windows, `yarn matrix` needs Git Bash.

| Command | Does |
|---------|------|
| `yarn setup` / `yarn install:py` | create `.venv` and `.env` and install deps / reinstall deps |
| `yarn docker:dev` | start all four databases (or `docker:postgres`, `docker:mysql`, ...) |
| `yarn docker:down` / `docker:reset` | stop / stop and wipe volumes |
| `yarn generate` | generate dataset (`generate:m`, `:l`, `:xl`) |
| `yarn load` | load into every engine (`load:m`) |
| `yarn bench` | whole study on one size (`bench:m`, `bench:<engine>`) |
| `yarn matrix` | full S to XL run (`scripts/run_matrix.sh`) |
| `yarn dashboard`, `yarn test` | web dashboard, pytest |

## Progress

| Branch                         | Area                                     | Status  |
|--------------------------------|------------------------------------------|---------|
| `feat/data-generator`          | 12-table schema and data generator       | ✅ Done |
| `feat/postgres-engine`         | PostgreSQL schema, import, scenarios     | ✅ Done |
| `feat/mysql-setup`             | MySQL container, import, scenarios       | ✅ Done |
| `feat/mongodb-import-scenarios`| MongoDB replica set, import, scenarios   | ✅ Done |
| `feat/neo4j-setup`             | Neo4j container, import, scenarios       | ✅ Done |
| `docs/test-scenarios`          | 24 CRUD scenarios ([`docs/scenarios.md`](docs/scenarios.md)) | ✅ Done |
| `feat/scenario-runner`         | Shared benchmark runner                  | ✅ Done |
| `feat/indexing-study`          | Index study, plans, statistics, J1/J2    | ✅ Done |
| `feat/benchmark-dashboard`     | Web dashboard to run and compare         | ✅ Done |
| scalability                    | S / M / L / XL tests                     | Planned |
| report                         | Final report and charts                  | Planned |
