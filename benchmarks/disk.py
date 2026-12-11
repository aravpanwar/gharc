"""Disk benchmark: peak temporary disk during a real run, by worker count.

gharc downloads each in-flight hour to its own temporary file, so peak local
disk scales with the worker count rather than with the window. This runs the
same 6-hour window with one worker and with four, writing resumable JSONL,
and samples a temporary folder used by this run alone every 20 ms, so other
programs' files are never counted. It also reports any temporary file gharc
failed to delete.
"""
from datetime import datetime

from gharc.utils import setup_logging

from _common import measure_run, new_run_dir, print_run, write_summary

START = datetime(2024, 1, 1, 0)
END = datetime(2024, 1, 1, 6)
REPOS = ["apache/spark"]
WORKER_CONFIGS = [1, 4]


def main():
    setup_logging()
    run_dir = new_run_dir("disk")
    print(f"Window: {START} to {END}, repos {REPOS}, results in {run_dir}")

    runs = []
    for workers in WORKER_CONFIGS:
        name = f"w{workers}"
        print(f"\n--- {name} ---")
        runs.append(measure_run(run_dir, name, START, END, REPOS, workers, ".jsonl"))
        print_run(runs[-1])

    path = write_summary(run_dir, "disk", runs)
    print(f"\nSummary: {path}")


if __name__ == "__main__":
    main()
