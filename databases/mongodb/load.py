"""Load the generator's NDJSON documents into MongoDB with insertMany.

Usage (from repo root, container healthy):
    python databases/mongodb/load.py --size s

Drops and reloads suppliers, products, customers and orders from data/<size>/mongo/ (items,
payment and shipment embedded in orders, addresses in customers, specs and stock in products),
plus the small categories and brands reference collections from data/<size>/relational/. Only
the default _id index exists afterwards; secondary indexes belong to the index phase.
"""

import argparse
import csv
import json
import os
import time
from datetime import datetime
from pathlib import Path

from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[2]
COLLECTIONS = ["suppliers", "products", "customers", "orders"]
BATCH = 10_000


def env():
    values = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    values.update({k: v for k, v in os.environ.items() if k.startswith("MONGO_")})
    return values


def connect():
    """The store database. Its .client starts sessions for multi-document transactions."""
    e = env()
    client = MongoClient(
        host=e.get("MONGO_HOST", "127.0.0.1"), port=int(e.get("MONGO_PORT", 27017)),
        username=e["MONGO_INITDB_ROOT_USERNAME"], password=e["MONGO_INITDB_ROOT_PASSWORD"],
        authSource="admin",
        # Single-node replica set whose member is called localhost:27017 inside the container;
        # a direct connection skips discovery, so the port mapping on the host doesn't matter.
        directConnection=True,
    )
    return client[e.get("MONGO_DB", "store")]


def _dates(obj):
    # Extended JSON (relaxed) dates: {"$date": "2025-09-05T08:59:28Z"}, stored as UTC datetimes.
    if len(obj) == 1 and "$date" in obj:
        return datetime.fromisoformat(obj["$date"].removesuffix("Z"))
    return obj


def documents(path):
    decode = json.JSONDecoder(object_hook=_dates).decode
    with open(path, encoding="utf-8") as f:
        batch = []
        for line in f:
            batch.append(decode(line))
            if len(batch) == BATCH:
                yield batch
                batch = []
        if batch:
            yield batch


def csv_documents(path, fields):
    """Reference rows (categories, brands) as {_id, ...} documents."""
    with open(path, newline="", encoding="utf-8") as f:
        return [{"_id": int(row["id"]), **{k: row[k] for k in fields}} for row in csv.DictReader(f)]


def lines(path):
    with open(path, "rb") as f:
        return sum(1 for _ in f)


def _total(collection, expression):
    rows = list(collection.aggregate([{"$group": {"_id": None, "n": {"$sum": expression}}}]))
    return rows[0]["n"] if rows else 0


def entity_counts(db):
    """Rows each of the 12 tables would have, counted from documents and embedded arrays."""
    return {
        "customers": db.customers.count_documents({}),
        "addresses": _total(db.customers, {"$size": "$addresses"}),
        "categories": db.categories.count_documents({}),
        "brands": db.brands.count_documents({}),
        "suppliers": db.suppliers.count_documents({}),
        "products": db.products.count_documents({}),
        "product_attributes": _total(db.products, {"$size": {"$objectToArray": "$specs"}}),
        "inventory": _total(db.products, {"$size": "$stock"}),
        "orders": db.orders.count_documents({}),
        "order_items": _total(db.orders, {"$size": "$items"}),
        "payments": db.orders.count_documents({"payment": {"$type": "object"}}),
        "shipments": db.orders.count_documents({"shipment": {"$type": "object"}}),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--size", default="s", help="dataset size, reads data/<size>/mongo")
    args = parser.parse_args()
    data = ROOT / "data" / args.size

    db = connect()
    for name in ["categories", "brands", *COLLECTIONS]:
        db.drop_collection(name)

    print(f"Loading {data / 'mongo'}")
    timings, expected = {}, {}
    total = time.perf_counter()
    for name, fields in (("categories", ["name"]), ("brands", ["name", "country"])):
        path = data / "relational" / f"{name}.csv"
        docs = csv_documents(path, fields)
        start = time.perf_counter()
        db[name].insert_many(docs)
        timings[name] = (0.0, time.perf_counter() - start)
        expected[name] = len(docs)
    for name in COLLECTIONS:
        path = data / "mongo" / f"{name}.ndjson"
        parse = insert = 0.0
        start = time.perf_counter()
        for batch in documents(path):
            parsed = time.perf_counter()
            # Unordered lets the server apply a batch without stopping at the first error,
            # the fastest insertMany mode; any error still raises BulkWriteError.
            db[name].insert_many(batch, ordered=False)
            done = time.perf_counter()
            parse += parsed - start
            insert += done - parsed
            start = done
        timings[name] = (parse, insert)
        expected[name] = lines(path)
    total = time.perf_counter() - total

    ok = True
    print(f"{'collection':<14}{'documents':>12}{'expected':>12}{'parse s':>10}{'insert s':>10}")
    for name, (parse, insert) in timings.items():
        count = db[name].estimated_document_count()
        ok &= count == expected[name]
        print(f"{name:<14}{count:>12,}{expected[name]:>12,}{parse:>10.2f}{insert:>10.2f}"
              f"{'' if count == expected[name] else '  MISMATCH'}")
    insert_total = sum(insert for _, insert in timings.values())
    print(f"{'insert total':<38}{insert_total:>20.2f}")
    print(f"{'total (parse + insert)':<38}{total:>20.2f}")
    db.client.close()
    if not ok:
        raise SystemExit("Document counts do not match the generator output")


if __name__ == "__main__":
    main()
