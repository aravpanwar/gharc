# Benchmark results

Two rounds are recorded here, both from a typical residential connection on
the host below. The README performance figures come from the newest one.

- **2026-12-11**: the code released as v0.2.1, measured with the reworked
  scripts, which isolate each run's process and temporary folder and compare
  runs by event content.
- **2026-11-18**: the code released as v0.2.0 (commit 76a24a9) and, for
  comparison, v0.1.5 from PyPI, run back to back on the same night with the
  earlier scripts. This round also holds the four-month re-validation.

Re-running the scripts in this directory should reproduce these numbers
within reasonable variance; connection speed moves the timings most.

## Host

- OS: Windows 11 Home
- CPU: 12 logical cores
- RAM: 16 GB installed, 15.3 GB usable by Windows (the rest is reserved for
  hardware); the benchmark scripts record the usable figure
- Python 3.11.9, pyarrow 26.0.1, orjson installed

Units: the memory and disk figures from `smoke.py`, `throughput.py` and
`disk.py` are binary megabytes (1 MB here = 1,048,576 bytes), as the scripts
compute them. The four-month table at the end comes from the Spark
reproduction's own script, which reports decimal megabytes.

## 2026-12-11: v0.2.1 code

Code at commit e3e667c (the v0.2.1 fixes; the later commits before the
release change only comments and documentation), scripts at commit 7d0725a,
which run every measurement in a fresh process and an empty temporary
folder of its own. Window 2024-01-01 00:00 to 06:00 UTC, filtered to
`apache/spark`.

### Throughput (`throughput.py --repeats 2`)

| Workers | Wall-clock (run 1, run 2) | Mean | Hours/sec (mean) | Events | Peak RSS (run 1, run 2) | Peak temp disk (run 1, run 2) |
|---|---|---|---|---|---|---|
| 1 | 61.8 s, 68.5 s | 65.1 s | 0.092 | 14 | 53.4, 52.9 MB | 84.6, 84.6 MB |
| 4 | 52.3 s, 50.6 s | 51.4 s | 0.117 | 14 | 57.1, 57.2 MB | 146.7, 155.7 MB |

### Disk (`disk.py`, JSONL output)

| Workers | Wall-clock | Events | Peak RSS | Peak temp disk | Temp files at once |
|---|---|---|---|---|---|
| 1 | 66.0 s | 14 | 50.2 MB | 84.6 MB | 1 |
| 4 | 44.3 s | 14 | 53.6 MB | 142.0 MB | 4 |

### Smoke (`smoke.py`)

7 events in 13.4 s, the same event-type breakdown as below, no other
repository in the output and no temporary file left behind.

### Notes

- `compare.py` over all twelve six-hour runs of the day (two throughput and
  two disk invocations, Parquet and JSONL, one and four workers) found
  identical events in every one, content hash `df5f5cd05c16abda`. A run of
  the v0.2.0 code on the same morning produced the same hash, so the v0.2.1
  fixes did not change what is recovered. The four-worker Parquet file is
  63,620 or 63,601 bytes depending on the order the hours finish, with the
  same content.
- Peak RSS measured in a fresh process per run is about 53 MB with one worker
  and 57 MB with four. The 2026-11-18 figures below were measured with every
  run of an invocation in one process, so a later run's peak included memory
  an earlier run had left allocated: the four-worker figure of about 70 MB
  there followed a one-worker run. Running the same configurations in one
  process on 2026-12-11 reproduced that, with 70 to 72 MB.
- Peak temporary disk at four workers ranged from 142.0 to 155.7 MB across
  the day's runs, below the 226 to 292 MB seen on 2026-11-18; it depends on
  which hourly files are in flight together.
- Wall-clock times are slower than on 2026-11-18 on the same work, which is
  the connection: the measured code path is unchanged.

## 2026-11-18: v0.2.0 against v0.1.5

### Smoke test (`smoke.py`)

Window: 2024-01-01 00:00 to 01:00 UTC (one hour), filtered to `apache/spark`.

| Metric | v0.2.0 | v0.1.5 |
|---|---|---|
| Wall-clock | 14.9 s | 10.1 s |
| Spark events recovered | 7 | 7 |
| Output file size | 26,665 bytes | 26,665 bytes |
| Workers | 1 | 1 |

Event-type breakdown of the 7 events: PullRequestReviewEvent (2),
PullRequestReviewCommentEvent (2), PullRequestEvent (2), IssueCommentEvent (1).
The mix is consistent with the 6-month Spark study finding that ~57% of
activity is code review.

Filter is tight: the only `repo.name` value present in the output is
`apache/spark`. Schema is stable, JSON-stringified `payload` re-parses
cleanly. A single one-hour download is too short for its timing to mean much.

