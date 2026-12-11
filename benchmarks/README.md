# Benchmarks

Reproducible runs that back up the performance and correctness claims in
the project README. Published numbers are in [RESULTS.md](RESULTS.md).

## Scripts

- `smoke.py`: pulls one hour of GHArchive filtered to `apache/spark` and
  checks the pipeline end to end on real data: events found, no other
  repository leaking through, a stable schema, and no temporary download
  left behind. Exits non-zero if a check fails.
- `throughput.py`: runs a 6-hour window with 1 and 4 workers, writing
  Parquet, and records wall-clock time, peak memory, peak temporary disk and
  an event fingerprint for each run. `--repeats N` runs each configuration N
  times, interleaved, so connection changes affect every configuration alike.
- `disk.py`: the same window with 1 and 4 workers, writing JSONL, focused on
  how peak temporary disk scales with the worker count.
- `compare.py`: checks whether runs recovered the same events (see below).

## How to run

```bash
pip install -e ".[bench]"
python benchmarks/smoke.py
python benchmarks/throughput.py --repeats 2
python benchmarks/disk.py
python benchmarks/compare.py benchmarks/results/<run> benchmarks/results/<run>
```

To compare gharc versions, run the same script once in an environment with
each version installed and pass both results folders to `compare.py`.

## What each run records

Every invocation writes into its own folder,
`benchmarks/results/<UTC timestamp>-<script>/` (gitignored), and never
overwrites an earlier one. The folder holds the run outputs and a
`summary.json` with:

- **Environment:** gharc version and where it is installed, the git commit
  of the benchmark scripts, Python, pyarrow and orjson, OS, logical CPUs and
  usable RAM.
- **Per run:** window, repositories, workers, output format, wall-clock
  time, hours per second, peak RSS, peak temporary disk and the most
  temporary files at once, and any temporary file gharc left behind.
- **Event fingerprint:** the event count, the sorted event IDs, and a
  SHA-256 over every event's parsed content. Nested fields are parsed back
  from Parquet's JSON columns before hashing, so the same events hash the
  same in Parquet and JSONL, in any row order and at any file size.

Memory and disk figures are binary megabytes (MiB, 1,048,576 bytes) and the
keys say so (`peak_rss_mib`, `peak_temp_disk_mib`); sizes in bytes say
`_bytes`. Each measured run executes in its own fresh process, because peak
RSS covers the whole process and would otherwise include memory that earlier
runs in the same invocation left allocated.

## How temporary disk is measured

gharc downloads each in-flight hour to a temporary file created with
`tempfile.mkstemp`. During a measured run the scripts point Python's
temporary folder at an empty folder inside the results folder, sample only
that folder every 20 ms, and check it is empty afterwards. Other programs'
files in the system temporary folder are never counted. A peak shorter than
the 20 ms interval could still be missed, which matters little when each
hourly file takes seconds to download.

## Comparing runs

```bash
python benchmarks/compare.py benchmarks/results/20261211T121207Z-throughput benchmarks/results/20261211T121408Z-disk
```

`compare.py` takes summary files or results folders, refuses runs over
different windows or repositories, prints each run's event count, content
hash, format and size, and exits 0 if every run recovered identical events.
If they differ it lists how many IDs are missing or extra against the first
run, or notes that the IDs match but some content differs, and exits 1.
