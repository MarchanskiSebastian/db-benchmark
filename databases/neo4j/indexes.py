"""Secondary indexes of the index phase and PROFILE / EXPLAIN capture for Neo4j.

The id uniqueness constraints from load.py (the primary key counterpart) stay in both phases.
Relationships are stored as pointers between nodes, so joins need no FK indexes; the indexes
here are range indexes on the properties the scenarios filter or sort on.
"""

import time
from collections import namedtuple

Index = namedtuple("Index", "name label property scenarios")

INDEXES = [
    Index("idx_customer_last_name", "Customer", "last_name", "R2, D2"),
    Index("idx_product_price", "Product", "price", "R3"),
    Index("idx_category_name", "Category", "name", "R3, U2"),
    Index("idx_brand_name", "Brand", "name", "U2"),
    Index("idx_order_created", "Order", "created_at", "R4, D5, U6"),
    Index("idx_gpu_memory_type", "GPU", "memory_type", "J1"),
    Index("idx_gpu_vram", "GPU", "vram_gb", "J2"),
]

# Index operators print the label and property, not the index name.
MARKERS = {index.name: f":{index.label}({index.property}" for index in INDEXES}


def drop(driver):
    for index in INDEXES:
        driver.execute_query(f"DROP INDEX {index.name} IF EXISTS")


def create(driver):
    """Build every index from scratch; returns [{name, target, seconds, size_bytes}].

    Neo4j populates an index in the background, so the time includes waiting for it to be ONLINE.
    It reports no per-index size, so size_bytes stays empty.
    """
    drop(driver)
    built = []
    for index in INDEXES:
        start = time.perf_counter()
        driver.execute_query(f"CREATE INDEX {index.name} FOR (n:{index.label}) ON (n.{index.property})")
        driver.execute_query(f"CALL db.awaitIndex('{index.name}', 600)")
        built.append({"name": index.name, "target": f":{index.label}({index.property})",
                      "seconds": time.perf_counter() - start, "size_bytes": None})
    return built


def format_plan(plan, depth=0):
    args = plan.get("args", {})
    stats = []
    for key, label in (("EstimatedRows", "est"), ("Rows", "rows"), ("DbHits", "db hits")):
        value = args.get(key, plan.get(key[0].lower() + key[1:]))
        if value is not None:
            stats.append(f"{label} {round(value) if isinstance(value, float) else value}")
    details = args.get("Details", "")
    line = f"{'  ' * depth}+{plan['operatorType']}  {details}  ({', '.join(stats)})"
    return "\n".join([line, *(format_plan(child, depth + 1) for child in plan.get("children", []))])


class ExplainDriver:
    """Prefixes each query with PROFILE (reads) or EXPLAIN (writes, not executed)."""

    def __init__(self, driver, analyze):
        self._driver, self.plans = driver, []
        self.prefix = "PROFILE " if analyze else "EXPLAIN "

    def execute_query(self, query, params=None, **kwargs):
        result = self._driver.execute_query(self.prefix + query, params, **kwargs)
        plan = result.summary.profile or result.summary.plan
        self.plans.append(format_plan(plan))
        return result


def explain(driver, scenario, params, analyze):
    proxy = ExplainDriver(driver, analyze)
    scenario.run(proxy, params)
    return "\n\n".join(proxy.plans)
