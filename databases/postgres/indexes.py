"""Secondary indexes of the index phase and EXPLAIN capture for PostgreSQL.

PostgreSQL does not index foreign keys on its own, so the FK indexes InnoDB creates implicitly
are added here as well; see docs/indexing.md for the per-engine comparison.
"""

import time
from collections import namedtuple

from semistructured import execute, prepare

Index = namedtuple("Index", "name table definition scenarios")

INDEXES = [
    Index("idx_customers_last_name", "customers", "(last_name, created_at)", "R2, D2"),
    Index("idx_products_category_price", "products", "(category_id, price)", "R3, FK"),
    Index("idx_products_brand", "products", "(brand_id)", "U2, FK"),
    Index("idx_orders_customer_created", "orders", "(customer_id, created_at)", "R5, D3, FK"),
    Index("idx_orders_created", "orders", "(created_at)", "R4, D5, U6"),
    Index("idx_order_items_product", "order_items", "(product_id)", "R4, FK"),
    Index("idx_attributes_name_value", "product_attributes", "(name, value)", "R6"),
    Index("idx_addresses_customer", "addresses", "(customer_id)", "C6, D3, FK"),
    Index("idx_orders_address", "orders", "(address_id)", "FK"),
    Index("idx_inventory_supplier", "inventory", "(supplier_id)", "FK"),
    Index("idx_specs_gin", "product_specs", "USING gin (specs jsonb_path_ops)", "J1"),
    Index("idx_specs_vram", "product_specs", "(((specs ->> 'vram_gb')::int))", "J2"),
]


def drop(conn):
    for index in INDEXES:
        execute(conn, f"DROP INDEX IF EXISTS {index.name}")
    for table in sorted({index.table for index in INDEXES}):
        execute(conn, f"ANALYZE {table}")


def create(conn):
    """Build every index from scratch; returns [{name, target, seconds, size_bytes}]."""
    prepare(conn)
    drop(conn)
    built = []
    for index in INDEXES:
        start = time.perf_counter()
        execute(conn, f"CREATE INDEX {index.name} ON {index.table} {index.definition}")
        seconds = time.perf_counter() - start
        size = execute(conn, "SELECT pg_relation_size(%s::regclass)", (index.name,))[0][0]
        built.append({"name": index.name, "target": f"{index.table} {index.definition}", "seconds": seconds,
                      "size_bytes": size})
    for table in sorted({index.table for index in INDEXES}):
        execute(conn, f"ANALYZE {table}")
    return built


# Text that shows up in a plan when it uses the index.
MARKERS = {index.name: index.name for index in INDEXES}


class ExplainCursor:
    """Runs EXPLAIN in place of each statement and records the plan."""

    def __init__(self, cursor, owner):
        self._cursor, self._owner = cursor, owner

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._cursor.close()

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def execute(self, sql, args=()):
        self._cursor.execute(self._owner.prefix + sql, args)

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._owner.plans.append("\n".join(row[0] for row in rows))
        return rows


class ExplainConnection:
    def __init__(self, conn, analyze):
        self._conn, self.plans = conn, []
        # ANALYZE executes the statement, so writes only get the estimated plan.
        self.prefix = "EXPLAIN (ANALYZE, BUFFERS) " if analyze else "EXPLAIN "

    def cursor(self):
        return ExplainCursor(self._conn.cursor(), self)


def explain(conn, scenario, params, analyze):
    proxy = ExplainConnection(conn, analyze)
    scenario.run(proxy, params)
    return "\n\n".join(proxy.plans)
