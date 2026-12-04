# MongoDB 7

All commands run from the repo root with the virtualenv active (`pip install -r requirements.txt`)
and a `.env` copied from `.env.example`.

## Start

```bash
docker compose -f databases/mongodb/docker-compose.yml --env-file .env up -d
docker inspect -f '{{.State.Health.Status}}' bench-mongodb   # wait for "healthy"
```

The container gets the shared limits from `.env` (`DB_CPUS`, `DB_MEMORY`) and a 2 GB WiredTiger
cache (like the MySQL buffer pool and the Neo4j page cache).

It runs as a **single-node replica set** (`rs0`), because multi-document transactions (C5, U4, U6,
D3) don't work on a standalone server. With auth on, a replica set needs a key file, so the
entrypoint generates one in the `mongodb_config` volume on first start, and the healthcheck runs
`rs.initiate()` once. The container is healthy when the node is primary. Clients connect with
`directConnection=True`, so the member name `localhost:27017` doesn't have to resolve on the host.

## Load

```bash
python -m generator --size s --out data/s --seed 42    # if data/s does not exist yet
python databases/mongodb/load.py --size s
```

`load.py` drops the collections, reads `data/<size>/mongo/*.ndjson` (Extended JSON dates become
BSON dates) and inserts them with unordered `insertMany` in batches of 10,000. It also loads the
small `categories` and `brands` collections from `data/<size>/relational/`, which C4 / D4 use to
embed a category and brand. `python -m benchmark.counts` checks that the documents and their
embedded arrays add up to the same rows per table as SQL. It prints parse and insert time per collection and compares document
counts with the input files (exits non-zero on a mismatch).

Only the default `_id` index exists after the load. Secondary indexes are built by `indexes.py` in the index phase (see `docs/indexing.md`).
Unlike InnoDB, MongoDB doesn't index reference fields on its own, so `orders.customer_id` (R5, D3)
is a collection scan in the "before" state.

### Measured import times

On a 4-vCPU cloud container with `DB_CPUS=2`, `DB_MEMORY=4g`, MongoDB 7.0, pymongo 4.

| Size | Documents | Insert time | Total (parse + insert) |
|------|-----------|-------------|------------------------|
| S | 5,076 | 0.1 s | 0.13 s |
| M | 227,581 | 2.7 s | 5.1 s |

At M, `orders` takes 2.4 s to insert (200,000 documents with 500,000 embedded items) and about as
long to parse in Python.

## Document model

```
products   { _id, sku, name, category: {id, name}, brand: {id, name}, price, release_date,
             specs: {<category-specific fields>},
             stock: [{supplier_id, warehouse, quantity, updated_at}] }
customers  { _id, first_name, last_name, email, phone, created_at,
             addresses: [{address_id, street, city, postal_code, country, is_default}] }
orders     { _id, customer_id, address_id, status, total_amount, created_at,
             items: [{item_id, product_id, quantity, unit_price}],
             payment: {payment_id, method, status, amount, paid_at},
             shipment: {shipment_id, carrier, tracking_number, shipped_at, delivered_at} | null }
suppliers  { _id, name, email, country }
categories { _id, name }
brands     { _id, name, country }
```

The 12 relational tables map to 6 collections: everything a document "owns" (addresses, specs,
stock, items, payment, shipment) is embedded, and shared entities (products, suppliers) are
referenced by id, so no table's data is copied. The only copies are category and brand names in
products, small immutable lookup values. Money is stored as doubles, as the
generator writes it.

## Scenarios

[`scenarios.py`](scenarios.py) implements the 24 scenarios of
[`docs/scenarios.md`](../../docs/scenarios.md) with pymongo. It has the same `SCENARIOS` dict
(`C1`…`D6`), the same `Scenario(name, run, setup, cleanup, params)` entries and the same parameters as
the other engines. `run(db, params)` is the part to time, where `db` is the `store` database.

Smoke test, which runs every scenario once and checks the database is unchanged afterwards
(document count and `dbHash` of every collection before and after each scenario):

```bash
python databases/mongodb/scenarios.py            # all 24
python databases/mongodb/scenarios.py --only R6,D3
```

### Differences from the relational scenarios

| ID | Document version |
|----|------------------|
| C2 | One `insertMany` of 1000 documents, no transaction. |
| C3, C6, U5 | One single-document write (items and payment, addresses, shipment are embedded), atomic without a transaction. |
| C3, C5 | The run reads the current prices of the products first, then inserts the order documents. |
| C4, D4 | The run reads the category and brand from the reference collections and embeds them. Specs are a nested `specs` document and stock an embedded array, so D4 is a single `deleteOne`. |
| C5, U4, U6, D3 | Multi-document transaction (`session.with_transaction`). |
| R1 | No join: category and brand names are embedded in the product. |
| R4, R5 | Items reference products by id, so the product name comes from a `$lookup` on `products` (R4 after `$limit`, R5 per item, one row per item like SQL). |
| R6 | One aggregation: the CPU's `specs.socket` feeds a `$lookup` on `products` for motherboards with the same socket. |
| U2 | `updateMany` with a pipeline update (`$round` of `price × factor`). |
| U3 | `$set` on the nested field `specs.boost_clock_ghz`. |
| U4 | Reads the order's items, then one `bulkWrite` with a pipeline update per product that lowers the `stock` entry with the lowest `supplier_id`, floored at 0. |
| U6 | Payment is embedded, so one `updateMany` sets both `status` and `payment.status`. |
| D3 | No cascade across collections: the transaction deletes the customer's orders and then the customer (addresses are embedded). |
| D5 | `deleteMany` on `orders`; items, payment and shipment go with the documents. |
