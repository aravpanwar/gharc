"""Throughput benchmark: how fast does gharc get through hours of GHArchive?

Runs the same 6-hour window with one worker and with four, writing Parquet,
and records wall-clock time, peak RSS, peak temporary disk and an event
fingerprint for each run. With --repeats N each configuration runs N times,
interleaved, so a change in connection speed affects every configuration
alike; compare runs or invocations with compare.py.
"""
import argparse
from datetime import datetime

from gharc.utils import setup_logging

from _common import measure_run, new_run_dir, print_run, write_summary

START = datetime(2024, 1, 1, 0)
END = datetime(2024, 1, 1, 6)
REPOS = ["apache/spark"]
WORKER_CONFIGS = [1, 4]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeats", type=int, default=1,
                        help="run each worker configuration this many times")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("expected --repeats of at least 1")

    setup_logging()
    run_dir = new_run_dir("throughput")
    print(f"Window: {START} to {END}, repos {REPOS}, results in {run_dir}")

    runs = []
    for repeat in range(1, args.repeats + 1):
        for workers in WORKER_CONFIGS:
            name = f"w{workers}-r{repeat}"
            print(f"\n--- {name} ---")
            runs.append(measure_run(run_dir, name, START, END, REPOS, workers, ".parquet"))
            print_run(runs[-1])

    path = write_summary(run_dir, "throughput", runs, repeats=args.repeats)
    hashes = {run["content_sha256"] for run in runs}
    print(f"\nAll runs recovered identical events: {len(hashes) == 1}")
    print(f"Summary: {path}")


if __name__ == "__main__":
    main()
