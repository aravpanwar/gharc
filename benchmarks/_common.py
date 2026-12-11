"""Shared measurement code for the benchmark scripts.

Every invocation writes into its own timestamped folder under
``benchmarks/results/`` and never overwrites an earlier one. Each run
records what was measured (gharc version and install, git commit, Python and
library versions, host), the timings, peak memory and peak temporary disk in
binary megabytes (MiB, 1,048,576 bytes), and a fingerprint of the events it
recovered, so two runs can be compared by content and not only by count.
"""
import hashlib
import importlib.util
import json
import multiprocessing
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psutil
import pyarrow
import pyarrow.parquet as pq

import gharc
from gharc.streamer import process_range
from gharc.utils import setup_logging

HERE = Path(__file__).resolve().parent
RESULTS_ROOT = HERE / "results"
MIB = 1024 * 1024
SAMPLE_INTERVAL_SECONDS = 0.02

# Columns the Parquet writer stores as JSON text; parsed back before hashing
# so a Parquet output and a JSONL output of the same events hash the same.
NESTED_COLUMNS = ("actor", "repo", "payload", "org", "other")


def new_run_dir(script):
    """Create and return a fresh results folder for one invocation."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = RESULTS_ROOT / f"{stamp}-{script}"
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_dir


def environment():
    """Describe the code and machine being measured."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=HERE, capture_output=True,
            text=True, check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = None
    has_orjson = importlib.util.find_spec("orjson") is not None
    return {
        "measured_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gharc_version": gharc.__version__,
        "gharc_installed_at": str(Path(gharc.__file__).resolve().parent),
        "benchmarks_git_commit": commit,
        "python": sys.version.split()[0],
        "pyarrow": pyarrow.__version__,
        "orjson": has_orjson,
        "os": platform.platform(),
        "logical_cpus": psutil.cpu_count(logical=True),
        "ram_usable_mib": round(psutil.virtual_memory().total / MIB),
        "units": "sizes in bytes or MiB (1,048,576 bytes), as each key says",
    }


@contextmanager
def isolated_tempdir(run_dir):
    """Point gharc's temporary downloads at a folder of their own.

    gharc creates its hourly downloads with tempfile.mkstemp, which uses
    tempfile.tempdir when it is set. Sampling the shared system temp folder
    would also count files other programs leave there, so each run gets an
    empty folder and only that folder is measured.
    """
    folder = Path(tempfile.mkdtemp(prefix="gharc-temp-", dir=run_dir))
    previous = tempfile.tempdir
    tempfile.tempdir = str(folder)
    try:
        yield folder
    finally:
        tempfile.tempdir = previous


def _sweep_peaks(folder, stop, stats):
    """Sample peak RSS and the temp folder's size until stop is set."""
    proc = psutil.Process()
    peak_rss = peak_bytes = peak_files = 0
    while not stop.is_set():
        total = files = 0
        for entry in os.scandir(folder):
            try:
                total += entry.stat().st_size
                files += 1
            except OSError:
                pass  # the file was deleted between listing and stat
        peak_bytes = max(peak_bytes, total)
        peak_files = max(peak_files, files)
        peak_rss = max(peak_rss, proc.memory_info().rss)
        time.sleep(SAMPLE_INTERVAL_SECONDS)
    stats.update(peak_rss=peak_rss, peak_bytes=peak_bytes, peak_files=peak_files)


def _purify_event(event):
    """Return one event as canonical JSON text, whatever format it came from."""
    event = dict(event)
    for column in NESTED_COLUMNS:
        if isinstance(event.get(column), str):
            event[column] = json.loads(event[column])
    other = event.pop("other", None)
    if other:
        event.update(other)
    if event.get("org") is None:
        event.pop("org", None)
    return json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sweep_output(path):
    """Count, list and hash the events in a gharc output file."""
    path = Path(path)
    if path.suffix == ".parquet":
        rows = pq.read_table(path).to_pylist()
    else:
        with path.open(encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    canonical = sorted(_purify_event(row) for row in rows)
    return {
        "event_count": len(rows),
        "event_ids": sorted(str(row.get("id")) for row in rows),
        "content_sha256": hashlib.sha256("\n".join(canonical).encode("utf-8")).hexdigest(),
        "output_bytes": path.stat().st_size,
    }


def measure_run(run_dir, name, start, end, repos, workers, suffix):
    """Run gharc once over [start, end) and return its measurements.

    Each run happens in a fresh child process. Peak RSS covers the whole
    process, so runs sharing one process would each include whatever earlier
    runs left allocated, and a later run would look heavier than the same
    work run first.
    """
    context = multiprocessing.get_context("spawn")
    with context.Pool(1) as pool:
        return pool.apply(_measure_in_this_process,
                          (run_dir, name, start, end, repos, workers, suffix))


def _measure_in_this_process(run_dir, name, start, end, repos, workers, suffix):
    setup_logging()
    output = run_dir / f"{name}{suffix}"
    with isolated_tempdir(run_dir) as folder:
        stop, stats = threading.Event(), {}
        sampler = threading.Thread(target=_sweep_peaks, args=(folder, stop, stats))
        sampler.start()
        began = time.perf_counter()
        try:
            process_range(start=start, end=end, repos=repos, event_types=None,
                          output=str(output), workers=workers)
        finally:
            elapsed = time.perf_counter() - began
            stop.set()
            sampler.join()
        # gharc deletes every hourly download once it is read, so anything
        # still here is a leak worth reporting, and the folder stays for a look.
        leftovers = sorted(p.name for p in folder.iterdir())
        if not leftovers:
            folder.rmdir()

    hours = (end - start).total_seconds() / 3600
    return {
        "name": name,
        "workers": workers,
        "output_format": suffix.lstrip("."),
        "window": [start.isoformat(), end.isoformat()],
        "repos": repos,
        "elapsed_seconds": round(elapsed, 2),
        "hours": hours,
        "hours_per_second": round(hours / elapsed, 4),
        "peak_rss_mib": round(stats["peak_rss"] / MIB, 1),
        "peak_temp_disk_mib": round(stats["peak_bytes"] / MIB, 1),
        "peak_temp_files": stats["peak_files"],
        "sample_interval_seconds": SAMPLE_INTERVAL_SECONDS,
        "temp_files_left_after_run": leftovers,
        **sweep_output(output),
    }


def write_summary(run_dir, script, runs, **extra):
    """Write the invocation's summary and return its path."""
    summary = {"script": script, "environment": environment(), **extra, "runs": runs}
    path = run_dir / "summary.json"
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return path


def print_run(run):
    """Print the headline numbers of one run."""
    files = run["peak_temp_files"]
    print(
        f"  {run['name']}: {run['event_count']} events, "
        f"{run['elapsed_seconds']} s, peak RSS {run['peak_rss_mib']} MiB, "
        f"peak temp disk {run['peak_temp_disk_mib']} MiB "
        f"({files} file{'' if files == 1 else 's'}), sha256 {run['content_sha256'][:12]}"
    )
    if run["temp_files_left_after_run"]:
        print(f"  warning: temporary files left behind: {run['temp_files_left_after_run']}")
