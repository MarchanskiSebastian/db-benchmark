"""Semi-structured add-on: product specs as one JSON document per product.

prepare() builds product_specs from product_attributes (numbers stay numbers), untimed and
idempotent. InnoDB cannot index inside a JSON column directly, so the two filtered fields are
exposed as virtual generated columns, which the index phase indexes. J1 filters on an equality
inside the document, J2 on a numeric range.
"""

from collections import namedtuple

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))


def execute(conn, sql, args=()):
    cur = conn.cursor()
    cur.execute(sql, args)
    rows = cur.fetchall() if cur.with_rows else cur.rowcount
    cur.close()
    return rows


def prepare(conn):
    exists = execute(conn, "SELECT COUNT(*) FROM information_schema.tables "
                           "WHERE table_schema = DATABASE() AND table_name = 'product_specs'")[0][0]
    if exists:
        return False
    execute(conn, "CREATE TABLE product_specs ("
                  "product_id INT NOT NULL PRIMARY KEY, specs JSON NOT NULL, "
                  "memory_type VARCHAR(20) AS (specs ->> '$.memory_type') VIRTUAL, "
                  "vram_gb INT AS (specs ->> '$.vram_gb') VIRTUAL"
                  ") ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COLLATE = utf8mb4_0900_ai_ci")
    execute(conn, "INSERT INTO product_specs (product_id, specs) "
                  "SELECT product_id, JSON_OBJECTAGG(name, CASE WHEN value REGEXP '^-?[0-9]+(\\\\.[0-9]+)?$' "
                  "THEN CAST(value AS JSON) ELSE CAST(JSON_QUOTE(value) AS JSON) END) "
                  "FROM product_attributes GROUP BY product_id")
    execute(conn, "ANALYZE TABLE product_specs")
    return True


def j1(conn, p):
    return execute(conn, "SELECT p.id, p.name, p.price FROM product_specs s JOIN products p ON p.id = s.product_id "
                         "WHERE s.memory_type = %s ORDER BY p.price, p.id", (p["memory_type"],))


def j2(conn, p):
    return execute(conn, "SELECT p.id, p.name, p.price FROM product_specs s JOIN products p ON p.id = s.product_id "
                         "WHERE s.vram_gb >= %s ORDER BY p.price, p.id", (p["min_vram_gb"],))


SCENARIOS = {
    "J1": Scenario("Spec equality (JSON)", j1, params={"memory_type": "GDDR7"}),
    "J2": Scenario("Spec range (JSON)", j2, params={"min_vram_gb": 12}),
}
