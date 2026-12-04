# Indexing study

The research question of the project: **how do secondary indexes change CRUD performance in
PostgreSQL, MySQL, MongoDB and Neo4j, and how does that change with data size?** Every engine
runs the same scenarios ([`scenarios.md`](scenarios.md)) twice on the same data: once with only
primary keys and uniqueness constraints, once after the index phase below.

## Hypothesis

| | Statement | Scenarios | Supported when |
|--|-----------|-----------|----------------|
| H1 | Secondary indexes make filtered, sorted and joined reads faster. | R2, R3, R4, R5, R6 | each scenario is significantly faster with indexes |
| H2 | Secondary indexes make writes slower, because every insert or update also maintains the indexes. | C2, C5, U2 | each scenario is significantly slower with indexes |
| H3 | The read gain grows with data size: a scan grows linearly with the table, an index lookup logarithmically. | R2–R6 at S, M, L, XL | the geometric-mean speedup of R2–R6 rises with every size step |

"Significantly" means Welch's t-test (two samples, unequal variances) on the logarithms of the
per-run times of both phases gives p < 0.05. The log is used because timings are right-skewed
and an index changes them by a factor: on the raw times a single slow run can hide a consistent
8x speedup. `summary.csv` also has the test on the raw times (`p_value`). With 5 runs per phase
small differences on the S dataset are expected to come out as "no significant change". If only some scenarios
pass and none goes the opposite way, the verdict is "partly supported".

R1 (primary key) and the other writes are measured too but not part of the hypothesis: R1 uses
the primary key in both phases, and deletes are a special case (see "What to expect").

## How the pipeline verifies it

```bash
python -m benchmark all --size m              # every engine, both phases, plans, aggregation
python -m benchmark all --size m --workers 1,4,16   # plus the concurrency test
```

For each engine `all` does, on the loaded dataset:

1. builds the semi-structured `product_specs` data if the engine needs it (untimed, once), and
   runs every scenario 3 times untimed (`--prime`), so caches and Neo4j's JIT are warm before the
   first phase; otherwise the phase that runs first would look slower than it is
2. **drops** the secondary indexes, captures query plans, runs every scenario 1 warm-up + 5 times
3. **builds** the indexes from scratch, recording build time and size per index, captures the
   plans again, runs every scenario again
4. checks with `fingerprint()` that the data is unchanged after each phase

then `python -m benchmark aggregate` computes, per engine, size and scenario: mean, standard
deviation, median, speedup = mean without indexes / mean with indexes, Welch's t and p (raw and
log times), and verdicts for H1–H3. Repeating `all` for every size (S, M, L, XL, after loading each) gives H3.

| Output | Content |
|--------|---------|
| `results/raw/<engine>_<size>_<phase>_<time>.csv` | one row per measured run |
| `results/indexes/indexes_<engine>_<size>_indexed_<time>.csv` | build seconds and bytes per index |
| `results/plans/<engine>_<size>_<phase>/<id>.txt` | the plan of R2–R6, U2, D2, J1, J2 |
| `results/plans/<engine>_<size>_<phase>/summary.csv` | which of the study's indexes each plan uses |
| `results/summary.csv` | statistics per engine, size, scenario |
| `results/hypothesis.csv`, `results/hypothesis.md` | verdicts and tables for the report |
| `results/charts/*.png` | speedup heatmap per size, times per engine, read gain by size, index build time, concurrency |
| `results/concurrency/concurrency_*.csv` | throughput and latency percentiles per worker count |

The plans are the evidence for *why* a time changed: a speedup should come with the plan
switching from a scan (`Seq Scan`, `Table scan`, `COLLSCAN`, `NodeByLabelScan`) to an index
access that names one of the indexes below. Reads are planned with execution
(`EXPLAIN (ANALYZE, BUFFERS)`, `EXPLAIN ANALYZE`, `executionStats`, `PROFILE`); writes only with
the estimated plan (`EXPLAIN`, MongoDB's explain of an update or delete), so planning them does not
change the data.

## Indexes per engine

Built by `databases/<engine>/indexes.py` (`create()` / `drop()`). The names are the same
where the index is the same.

| Purpose | PostgreSQL | MySQL | MongoDB | Neo4j |
|---------|------------|-------|---------|-------|
| R2, D2 customers by last name | `idx_customers_last_name` (last_name, created_at) | same | `{last_name, created_at}` | `idx_customer_last_name` :Customer(last_name) |
| R3 category + price range, sorted | `idx_products_category_price` (category_id, price) | same | `{category.name, price}` | `idx_product_price` :Product(price), `idx_category_name` :Category(name) |
| U2 brand + category | `idx_products_brand` (brand_id) | implicit FK index | `idx_products_brand_category` `{brand.name, category.name}` | `idx_brand_name` :Brand(name) |
| R5, D3 orders of a customer | `idx_orders_customer_created` (customer_id, created_at) | same | `{customer_id, created_at: -1}` | – (relationship from the customer) |
| R4, D5, U6 orders by date | `idx_orders_created` (created_at) | same | `{created_at}` | `idx_order_created` :Order(created_at) |
| R4 items by product | `idx_order_items_product` (product_id) | implicit FK index | – (items embedded) | – (relationship) |
| R6 compatible parts | `idx_attributes_name_value` (name, value) | same | `idx_products_socket` `{specs.socket}` | – (COMPATIBLE_WITH relationship) |
| FK lookups and cascades | `idx_addresses_customer`, `idx_orders_address`, `idx_inventory_supplier` | implicit FK indexes | – | – |
| J1 spec equality | `idx_specs_gin` GIN (specs jsonb_path_ops) | `idx_specs_memory_type` on a generated column | `idx_specs_memory_type` `{specs.memory_type}` | `idx_gpu_memory_type` :GPU(memory_type) |
| J2 spec range | `idx_specs_vram` ((specs->>'vram_gb')::int) | `idx_specs_vram` on a generated column | `idx_specs_vram` `{specs.vram_gb}` | `idx_gpu_vram` :GPU(vram_gb) |

What exists in **both** phases, per engine:

- **PostgreSQL**: primary keys and unique constraints only. Foreign keys are not indexed
  automatically, so the "no index" phase has no index on e.g. `orders.customer_id`.
- **MySQL (InnoDB)**: primary keys, unique constraints, **and an index on every foreign key
  column**, which InnoDB creates with the constraint and will not drop while the FK exists. So
  MySQL's baseline is already partly indexed (`orders.customer_id`, `order_items.product_id`,
  `products.brand_id`, ...) and its study adds only the non-FK indexes. This is a real difference
  between the engines, not a flaw in the setup, and it explains smaller MySQL speedups on joins.
  InnoDB also silently drops its implicit FK index once a new index starts with the same column,
  so `drop()` recreates the plain FK index before removing the study's index.
