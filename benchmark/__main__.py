"""CLI: python -m benchmark --engine mysql --size s [--only C1,R4] [--runs 3] [--warmup 1] [--indexed]

Runs the scenarios of databases/<engine>/scenarios.py against a running, loaded database and
writes one CSV row per run to results/raw/. See benchmark/README.md.
"""

import argparse
import sys
from pathlib import Path

from .runner import ROOT, available_engines, benchmark

SIZES = ("s", "m", "l", "xl")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m benchmark", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", required=True,
                        help=f"comma-separated engines, from: {', '.join(available_engines())}")
    parser.add_argument("--size", required=True, type=str.lower, choices=SIZES,
                        help="size of the loaded dataset, written to the dataset_size column")
    parser.add_argument("--only", help="comma-separated scenario ids (default: all)")
    parser.add_argument("--runs", type=int, default=3, help="runs per scenario (default: 3)")
    parser.add_argument("--warmup", type=int, default=1,
                        help="untimed runs per scenario before the measured ones (default: 1)")
    parser.add_argument("--indexed", action="store_true",
                        help="label the rows indexed=true (run after the index phase)")
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "raw", help="output directory")
    parser.add_argument("--check", action="store_true",
                        help="compare the engine's fingerprint() before and after, to catch leftover state")
    args = parser.parse_args(argv)
    if args.runs < 1 or args.warmup < 0:
        parser.error("--runs must be at least 1 and --warmup at least 0")

    ids = args.only.upper().split(",") if args.only else None
    failed = False
    for engine in args.engine.lower().split(","):
        path, failures = benchmark(engine, args.size, ids, args.runs, args.indexed, args.out, args.check,
                                   args.warmup)
        if failures:
            failed = True
            print(f"{engine}: failed {', '.join(failures)}")
        print(f"Wrote {path}\n")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
