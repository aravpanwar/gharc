"""Compare the events recovered by benchmark runs.

Takes summary.json files, or the results folders that hold them, from any
mix of scripts, gharc versions or machines, and checks whether every run
recovered the same events: same count, same IDs and same content hash. The
hash is taken over each event's parsed content, so Parquet and JSONL outputs
of the same events match. Runs are only comparable when they covered the
same window and filters; mismatches are listed. Exits 1 if contents differ.

Usage:
    python benchmarks/compare.py benchmarks/results/<run> [<run> ...]
"""
import json
import sys
from pathlib import Path


def load_runs(arg):
    path = Path(arg)
    if path.is_dir():
        path = path / "summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    env = summary.get("environment", {})
    for run in summary["runs"]:
        label = f"{path.parent.name}/{run['name']} (gharc {env.get('gharc_version', '?')})"
        yield label, run


def main(args):
    if not args:
        print(__doc__)
        return 2
    runs = [item for arg in args for item in load_runs(arg)]
    scopes = {(tuple(run["window"]), tuple(run["repos"] or [])) for _, run in runs}
    if len(scopes) > 1:
        print("error: expected runs over the same window and repos, found:")
        for window, repos in sorted(scopes):
            print(f"  {window[0]} to {window[1]}, repos {list(repos)}")
        return 2

    width = max(len(label) for label, _ in runs)
    for label, run in runs:
        print(f"{label:<{width}}  {run['event_count']:>7} events  "
              f"{run['content_sha256'][:16]}  {run['output_format']}, "
              f"{run['output_bytes']:,} bytes")

    hashes = {run["content_sha256"] for _, run in runs}
    if len(hashes) == 1:
        print(f"\nAll {len(runs)} runs recovered identical events.")
        return 0

    reference_label, reference = runs[0]
    print("\nContents differ.")
    for label, run in runs[1:]:
        if run["content_sha256"] == reference["content_sha256"]:
            continue
        missing = sorted(set(reference["event_ids"]) - set(run["event_ids"]))
        extra = sorted(set(run["event_ids"]) - set(reference["event_ids"]))
        print(f"  {label} against {reference_label}: "
              f"{len(missing)} IDs missing, {len(extra)} extra"
              + ("" if missing or extra else "; same IDs, so some event content differs"))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
