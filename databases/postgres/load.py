"""Bulk-load the generator's relational CSVs into PostgreSQL.

Usage (from repo root, container running):
    python databases/postgres/load.py --size s
"""

import argparse
import os
import time
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = Path(__file__).with_name("schema.sql")

# Parents before children, so the order also works when FK checks stay on.
TABLES = {
    "customers": ["id", "first_name", "last_name", "email", "phone", "created_at"],
    "addresses": ["id", "customer_id", "street", "city", "postal_code", "country", "is_default"],
    "categories": ["id", "name"],
    "brands": ["id", "name", "country"],
    "suppliers": ["id", "name", "email", "country"],
    "products": ["id", "sku", "name", "category_id", "brand_id", "price", "release_date"],
    "product_attributes": ["product_id", "name", "value"],
    "inventory": ["product_id", "supplier_id", "warehouse", "quantity", "updated_at"],
    "orders": ["id", "customer_id", "address_id", "status", "total_amount", "created_at"],
    "order_items": ["id", "order_id", "product_id", "quantity", "unit_price"],
    "payments": ["id", "order_id", "method", "status", "amount", "paid_at"],
    "shipments": ["id", "order_id", "carrier", "tracking_number", "shipped_at", "delivered_at"],
}


def env():
    values = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    values.update({k: v for k, v in os.environ.items() if k.startswith("POSTGRES_")})
    return values


def connect(autocommit=True):
    e = env()
    conn = psycopg2.connect(
        host=e.get("POSTGRES_HOST", "127.0.0.1"), port=int(e.get("POSTGRES_PORT", 5432)),
        user=e["POSTGRES_USER"], password=e["POSTGRES_PASSWORD"], dbname=e["POSTGRES_DB"],
    )
    conn.autocommit = autocommit
    return conn


def copy_statement(table):
    # CSV mode reads an unquoted empty field as NULL, '1'/'0' as booleans and CRLF line ends.
    return f"COPY {table} ({', '.join(TABLES[table])}) FROM STDIN WITH (FORMAT csv, HEADER true, ENCODING 'UTF8')"


def csv_rows(path):
    with open(path, "rb") as f:
        return sum(1 for _ in f) - 1


def entity_counts(conn):
    """Rows per table, the shared yardstick of benchmark/counts.py."""
    cur = conn.cursor()
    counts = {}
    for table in TABLES:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        counts[table] = cur.fetchone()[0]
    cur.close()
    return counts

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--size", default="s", help="dataset size, reads data/<size>/relational")
    parser.add_argument("--data", type=Path, help="CSV directory (overrides --size)")
    args = parser.parse_args()
    data = args.data or ROOT / "data" / args.size / "relational"

    conn = connect()
    cur = conn.cursor()
    cur.execute(SCHEMA.read_text())

    print(f"Loading {data}")
    # 'replica' skips the FK triggers during the load (like FOREIGN_KEY_CHECKS = 0 in MySQL).
    # It needs a superuser, which POSTGRES_USER is in the official image; otherwise checks stay on.
    try:
        cur.execute("SET session_replication_role = replica")
    except psycopg2.errors.InsufficientPrivilege:
        print("Not a superuser: loading with foreign key checks on")
    total = time.perf_counter()
    timings = {}
    for table in TABLES:
        start = time.perf_counter()
        with open(data / f"{table}.csv", encoding="utf-8") as f:
            cur.copy_expert(copy_statement(table), f)
        timings[table] = time.perf_counter() - start
    cur.execute("SET session_replication_role = DEFAULT")
    total = time.perf_counter() - total

    ok = True
    print(f"{'table':<20}{'rows':>12}{'expected':>12}{'seconds':>10}")
    for table, seconds in timings.items():
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        rows = cur.fetchone()[0]
        expected = csv_rows(data / f"{table}.csv")
        ok &= rows == expected
        print(f"{table:<20}{rows:>12,}{expected:>12,}{seconds:>10.2f}{'' if rows == expected else '  MISMATCH'}")
    print(f"{'total':<44}{total:>10.2f}")

    # VACUUM sets the visibility map (index-only scans) and hint bits, so the first benchmark run
    # does not pay for them; ANALYZE gives the planner statistics, like ANALYZE TABLE in MySQL.
    start = time.perf_counter()
    cur.execute("VACUUM (ANALYZE) " + ", ".join(TABLES))
    print(f"VACUUM ANALYZE: {time.perf_counter() - start:.2f}s")
    conn.close()
    if not ok:
        raise SystemExit("Row counts do not match the generator output")


if __name__ == "__main__":
    main()
