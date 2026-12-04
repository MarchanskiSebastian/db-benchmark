"""Check that every engine holds the same data: rows per table, counted in each engine's model.

Usage (from repo root, databases loaded):
    python -m benchmark.counts --size s [--engine postgres,mongodb]

The expected counts are the rows of data/<size>/relational/*.csv. Each engine's load.py has an
entity_counts(conn) that maps its model back to the 12 tables (documents and embedded array
entries in MongoDB, nodes, relationships and spec properties in Neo4j).
"""

import argparse
import sys

from generator.writers import TABLES

from .runner import ROOT, available_engines, engine_hooks, load_engine


def expected_counts(size):
    data = ROOT / "data" / size / "relational"
    counts = {}
    for table in TABLES:
        with open(data / f"{table}.csv", "rb") as f:
            counts[table] = sum(1 for _ in f) - 1
    return counts


def engine_counts(engine):
    _, load = load_engine(engine)
    hooks = engine_hooks(engine)
    conn = hooks.connect(load)
    try:
        return load.entity_counts(conn)
    finally:
        hooks.close(conn)


def compare(expected, actual):
    """Tables whose count differs from the expected one, per engine."""
    return {engine: [t for t in TABLES if counts[t] != expected[t]] for engine, counts in actual.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m benchmark.counts", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--size", required=True, type=str.lower, help="dataset size, reads data/<size>/relational")
    parser.add_argument("--engine", default=",".join(available_engines()),
                        help="comma-separated engines (default: all)")
    args = parser.parse_args(argv)

    engines = args.engine.lower().split(",")
    expected = expected_counts(args.size)
    actual = {engine: engine_counts(engine) for engine in engines}
    mismatches = compare(expected, actual)

    print(f"{'table':<20}{'expected':>12}" + "".join(f"{e:>12}" for e in engines))
    for table in TABLES:
        cells = "".join(f"{actual[e][table]:>12,}" for e in engines)
        flag = "  MISMATCH" if any(table in m for m in mismatches.values()) else ""
        print(f"{table:<20}{expected[table]:>12,}{cells}{flag}")
    bad = {e: m for e, m in mismatches.items() if m}
    for engine, tables in bad.items():
        print(f"{engine}: {', '.join(tables)} differ")
    print("All engines match" if not bad else "Counts differ")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
