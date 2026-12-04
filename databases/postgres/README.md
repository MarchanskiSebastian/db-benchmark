# PostgreSQL 16

All commands run from the repo root with the virtualenv active (`pip install -r requirements.txt`)
and a `.env` copied from `.env.example`.

## Start

```bash
docker compose -f databases/postgres/docker-compose.yml --env-file .env up -d
docker inspect -f '{{.State.Health.Status}}' bench-postgres   # wait for "healthy"
```

The container gets the shared limits from `.env` (`DB_CPUS`, `DB_MEMORY`).

## Load

```bash
python -m generator --size s --out data/s --seed 42    # if data/s does not exist yet
python databases/postgres/load.py --size s
```

`load.py` recreates the schema from [`schema.sql`](schema.sql), loads every CSV from
`data/<size>/relational/` with `COPY ... FROM STDIN (FORMAT csv)`, prints the time per table and in
total, compares row counts with the CSV files (exits non-zero on a mismatch) and runs
`VACUUM (ANALYZE)`.

During the load `session_replication_role = replica` turns off the foreign key triggers, the
equivalent of `FOREIGN_KEY_CHECKS = 0` in MySQL. It needs a superuser, which `POSTGRES_USER` is in the
official image; with a regular user the load still works, with the checks on.

### Schema notes

- [`schema.sql`](schema.sql) is the reference DDL of [`generator/schema.sql`](../../generator/schema.sql)
  unchanged, plus a `DROP TABLE IF EXISTS` so the loader can rerun.
- Only primary keys, unique keys and foreign keys. Secondary indexes are built by `indexes.py` in the index phase (see `docs/indexing.md`).
- Unlike InnoDB, PostgreSQL does **not** index foreign key columns. In the "before" state
  `orders.customer_id`, `orders.address_id`, `addresses.customer_id`, `order_items.product_id`,
  `inventory.supplier_id` and similar have no index. This is the main difference from MySQL in the
  baseline numbers (see D2 below).
- Specs live in `product_attributes` (key/value rows), like MySQL. A `JSONB` variant is still a
  possible follow-up.

### Measured import times

On a 4-vCPU cloud container with a local PostgreSQL 16 (no Docker limits, so not directly comparable
with the MySQL numbers yet). Time covers `COPY` for all 12 tables, `VACUUM ANALYZE` excluded.

| Size | order_items | Rows total | Import time | VACUUM ANALYZE |
|------|-------------|------------|-------------|----------------|
| S | 10,000 | 26,403 | 0.06 s | 0.03 s |
| M | 500,000 | 1,142,307 | 2.3 s | 0.4 s |

Largest tables at M: `order_items` 0.9 s, `payments` 0.5 s, `shipments` 0.4 s, `orders` 0.3 s.

## Scenarios

[`scenarios.py`](scenarios.py) implements the 24 scenarios of
[`docs/scenarios.md`](../../docs/scenarios.md) with the same `SCENARIOS` dict (`C1`…`D6`), the same
`Scenario(name, run, setup, cleanup, params)` entries and the same parameters as MySQL.
`run(conn, params)` is the part to time; `conn` is a `psycopg2` connection in autocommit mode.

Smoke test, which runs every scenario once and checks the database is unchanged afterwards (row
count and an order-independent hash of all rows per table, since PostgreSQL has no `CHECKSUM TABLE`):

```bash
python databases/postgres/scenarios.py            # all 24
python databases/postgres/scenarios.py --only R4,U6
```

All 24 pass at S and M.

PostgreSQL-specific notes:
- **Batch inserts** (C2, C5, setups) use `psycopg2.extras.execute_values`, one multi-row `INSERT` per
  table, which is what `executemany` in `mysql-connector` rewrites to. Plain `executemany` in psycopg2
  sends one statement per row.
- **D3** is a single `DELETE FROM customers`: PostgreSQL checks `orders.address_id → addresses`
  at the end of the statement, after the cascade has removed the orders, so the InnoDB workaround
  (delete orders first) is not needed.
- **D2** is slow without indexes (about 8 s at M): each of the 1000 deleted customers fires the
  cascade into `addresses` and `orders`, and with no index on `customer_id` each one is a sequential
  scan. This is expected for the "before" state and should drop sharply once FK indexes are added.
- **U2, U4** use `UPDATE ... FROM` instead of MySQL's multi-table `UPDATE ... JOIN`.
- **U6** cancels orders and refunds payments in one statement with a data-modifying CTE
  (`WITH cancelled AS (UPDATE orders ... RETURNING id) UPDATE payments ...`), since one `UPDATE` can
  only change one table. Its result is the number of payments updated.