- **MongoDB**: only `_id`. There are no foreign keys; items, payment and shipment are embedded in
  orders, so the SQL child-table indexes have no counterpart.
- **Neo4j**: uniqueness constraints on the id properties (the primary key counterpart).
  Relationships are direct pointers between nodes, so joins (R5, R6) never need an index; the
  indexes are on the properties that are filtered or sorted on.

Index size comes from `pg_relation_size` (PostgreSQL), the growth of `information_schema.tables.index_length`
after `ANALYZE TABLE` (MySQL; the bench user cannot read `mysql.innodb_index_stats`; for
`idx_products_category_price` and `idx_orders_customer_created`, which InnoDB uses to replace its
implicit FK index, this is the net growth) and
`$collStats` (MongoDB). Neo4j reports no per-index size, so that column stays empty. Neo4j
builds indexes in the background; the recorded time includes waiting for `db.awaitIndex`.

## Semi-structured add-on (J1, J2)

Product specs differ per category (a GPU has `vram_gb`, a CPU has `socket`), the textbook case
for semi-structured data. Each engine stores them in its natural form and answers the same two
queries, with and without an index on the fields:

| ID | Name | Query | Parameters |
|----|------|-------|------------|
| J1 | Spec equality (JSON) | products whose specs have `memory_type = GDDR7`, cheapest first | `memory_type=GDDR7` |
| J2 | Spec range (JSON) | products whose specs have `vram_gb >= 12`, cheapest first | `min_vram_gb=12` |

| Engine | Storage | J1 index | J2 index |
|--------|---------|----------|----------|
| PostgreSQL | `product_specs(product_id, specs JSONB)`, built from `product_attributes` | GIN `jsonb_path_ops`, used by `specs @> '{"memory_type": ...}'` | B-tree on the expression `(specs->>'vram_gb')::int`, because GIN only answers containment and equality, not ranges |
| MySQL | `product_specs(product_id, specs JSON)` with virtual generated columns `memory_type`, `vram_gb` | B-tree on the generated column | B-tree on the generated column |
| MongoDB | the nested `products.specs` document from the load | `{specs.memory_type: 1}` | `{specs.vram_gb: 1}` |
| Neo4j | properties that only `:GPU` nodes have | range index :GPU(memory_type) | range index :GPU(vram_gb) |

Numbers stay numbers in every engine's JSON (`"vram_gb": 16`, not `"16"`). The `product_specs`
tables are built once by `databases/<engine>/semistructured.py` (`prepare()`), untimed, and are
not part of `fingerprint()`. Products are capped at 50,000 at XL, so the J scenarios show the
effect of indexing a JSON field rather than a large-table effect.

## Concurrency (optional)

`python -m benchmark concurrency --engine postgres --size m --indexed --workers 1,4,16` (or
`all --workers 1,4,16`) runs the read scenarios (R1–R6, J1, J2) from N threads, each with its own
connection, for `--duration` seconds per worker count, and records operations per second and
p50/p95/p99 latency per scenario. Writes are left out: their reserved temp ids would collide
between workers. The chart `concurrency_<size>.png` shows throughput and worst p95 against the
worker count, with and without indexes.

## What to expect, and what the S size can't show

- At size S (500 customers, 4,000 orders) a full scan takes well under a millisecond, so many
  read speedups are close to 1 and not significant; planners may even ignore an index on a tiny
  table. M, L and XL are the sizes that test H1 and H3.
- Deletes and cascades can get **faster** with indexes even though they are writes: in
  PostgreSQL, deleting a customer checks `orders.customer_id` and `addresses.customer_id` for
  each row, which is a sequential scan per deleted row without the FK indexes (D2 deletes 1,000
  customers). That is why H2 uses only inserts and the bulk update.
- U2 both reads (find the brand's GPUs) and writes (update price, which is in
  `idx_products_category_price`), so its result shows which of the two effects dominates.

## Status

Run in a cloud session with all four engines in Docker (`postgres:16`, `mysql:8`, `mongo:7`,
`neo4j:5`) at sizes S and M; L and XL are run on a local machine with `python -m benchmark all`.
