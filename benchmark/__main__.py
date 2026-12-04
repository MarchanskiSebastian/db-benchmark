"""CLI, from the repo root:

    python -m benchmark --engine mysql --size s [--only C1,R4] [--runs 5] [--indexed] [--plans]
    python -m benchmark all --size s [--engine postgres,mysql] [--runs 5] [--workers 1,4,16]
    python -m benchmark aggregate
    python -m benchmark concurrency --engine mysql --size s [--indexed] [--workers 1,4,16]

The first form runs one phase (indexes dropped, or built with --indexed) and writes one CSV row
per run to results/raw/. `all` runs the whole study: both phases with plans for every engine,
then aggregate. `aggregate` turns results/ into summary tables, the hypothesis check and charts.
See benchmark/README.md.
"""

import argparse
import sys
from pathlib import Path

from .runner import ROOT, available_engines, benchmark, prime

SIZES = ("s", "m", "l", "xl")
RESULTS = ROOT / "results"


def common(parser, engine_required=True):
    parser.add_argument("--engine", required=engine_required,
                        help=f"comma-separated engines, from: {', '.join(available_engines())}")
    parser.add_argument("--size", required=True, type=str.lower, choices=SIZES,
                        help="size of the loaded dataset, written to the dataset_size column")
    parser.add_argument("--only", help="comma-separated scenario ids (default: all)")
    parser.add_argument("--warmup", type=int, default=1,
                        help="untimed runs per scenario before the measured ones (default: 1)")
    parser.add_argument("--out", type=Path, default=RESULTS / "raw", help="output directory")


def engines(args):
    return args.engine.lower().split(",") if args.engine else available_engines()


def ids(args):
    return args.only.upper().split(",") if args.only else None


def workers(text):
    return [int(n) for n in text.split(",")]


def run_phase(argv):
    parser = argparse.ArgumentParser(prog="python -m benchmark", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    common(parser)
    parser.add_argument("--runs", type=int, default=5, help="runs per scenario (default: 5)")
    parser.add_argument("--indexed", action="store_true",
                        help="build the secondary indexes first and label the rows indexed=true "
                             "(without it the indexes are dropped first)")
    parser.add_argument("--keep-indexes", action="store_true",
                        help="leave the indexes as they are and only label the rows")
    parser.add_argument("--plans", action="store_true", help="capture query plans to results/plans/ first")
    parser.add_argument("--check", action="store_true",
                        help="compare the engine's fingerprint() before and after, to catch leftover state")
    args = parser.parse_args(argv)
    if args.runs < 1 or args.warmup < 0:
        parser.error("--runs must be at least 1 and --warmup at least 0")

    failed = False
    for engine in engines(args):
        path, failures = benchmark(engine, args.size, ids(args), args.runs, args.indexed, args.out, args.check,
                                   args.warmup, index_change=not args.keep_indexes, plans=args.plans)
        if failures:
            failed = True
            print(f"{engine}: failed {', '.join(failures)}")
        print(f"Wrote {path}\n")
    return 1 if failed else 0


def run_all(argv):
    parser = argparse.ArgumentParser(prog="python -m benchmark all",
                                     description="Both index phases with plans for every engine, then aggregate.")
    common(parser, engine_required=False)
    parser.add_argument("--runs", type=int, default=5, help="runs per scenario (default: 5)")
    parser.add_argument("--workers", type=workers,
                        help="also run the concurrency test with these worker counts, e.g. 1,4,16")
    parser.add_argument("--duration", type=float, default=10, help="seconds per concurrency step (default: 10)")
    parser.add_argument("--prime", type=int, default=3,
                        help="untimed rounds of every scenario before the first phase (default: 3)")
    args = parser.parse_args(argv)

    from . import aggregate, concurrency

    failed = []
    for engine in engines(args):
        if args.prime:
            prime(engine, ids(args), args.prime)
        for indexed in (False, True):
            _, failures = benchmark(engine, args.size, ids(args), args.runs, indexed, args.out, check=True,
                                    warmup=args.warmup, plans=True)
            failed += [f"{engine}/{'indexed' if indexed else 'noindex'}/{sid}" for sid in failures]
            if args.workers:
                concurrency.run(engine, args.size, indexed, args.workers, args.duration, ids(args),
                                RESULTS / "concurrency", index_change=False)
            print()
    aggregate.main([])
    if failed:
        print(f"Failed: {', '.join(failed)}")
    return 1 if failed else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv else ""
    if command == "all":
        code = run_all(argv[1:])
    elif command == "aggregate":
        from . import aggregate
        code = aggregate.main(argv[1:])
    elif command == "concurrency":
        from . import concurrency
        code = concurrency.main(argv[1:])
    else:
        code = run_phase(argv)
    sys.exit(code)


if __name__ == "__main__":
    main()
