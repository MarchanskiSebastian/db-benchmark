# Neo4j 5 (Community)

All commands run from the repo root with the virtualenv active (`pip install -r requirements.txt`)
and a `.env` copied from `.env.example`.

## Start

```bash
docker compose -f databases/neo4j/docker-compose.yml --env-file .env up -d
docker inspect -f '{{.State.Health.Status}}' bench-neo4j   # wait for "healthy"
```

Browser: http://localhost:7474 (user and password from `.env`).

The container gets the shared limits from `.env` (`DB_CPUS`, `DB_MEMORY`), 1 GB heap + 2 GB page
cache for the server, 2 GB heap for `neo4j-admin import`, and `data/` mounted read-only at `/import`.
There's no `env_file`: the image turns every `NEO4J_*` variable into a config setting and rejects
unknown ones.

## Import

```bash
python -m generator --size s --out data/s --seed 42    # if data/s does not exist yet
python databases/neo4j/load.py --size s
```

`load.py`:
1. stops Neo4j (offline import), then runs `neo4j-admin database import full` in a one-off container
   on the same volume with the CSVs from `data/<size>/neo4j/` (`--id-type=INTEGER`, `--overwrite-destination`),
2. starts Neo4j and waits for Bolt,
3. creates a uniqueness constraint on the id of every label (`customerId`, `addressId`, `categoryId`,
   `brandId`, `supplierId`, `productId`, `orderId`, `paymentId`, `shipmentId`), like the primary keys in
   SQL. Each constraint comes with an index, which is required for id lookups. All other indexes
   are built by `indexes.py` in the index phase,
4. compares node counts per label and relationship counts per type with the CSV files (exits non-zero on a mismatch).

### Measured import times

On a 4-vCPU cloud container with `DB_CPUS=2`, `DB_MEMORY=4g`, Neo4j 5.26 Community.

| Size | Nodes | Relationships | neo4j-admin (tool) | Import step (incl. container) | Startup | Constraints | Total |
|------|-------|---------------|--------------------|------------------|---------|-------------|-------|
| S | 13,011 | 28,895 | 2.3 s | 6.9 s | 12.4 s | 1.0 s | 20.3 s |
| M | 625,511 | 1,331,009 | 12.4 s | 16.8 s | 9.7 s | 2.7 s | 29.2 s |

"neo4j-admin (tool)" is the time the tool reports itself. The import step adds about 4 s to start
the one-off container and JVM, and startup is the server restart after the offline import.

## Graph model

Every row of the 12 tables is a node or a relationship, so the graph holds the same data as SQL
(`python -m benchmark.counts` checks it):

```
(:Customer {customerId, first_name, last_name, email, phone, created_at})
    -[:HAS_ADDRESS]->(:Address {addressId, street, city, postal_code, country, is_default})
    -[:PLACED]->
(:Order {orderId, status, total_amount, created_at})
    -[:SHIPS_TO]->    (:Address)
    -[:HAS_PAYMENT]-> (:Payment {paymentId, method, status, amount, paid_at})
    -[:HAS_SHIPMENT]->(:Shipment {shipmentId, carrier, tracking_number, shipped_at, delivered_at})
    -[:CONTAINS {itemId, quantity, unit_price}]->
(:Product:<Category> {productId, sku, name, price, release_date, <specs...>})
    -[:BELONGS_TO]->(:Category {categoryId, name})
    -[:MADE_BY]->   (:Brand {brandId, name, country})
    -[:STOCKED_BY {warehouse, quantity, updated_at}]->(:Supplier {supplierId, name, email, country})

(:Product:CPU)-[:COMPATIBLE_WITH {via: 'socket'}]->(:Product:Motherboard)
(:Product:RAM)-[:COMPATIBLE_WITH {via: 'memory_type'}]->(:Product:Motherboard)
```

| Table | Graph |
|-------|-------|
| order_items | `CONTAINS` relationships (one per row, with its id, quantity and price) |
| inventory | `STOCKED_BY` relationships (one per product and supplier) |
| product_attributes | typed `Product` properties (`socket`, `vram_gb`, `boost_clock_ghz`, …), one per row |
| orders.customer_id / address_id, addresses.customer_id, payments / shipments.order_id | relationships instead of foreign keys |

Every product also has its category as a label (`:CPU`, `:GPU`, `:Motherboard`, …), and
`COMPATIBLE_WITH` is derived from the specs; both are graph-native shortcuts, not extra data.

## Scenarios

[`scenarios.py`](scenarios.py) implements the 24 scenarios of
[`docs/scenarios.md`](../../docs/scenarios.md) in Cypher with the official `neo4j` driver. It has the
same `SCENARIOS` dict (`C1`…`D6`), the same `Scenario(name, run, setup, cleanup, params)` entries and the
same parameters as the SQL engines. `run(driver, params)` is the part to time.

Smoke test, which runs every scenario once and checks the graph is unchanged afterwards (node counts
per label, relationship counts and sums, product and order property aggregates):

```bash
python databases/neo4j/scenarios.py            # all 24
python databases/neo4j/scenarios.py --only R6,D3
```

### Differences from the relational scenarios

| ID | Graph version |
|----|---------------|
| C3, C5 | One statement per scenario creates the orders with `SHIPS_TO` the address, `CONTAINS` per item and a `Payment` node. |
| D3 | No FK cascade: one query deletes the customer, its addresses, orders, payments and shipments explicitly with `DETACH DELETE`; the `CONTAINS` relationships (items) go with the orders. |
| D4 | `DETACH DELETE` removes the product with its `STOCKED_BY` (inventory), `BELONGS_TO` and `MADE_BY` relationships. Specs are properties, so they go with the node. |
| D5, D6 | The orders are deleted together with their `Payment` and `Shipment` nodes. |
| R6 | Follows `COMPATIBLE_WITH {via: 'socket'}` relationships, built from matching sockets at generation time, instead of a join on attributes. |
| U3 | Sets a node property (`p.boost_clock_ghz`) instead of updating an attribute row. |
| U4 | Per item, picks the `STOCKED_BY` relationship to the lowest `supplierId` and lowers its `quantity`, floored at 0. |
| U5 | Sets the order status and creates a `Shipment` node with `HAS_SHIPMENT`. |
| U6 | One statement sets the order status and the status of the linked `Payment` node. |
