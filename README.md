# gharc

[![PyPI](https://img.shields.io/pypi/v/gharc.svg)](https://pypi.org/project/gharc/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Tests](https://github.com/aravpanwar/gharc/actions/workflows/test.yml/badge.svg)](https://github.com/aravpanwar/gharc/actions)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![DOI](https://zenodo.org/badge/1112791047.svg)](https://doi.org/10.5281/zenodo.19814232)

`gharc` filters [GitHub Archive](https://www.gharchive.org/) events by repository, owner, actor, or event type and writes the matches to Parquet or JSONL. Use it from the command line or from Python.

## Install

Install from PyPI with Python 3.10 or newer.

```bash
python -m pip install gharc
```

For faster JSON parsing, install the optional `orjson` dependency.

```bash
python -m pip install "gharc[fast]"
```

### Install from source

```bash
git clone https://github.com/aravpanwar/gharc.git
cd gharc
python -m venv venv
```

Activate the environment with `source venv/bin/activate` on macOS or Linux, or `.\venv\Scripts\Activate.ps1` in PowerShell. Install the package in that environment.

```bash
python -m pip install -e .
```

## Download events

Download every archived event for `apache/spark` on January 1, 2024. Dates are in UTC. The start is inclusive and the end is exclusive.

```bash
gharc download \
    --start 2024-01-01 \
    --end 2024-01-02 \
    --repos "apache/spark" \
    --output spark_data.parquet
```

Use hourly dates such as `2024-01-01-06` for shorter windows. For a run you may need to restart, choose [JSONL output](#resume-a-run).

![Three hours of Spark events downloaded to JSONL and converted to a 13-row Parquet file.](docs/cli-download.svg)

### Filter by repository and event type

This example downloads pull request and push events for three repositories during June 2023. It writes JSONL so the download can resume and converts the finished file to Parquet.

```bash
gharc download \
    --start 2023-06-01 \
    --end 2023-07-01 \
    --repos "apache/spark, pandas-dev/pandas, pytorch/pytorch" \
    --event-types "PullRequestEvent, PushEvent" \
    --output oss_summer_2023.jsonl \
    --workers 4

gharc convert oss_summer_2023.jsonl oss_summer_2023.parquet
```

### Download options

| Option | What it does | Example |
| --- | --- | --- |
| `--start` | Required UTC start, inclusive. Accepts `YYYY-MM-DD` or `YYYY-MM-DD-HH`. | `2024-01-01` |
| `--end` | Required UTC end, exclusive. Accepts the same formats. | `2024-02-01` |
| `--repos` | Comma-separated repositories. Supports `owner/*`. | `apache/spark,pandas-dev/*` |
| `--orgs` | Comma-separated repository owners. | `apache,pandas-dev` |
| `--actors` | Comma-separated actor logins. | `gustav-victor,mira-holt` |
| `--event-types` | Comma-separated GH Archive event types. | `WatchEvent,ForkEvent` |
| `--output` | Output path. Use `.parquet` or `.jsonl`. Defaults to `filtered.jsonl`. | `data.parquet` |
| `--workers` | Number of parallel downloads. Defaults to 4. | `8` |

Use the repository's spelling and capitalization on GitHub. Both `--repos "apache/*"` and `--orgs apache` select repositories under Apache. When you use both options, an event can match either one. Event type and actor filters each narrow that selection.

![Example errors for reversed dates, zero workers, and converting a file onto itself.](docs/cli-errors.svg)

## Resume a run

Choose `--output run.jsonl` for a resumable download. If the run stops, rerun it with the same dates, filters, and output path. The adjacent `run.jsonl.state.json` records completed hours and the byte offset of the last checkpoint. Keep the two files together until the run finishes. `gharc` normally removes the state file when the download completes.

`gharc` writes the checkpoint to a temporary file and renames it into place. It relies on the operating system to write data to disk, so a power loss can leave the output behind the checkpoint.

Parquet downloads start over on rerun. To get Parquet after a resumable run, convert the finished JSONL file.

```bash
gharc convert run.jsonl run.parquet
```

`convert` reads one line at a time and writes batches of up to 10,034 rows by default. Set `--batch-size` to change the batch size. The destination is replaced once the new Parquet file is complete.

## Use from Python

```python
from datetime import datetime

import gharc

gharc.setup_logging()
gharc.process_range(
    start=datetime(2024, 1, 1),
    end=datetime(2024, 1, 2),
    repos=["apache/spark"],
    event_types=None,
    output="spark_one_day.jsonl",
    workers=4,
)

gharc.jsonl_to_parquet("spark_one_day.jsonl", "spark_one_day.parquet")
```

Use UTC dates. `process_range` accepts `orgs` and `actors` keyword arguments that correspond to the CLI options. It also accepts wildcards such as `repos=["apache/*"]`. See [`gharc.__all__`](src/gharc/__init__.py) for the rest of the public API.

You can read the Parquet output with pandas, Polars, or Spark. The nested `actor`, `repo`, `payload`, and `org` fields are stored as JSON strings in Parquet. Use `json.loads` to read them as Python objects.

![A pandas example reading the Parquet file and counting events by type.](docs/cli-pandas.svg)

## Download by month

The [orchestrator script](examples/orchestrator.py) writes one Parquet file per month. Run it from the repository with `gharc` installed.

```bash
python examples/orchestrator.py \
    --start 2023-01-01 \
    --end 2024-01-01 \
    --repos "apache/spark,pandas-dev/pandas" \
    --output-dir ./gharc_out \
    --workers 4
```

The script accepts `--repos`, `--orgs`, `--actors`, and `--event-types`. Supply at least one repository, owner, or actor filter. It downloads each month to JSONL before converting it. On rerun, the script skips months with a Parquet file and can resume months that still have a download checkpoint.

## How downloads work

GH Archive publishes the public GitHub event feed as hourly gzip files. Each worker downloads a full hour to a temporary file. It can resume an interrupted transfer with an HTTP Range request. After the download, the worker reads the archive line by line, keeps the matching events, and removes the temporary file.

A token check before JSON parsing reduces the number of lines the parser sees for selective filters. Each worker uses up to one temporary archive file. Allow separate disk space for the output and extra memory for broad filters, which can keep more events from each hour in memory.

![An hourly archive passes through an HTTPS download, a temporary file, and a worker that filters events before they are written.](docs/architecture.png)

## Performance

The v0.2.1 benchmark on December 11, 2026 used a Windows 11 laptop with 12 logical cores, 16 GB of installed RAM, and a home internet connection. It downloaded six hours from January 1, 2024 and filtered for `apache/spark`. Times are averages of two runs, each in its own process, and peak RSS is the higher of the two.

| Workers | Time | Archive hours per second | Rows | Peak RSS |
| --- | --- | --- | --- | --- |
| 1 | 65.1 s | 0.092 | 14 | 53.4 MiB |
| 4 | 51.4 s | 0.117 | 14 | 57.2 MiB |

The six compressed archives total about 416 MiB. The filtered Parquet file is about 62 KiB. In a separate disk benchmark for the same six hours, temporary downloads peaked at 84.6 MiB with one worker and 142.0 MiB with four; with four workers the peak depends on which hours overlap. Every run, in Parquet or JSONL and with one or four workers, recovered the same 14 events, compared by content hash.

In the [Apache Spark replication](https://github.com/aravpanwar/Spark_Codebase_Evolution/tree/main/redo), v0.1.4 processed January through June 2024 on the same laptop. It downloaded 4,368 hourly files, about 350 GB of compressed data, in 11 h 16 min. Peak temporary disk usage was 565 MB and the Parquet output totaled 112 MB. A later v0.2.0 run for January through April processed 2,904 files in 6 h 49 min and peaked at 576 MB of temporary disk. The two versions returned the same row count for each of those four months, 28,049 rows in total.

See the [published benchmark results](benchmarks/RESULTS.md) for the v0.1.5 comparison and monthly figures. The [benchmark instructions](benchmarks/README.md) explain how to run the scripts.

## Repository layout

| Path | Contents |
| --- | --- |
| [`src/gharc/`](src/gharc/) | Python library and CLI |
| [`tests/`](tests/) | pytest suite |
| [`benchmarks/`](benchmarks/) | Benchmark scripts and results |
| [`examples/`](examples/) | Example scripts |
| [`docs/`](docs/) | Architecture diagram and terminal captures |
| [`CITATION.cff`](CITATION.cff) | Citation details and release DOIs |

## Support and contributing

Use the [issue tracker](https://github.com/aravpanwar/gharc/issues) for questions and bug reports. For a bug, include the command and its output. Put `--debug` before the subcommand, as in `gharc --debug download ...`, to get more detail.

Releases follow [Semantic Versioning](https://semver.org/) and are published on PyPI and archived on Zenodo. See the [changelog](CHANGELOG.md) for release notes.

See [CONTRIBUTING.md](CONTRIBUTING.md) for pull requests. Run the tests from a checkout with the test dependencies installed.

```bash
python -m pip install -e ".[test,fast]"
python -m pytest tests/
```

## Citation

Use [`CITATION.cff`](CITATION.cff) to cite a specific release. This BibTeX entry uses the Zenodo DOI for the project as a whole.

```bibtex
@software{gharc2026,
  author = {Panwar, Arav},
  title = {gharc: A stream-and-filter tool for the GitHub Archive},
  year = {2026},
  doi = {10.5281/zenodo.19814232},
  url = {https://github.com/aravpanwar/gharc}
}
```

## License

gharc is available under the [MIT License](LICENSE).
