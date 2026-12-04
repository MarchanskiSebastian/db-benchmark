"""CLI: python -m benchmark.dashboard [--host 127.0.0.1] [--port 8000]

Web page to pick engines and scenarios, run them and compare the timings. See benchmark/README.md.
"""

import argparse

from .server import serve


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m benchmark.dashboard", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    serve(args.host, args.port)


if __name__ == "__main__":
    main()