### Throughput (`throughput.py`)

Window: 2024-01-01 00:00 to 06:00 UTC (six hours), filtered to `apache/spark`.
Each version ran twice, interleaved (v0.2.0, v0.1.5, ..., v0.1.5, v0.2.0).

| Version | Workers | Wall-clock (run 1, run 2) | Hours/sec (mean) | Spark events | Peak RSS |
|---|---|---|---|---|---|
| v0.2.0 | 1 | 55.2 s, 50.2 s | 0.114 | 14 | 52.6 MB |
| v0.1.5 | 1 | 63.1 s, 54.3 s | 0.102 | 14 | 52.8 MB |
| v0.2.0 | 4 | 41.6 s, 42.5 s | 0.143 | 14 | 70.2 MB |
| v0.1.5 | 4 | 47.6 s, 45.5 s | 0.129 | 14 | 70.4 MB |

Every run recovered the same number of events, 14, so neither the version nor
the worker count changed how many matches were found; the script counts the
events rather than comparing their contents. The Parquet file is 63,620 bytes, or 63,601
when four workers finish the hours in a different order and the rows compress
slightly differently; this happened once for each version.

v0.2.0 was 5 to 15 percent faster in all four pairs. For a repository-only
filter like this one the measured code path is essentially unchanged, and the
connection varied by up to 3x on identical work during the night (see the disk
section), so this is reported as no regression rather than a speedup.

Four workers gave only about 1.3x over one this time, against 2.2x in the
August round: the bottleneck is HTTPS download throughput, and the link was
slower. Peak RSS is about half the August figures (98.7 and 112.6 MB) for both
versions alike, so that change comes from the environment, not from gharc.

### Peak on-disk temp usage (`disk.py`)

gharc creates one temporary `.json.gz` per in-flight hour, so disk scales with
the worker count. Sampling the temp directory every 50 ms over the same 6-hour
window:

| Version | Workers | Peak disk | Concurrent temp files | Wall-clock |
|---|---|---|---|---|
| v0.2.0 | 1 | 84.6 MB | 1 | 68.6 s |
| v0.1.5 | 1 | 84.6 MB | 1 | 218.1 s |
| v0.2.0 | 4 | 250.6 MB | 4 | 50.7 s |
| v0.1.5 | 4 | 226.1 MB | 4 | 40.2 s |

Peak disk is bounded by `workers` times one hourly file. Which hours overlap
varies from run to run, so at the default 4 workers it lands between about
225 and 290 MB (291.7 MB in August). The 218 s single-worker run is the same
work as the others on a slow stretch of the connection, and is the reason the
throughput comparison above is not read as a speedup.

### Storage and disk footprint

For the 6-hour window above (the six hourly files measured 71.1, 84.6, 62.1,
70.9, 65.1, and 62.4 MB compressed):

- Source streamed from GHArchive (gzipped, all events): ~416 MB
- Filtered output for `apache/spark`: ~62 KB

The full source is still transferred, so this is not a bandwidth saving. What
stays bounded is local disk: gharc never holds a full hour on disk after
processing it, so peak disk tracks the in-flight temp files (one per worker,
measured in the section above) rather than the total downloaded volume.

### Four-month re-validation

The download script of the
[Spark reproduction](https://github.com/aravpanwar/Spark_Codebase_Evolution/tree/main/redo)
was re-run for January to April 2024 (2,904 hourly files) on v0.2.0 at 4
workers, and compared with that study's published gharc 0.1.4 run of
2026-07-11. The script was otherwise unchanged; it covers January to June by
default, and its month list was limited to the first four months for this
run:

| Month | Events, 0.1.4 | Events, 0.2.0 | Wall clock, 0.1.4 | Wall clock, 0.2.0 | Peak temp disk, 0.2.0 (decimal MB) |
|---|---|---|---|---|---|
| 2024-01 | 6,143 | 6,143 | 106 min | 97 min | 538 MB |
| 2024-02 | 5,498 | 5,498 | 109 min | 99 min | 521 MB |
| 2024-03 | 7,577 | 7,577 | 113 min | 104 min | 576 MB |
| 2024-04 | 8,831 | 8,831 | 130 min | 109 min | 548 MB |
| Total | 28,049 | 28,049 | 7 h 38 min | 6 h 49 min | 576 MB (max) |

Every month recovered exactly the same number of events. The run needed no
restarts. Wall clock was 11 percent lower, but the two runs are months apart
on a residential connection, so this too is read as no regression. Parquet
sizes differ by under half a percent in either direction; the outputs were
compared by event count only, not row by row.
