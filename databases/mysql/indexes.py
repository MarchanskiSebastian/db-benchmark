"""Secondary indexes of the index phase and EXPLAIN capture for MySQL.

InnoDB already indexes every foreign key column when the table is created (products.category_id,
products.brand_id, orders.customer_id, orders.address_id, order_items.product_id,
addresses.customer_id, inventory.supplier_id), so those exist in the "no index" phase too and
only the non-FK indexes of PostgreSQL's list are added here.

InnoDB silently drops its implicit FK index when a new index starts with the same column
(idx_products_category_price, idx_orders_customer_created) and refuses to drop the new one
while the FK needs it, so drop() puts the plain FK index back first.
"""

import time
from collections import namedtuple

import mysql.connector

from semistructured import execute, prepare

Index = namedtuple("Index", "name table definition scenarios fk_column", defaults=(None,))

INDEXES = [
    Index("idx_customers_last_name", "customers", "(last_name, created_at)", "R2, D2"),
    Index("idx_products_category_price", "products", "(category_id, price)", "R3", "category_id"),
    Index("idx_orders_customer_created", "orders", "(customer_id, created_at)", "R5", "customer_id"),
    Index("idx_orders_created", "orders", "(created_at)", "R4, D5, U6"),
    Index("idx_attributes_name_value", "product_attributes", "(name, value)", "R6"),
    Index("idx_specs_memory_type", "product_specs", "(memory_type)", "J1"),
    Index("idx_specs_vram", "product_specs", "(vram_gb)", "J2"),
]

MARKERS = {index.name: index.name for index in INDEXES}


def existing(conn):
    rows = execute(conn, "SELECT DISTINCT table_name, index_name FROM information_schema.statistics "
                         "WHERE table_schema = DATABASE()")
    return {(table, name) for table, name in rows}


def drop(conn):
    present = existing(conn)
    for index in INDEXES:
        if (index.table, index.name) not in present:
            continue
        if index.fk_column and (index.table, index.fk_column) not in present:
            execute(conn, f"CREATE INDEX {index.fk_column} ON {index.table} ({index.fk_column})")
        execute(conn, f"DROP INDEX {index.name} ON {index.table}")
    for table in sorted({index.table for index in INDEXES}):
        execute(conn, f"ANALYZE TABLE {table}")


def index_length(conn, table):
    """Size of the table's secondary indexes from fresh statistics (the bench user cannot read
    mysql.innodb_index_stats, so a new index's size is the difference before and after it)."""
    execute(conn, f"ANALYZE TABLE {table}")
    return execute(conn, "SELECT index_length FROM information_schema.tables "
                         "WHERE table_schema = DATABASE() AND table_name = %s", (table,))[0][0]


def create(conn):
    """Build every index from scratch; returns [{name, target, seconds, size_bytes}]."""
    prepare(conn)
    drop(conn)
    execute(conn, "SET SESSION information_schema_stats_expiry = 0")
    built = []
    for index in INDEXES:
        before = index_length(conn, index.table)
        start = time.perf_counter()
        execute(conn, f"CREATE INDEX {index.name} ON {index.table} {index.definition}")
        seconds = time.perf_counter() - start
        built.append({"name": index.name, "target": f"{index.table} {index.definition}", "seconds": seconds,
                      "size_bytes": index_length(conn, index.table) - before})
    return built


class ExplainCursor:
    """Runs EXPLAIN in place of each statement and records the plan."""

    def __init__(self, cursor, owner):
        self._cursor, self._owner, self._rows = cursor, owner, []

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def execute(self, sql, args=()):
        try:
            self._cursor.execute(self._owner.prefix + sql, args)
            self._rows = self._cursor.fetchall()
        except mysql.connector.Error:
            self._rows = []
        # The tree format does not cover every statement (e.g. DELETE); use the tabular one then.
        if not self._rows or "not executable" in str(self._rows[0][0]):
            self._cursor.execute("EXPLAIN " + sql, args)
            self._rows = self._cursor.fetchall()

    @property
    def with_rows(self):
        return True

    def fetchall(self):
        if len(self._cursor.column_names) == 1:
            text = "\n".join(str(row[0]) for row in self._rows)
        else:
            lines = [self._cursor.column_names, *self._rows]
            text = "\n".join(" | ".join("NULL" if v is None else str(v) for v in line) for line in lines)
        self._owner.plans.append(text)
        return self._rows


class ExplainConnection:
    def __init__(self, conn, analyze):
        self._conn, self.plans = conn, []
        # EXPLAIN ANALYZE executes the statement, so writes only get the estimated plan.
        self.prefix = "EXPLAIN ANALYZE " if analyze else "EXPLAIN FORMAT=TREE "

    def cursor(self):
        return ExplainCursor(self._conn.cursor(), self)


def explain(conn, scenario, params, analyze):
    proxy = ExplainConnection(conn, analyze)
    scenario.run(proxy, params)
    return "\n\n".join(proxy.plans)
