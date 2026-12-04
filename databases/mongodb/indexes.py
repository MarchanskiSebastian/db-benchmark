"""Secondary indexes of the index phase and explain() capture for MongoDB.

Only the default _id index exists after loading. There are no foreign keys: items, payment and
shipment are embedded in orders, so the SQL FK indexes on child tables have no counterpart.
"""

import json
import time
from collections import namedtuple

Index = namedtuple("Index", "name collection keys scenarios")

INDEXES = [
    Index("idx_customers_last_name", "customers", [("last_name", 1), ("created_at", 1)], "R2, D2"),
    Index("idx_products_category_price", "products", [("category.name", 1), ("price", 1)], "R3"),
    Index("idx_products_brand_category", "products", [("brand.name", 1), ("category.name", 1)], "U2"),
    Index("idx_products_socket", "products", [("specs.socket", 1)], "R6"),
    Index("idx_orders_customer_created", "orders", [("customer_id", 1), ("created_at", -1)], "R5, D3"),
    Index("idx_orders_created", "orders", [("created_at", 1)], "R4, D5, U6"),
    Index("idx_specs_memory_type", "products", [("specs.memory_type", 1)], "J1"),
    Index("idx_specs_vram", "products", [("specs.vram_gb", 1)], "J2"),
]

# Quoted, the name appears in IXSCAN stages and in a $lookup's indexesUsed.
MARKERS = {index.name: f'"{index.name}"' for index in INDEXES}


def drop(db):
    for index in INDEXES:
        if index.name in db[index.collection].index_information():
            db[index.collection].drop_index(index.name)


def index_sizes(db, collection):
    stats = next(db[collection].aggregate([{"$collStats": {"storageStats": {}}}]))
    return stats["storageStats"]["indexSizes"]


def create(db):
    """Build every index from scratch; returns [{name, target, seconds, size_bytes}]."""
    drop(db)
    built = []
    for index in INDEXES:
        start = time.perf_counter()
        db[index.collection].create_index(index.keys, name=index.name)
        built.append({"name": index.name, "target": f"{index.collection} {dict(index.keys)}",
                      "seconds": time.perf_counter() - start})
    for row, index in zip(built, INDEXES):
        row["size_bytes"] = index_sizes(db, index.collection).get(index.name)
    return built


class ExplainCursor:
    """Stands in for a find() cursor; iterating it runs the explain command instead."""

    def __init__(self, collection, filter, projection):
        self._collection = collection
        self._command = {"find": collection.name, "filter": filter or {}}
        if projection:
            self._command["projection"] = projection

    def sort(self, keys):
        self._command["sort"] = dict(keys)
        return self

    def limit(self, n):
        self._command["limit"] = n
        return self

    def __iter__(self):
        self._collection.explain(self._command)
        return iter(())


class Written:
    modified_count = deleted_count = 0


class ExplainCollection:
    def __init__(self, db, name, owner):
        self._db, self.name, self._owner = db, name, owner

    def explain(self, command):
        # For updates and deletes executionStats reports the would-be work without applying it.
        result = self._db.command("explain", command, verbosity="executionStats")
        for key in ("$clusterTime", "operationTime", "ok", "serverParameters", "command"):
            result.pop(key, None)
        self._owner.plans.append(json.dumps(result, indent=1, default=str))

    def find(self, filter=None, projection=None):
        return ExplainCursor(self, filter, projection)

    def find_one(self, filter=None, projection=None):
        return self.find(filter, projection).limit(1)

    def aggregate(self, pipeline):
        self.explain({"aggregate": self.name, "pipeline": pipeline, "cursor": {}})
        return iter(())

    def update_many(self, filter, update):
        self.explain({"update": self.name, "updates": [{"q": filter, "u": update, "multi": True}]})
        return Written()

    def delete_many(self, filter):
        self.explain({"delete": self.name, "deletes": [{"q": filter, "limit": 0}]})
        return Written()


class ExplainDatabase:
    def __init__(self, db):
        self._db, self.plans = db, []

    def __getattr__(self, name):
        return ExplainCollection(self._db, name, self)

    def __getitem__(self, name):
        return ExplainCollection(self._db, name, self)


def explain(db, scenario, params, analyze):
    proxy = ExplainDatabase(db)
    scenario.run(proxy, params)
    return "\n\n".join(proxy.plans)
