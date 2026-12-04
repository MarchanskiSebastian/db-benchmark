"""Semi-structured add-on: product specs as one JSONB document per product.

prepare() builds product_specs from product_attributes (numbers stay numbers), untimed and
idempotent. J1 filters on an equality inside the document, J2 on a numeric range.
"""

from collections import namedtuple

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))

NUMBER = r"^-?[0-9]+(\.[0-9]+)?$"


def execute(conn, sql, args=()):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall() if cur.description else cur.rowcount


def prepare(conn):
    if execute(conn, "SELECT to_regclass('product_specs') IS NOT NULL")[0][0]:
        return False
    execute(conn, "CREATE TABLE product_specs (product_id INTEGER PRIMARY KEY, specs JSONB NOT NULL)")
    execute(conn, "INSERT INTO product_specs SELECT product_id, jsonb_object_agg(name, CASE WHEN value ~ %s "
                  "THEN to_jsonb(value::numeric) ELSE to_jsonb(value) END) FROM product_attributes GROUP BY product_id",
            (NUMBER,))
    execute(conn, "VACUUM (ANALYZE) product_specs")
    return True


def j1(conn, p):
    return execute(conn, "SELECT p.id, p.name, p.price FROM product_specs s JOIN products p ON p.id = s.product_id "
                         "WHERE s.specs @> jsonb_build_object('memory_type', %s::text) ORDER BY p.price, p.id",
                   (p["memory_type"],))


def j2(conn, p):
    return execute(conn, "SELECT p.id, p.name, p.price FROM product_specs s JOIN products p ON p.id = s.product_id "
                         "WHERE (s.specs ->> 'vram_gb')::int >= %s ORDER BY p.price, p.id", (p["min_vram_gb"],))


SCENARIOS = {
    "J1": Scenario("Spec equality (JSON)", j1, params={"memory_type": "GDDR7"}),
    "J2": Scenario("Spec range (JSON)", j2, params={"min_vram_gb": 12}),
}
