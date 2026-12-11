"""Smoke test: pull one hour of GHArchive filtered to apache/spark.

Verifies the end-to-end pipeline on real data: download, gzip read, filter,
ParquetWriter, schema stability across event types, and that no temporary
download is left behind. Exits non-zero if any check fails.
"""
import json
import sys
from collections import Counter
from datetime import datetime

import pyarrow.parquet as pq

from gharc.utils import setup_logging

from _common import measure_run, new_run_dir, print_run, write_summary

START = datetime(2024, 1, 1, 0)
END = datetime(2024, 1, 1, 1)
REPOS = ["apache/spark"]


def main():
    setup_logging()
    run_dir = new_run_dir("smoke")
    run = measure_run(run_dir, "smoke", START, END, REPOS, workers=1, suffix=".parquet")

    table = pq.read_table(run_dir / "smoke.parquet")
    repos = {json.loads(r)["name"] for r in table.column("repo").to_pylist()}
    event_types = dict(Counter(table.column("type").to_pylist()))

    problems = []
    if run["event_count"] == 0:
        problems.append("expected at least one apache/spark event in the hour")
    if repos - set(REPOS):
        problems.append(f"filter leaked, found repos {sorted(repos)}")
    if run["temp_files_left_after_run"]:
        problems.append(f"temporary files left behind: {run['temp_files_left_after_run']}")

    path = write_summary(run_dir, "smoke", [run], columns=table.schema.names,
                         event_types=event_types, problems=problems)
    print()
    print_run(run)
    print(f"  event types: {event_types}")
    print(f"\nSummary: {path}")
    if problems:
        for problem in problems:
            print(f"FAIL: {problem}")
        sys.exit(1)


if __name__ == "__main__":
    main()
