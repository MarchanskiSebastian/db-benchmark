"""Semi-structured add-on: queries on the schema-free spec properties of :GPU nodes.

Specs are already node properties that only some products have (numbers stay numbers), so
prepare() has nothing to build. J1 filters on an equality, J2 on a numeric range.
"""

from collections import namedtuple

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))


def read(driver, query, **params):
    return driver.execute_query(query, params).records


def prepare(driver):
    return False


def j1(driver, p):
    return read(driver, "MATCH (p:GPU) WHERE p.memory_type = $memory_type "
                        "RETURN p.productId AS id, p.name, p.price ORDER BY p.price, id", **p)


def j2(driver, p):
    return read(driver, "MATCH (p:GPU) WHERE p.vram_gb >= $min_vram_gb "
                        "RETURN p.productId AS id, p.name, p.price ORDER BY p.price, id", **p)


SCENARIOS = {
    "J1": Scenario("Spec equality (JSON)", j1, params={"memory_type": "GDDR7"}),
    "J2": Scenario("Spec range (JSON)", j2, params={"min_vram_gb": 12}),
}
