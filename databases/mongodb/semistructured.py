"""Semi-structured add-on: queries on the nested products.specs document.

Specs are already embedded per product (numbers stay numbers), so prepare() has nothing to
build. J1 filters on an equality inside the document, J2 on a numeric range.
"""

from collections import namedtuple

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))

FIELDS = {"name": 1, "price": 1}
ORDER = [("price", 1), ("_id", 1)]


def prepare(db):
    return False


def j1(db, p):
    return list(db.products.find({"specs.memory_type": p["memory_type"]}, FIELDS).sort(ORDER))


def j2(db, p):
    return list(db.products.find({"specs.vram_gb": {"$gte": p["min_vram_gb"]}}, FIELDS).sort(ORDER))


SCENARIOS = {
    "J1": Scenario("Spec equality (JSON)", j1, params={"memory_type": "GDDR7"}),
    "J2": Scenario("Spec range (JSON)", j2, params={"min_vram_gb": 12}),
}
