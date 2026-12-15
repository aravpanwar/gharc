# Changelog

All notable changes to gharc are recorded here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- `SECURITY.md` explains how to report a vulnerability privately and what
  is in scope.

### Changed
- The PyPI summary says what gharc does, matching the README's opening
  line. The old summary said gharc pulls slices "without holding raw hours
  on disk", but each worker holds one raw hour on disk while filtering it.

### Security
- The lowest allowed dependency versions now leave out releases with
  published vulnerabilities: requests 2.33.0, pyarrow 23.0.1, tqdm 4.66.3,
  orjson 3.11.6 (the `fast` extra) and pytest 9.0.3 (the `test` extra). The
  one gharc could actually reach is in requests before 2.31.0, which could
  send proxy credentials to the destination server after a redirect. The
  others sit in code gharc doesn't call, but security scanners flag the old
  ranges either way. pyarrow 14.0.1 already fixes the Parquet reader flaw;
  23.0.1 also clears two advisories that databases file under pyarrow but
  that affect Arrow's R package and C++ library only. A new CI job runs the
  tests at these lowest versions on Python 3.10.
- orjson has advisories published on 2026-12-10 with no fixed release yet.
  gharc only calls `orjson.loads` on bytes, so the overflows in
  `orjson.dumps` and the released `memoryview` case don't apply. The
  remaining one, a key-hash collision in `loads`, could at worst file a
  value under the wrong field and make gharc keep or drop an event wrongly.
  Installing without the `fast` extra avoids orjson entirely; the lower
  bound will move once a fix is released.

## [0.2.1] - 2026-12-11

### Fixed
- A failed write or checkpoint save (a full disk, a locked state file) now
  stops the run, drops the rows not yet saved and keeps the last good
  checkpoint, so the rerun resumes without duplicating rows. Before, the run
  carried on and the rerun could write some rows twice. A rerun that finds
  every hour already done also removes the state file.
- The prefilter no longer drops lines that spell a repository, owner, login
  or event type with a JSON escape (`apache\/spark`, `apache/spark`),
  which is valid JSON for the same value: a line with such an escape now
  goes to the parser. This costs about half a second of processing per busy
  hour. `--orgs` also no longer matches a repository name that has no owner
  part, so the prefilter and the full filter agree.
- Ctrl+C also reaches a request still waiting for the server's response
  headers, instead of waiting out the 134-second read timeout. This also
  covers requests made through an `http://` or `https://` proxy, including
  the wait for the proxy to open the tunnel for an HTTPS download. SOCKS
  proxies are not covered, and opening a connection and the TLS handshakes
  stay bounded by the 34-second connect timeout.
- `gharc convert` removes its temporary file even when writing the Parquet
  footer fails.

### Changed
- The README, `CITATION.cff` and `benchmarks/RESULTS.md` describe each hour
  as downloaded to a temporary file rather than streamed through memory, say
  which benchmark figures are binary megabytes, and no longer claim more than
  the benchmarks measured. Three 0.2.0 entries below are corrected the same
  way.
- The README is rewritten as a shorter task-based guide (install, download,
  resume, Python use, monthly downloads, how downloads work, performance),
  and its performance figures come from a new benchmark of this release's
  code. `benchmarks/RESULTS.md` records that round: every run recovered the
  same events as the v0.2.0 code, and peak memory measured in a process per
  run is about 53 MB with one worker and 57 MB with four, lower than the
  earlier figures, which included memory left over from previous runs in
  the same process.
- Comments and docstrings in the package and the orchestrator example are
  reworded in plainer terms; no code changes.

## [0.2.0] - 2026-11-18

### Added
- The benchmarks are re-measured for this release, side by side with v0.1.5
  on the same night, and the README performance section records a four-month
  re-validation (January to April 2024, 2,904 hourly files) that recovered
  exactly the event counts of the published 0.1.4 run in every month.

### Removed
- The paper (`paper/`, its PDFs and the Paper workflow). The architecture
  figure used by the README moves to `docs/`, and software citation through
  `CITATION.cff` and the Zenodo DOIs is unchanged.

### Fixed
- `gharc convert` no longer deletes its input when given the same path for
  input and output; the conversion is refused instead. A conversion that fails
  partway now leaves any earlier output in place, since the new file is only
  renamed over it once complete. A batch size below 1 is rejected.
- Ctrl+C now also stops the hours already in flight at their next downloaded
  chunk, retry or archive line, instead of waiting for each running download
  and parse to finish before exiting. Temporary downloads are still removed.
  On Windows the interrupt previously registered only when the next hour
  finished; it now registers within half a second. A download stalled on a
  dead connection and urllib3's retry backoff through a run of 503s no longer
  hold the exit until they time out. A request still waiting for its response
  headers was not covered until the following release.
- `passes_filters` treats a null `repo` or `actor` as a non-match rather than
  raising `AttributeError`.

### Changed
- The byte-level prefilter requires a token from every active filter group
  (repositories and owners, event types, actors) instead of any token at all.
  Pairing a repository with a common event type no longer sends every event of
  that type to the JSON parser: on the 2024-01-02 15:00 UTC hour,
  `--repos apache/spark --event-types PushEvent` parsed 1 line instead of
  136,796, with the same result. `gharc.filters.prefilter_tokens` is replaced
  by `prefilter_groups` and `passes_prefilter`.
- `process_range` queues two hours per worker at a time instead of the whole
  window, so the futures it holds and its polling cost no longer grow with
  window length.
- Error messages share one form: lowercase, leading with what was expected or
  what failed. The download failure hint names the `--debug` flag.
- `examples/orchestrator.py` accepts and forwards `--orgs` and `--actors`, and
  needs at least one of `--repos`, `--orgs` or `--actors`.
- CI covers Python 3.10 through 3.14 on Linux plus Windows, with orjson
  installed so both JSON parsing paths are tested.
- The source distribution no longer bundles the paper, benchmarks or CI
  configuration, which brings the published source distribution from 305 KB
  (0.1.5) to 45 KB (0.2.0).
- The default `convert --batch-size` and writer buffer are 10,034 rows, a
  download is attempted 14 times before its hour fails, and the connect and
  read timeouts are 34 and 134 seconds.
- The package declares its license as the SPDX expression `MIT` and builds
  with setuptools 77 or newer, replacing the license table and classifier
  that setuptools stops supporting on 2027-02-18.
- The citation title and abstract (`CITATION.cff`, and the README BibTeX
  example) drop "on commodity hardware", which only restated what the
  README already says plainly.
- The PyPI summary matches the README tagline, and the project links include
  the changelog.

## [0.1.5] - 2026-08-25

### Added
- The README performance section records a full-scale validation: a
  six-month window (4,368 hourly files, roughly 350 GB of source) filtered
  to one repository in 11 h 16 min with 565 MB peak temporary disk, linked
  to the public reproduction of the study that motivated the tool.

### Changed
- README claims are scoped to what has been measured. The intro describes
  the stream-and-filter route and its intended users instead of a marketing
  pitch, the bounded-disk bullet no longer implies terabyte-scale runs have
  been performed, and the unmeasured Parquet size comparison is gone.

## [0.1.4] - 2026-06-28

### Added
- Owner wildcards in `--repos` (for example `apache/*`), plus `--orgs` and
  `--actors` filters. `--repos` and `--orgs` are combined, and `--event-types`
  and `--actors` further narrow the result.
- `--version` prints the installed version, and `--debug` turns on verbose
  logging (including a full traceback on error).

### Changed
- Ctrl+C now stops a run promptly by cancelling the hours that have not
  started, instead of draining the whole queue first. The checkpoint is kept
  so a rerun resumes.
- JSONL resume is now exactly-once: each completed hour records the output
  byte offset, and a resume trims any rows left by an interrupted hour rather
  than appending them again. A resume also stops with an error if the output
  is shorter than its checkpoint (truncated or deleted).
- JSONL output is written as UTF-8 without escaping non-ASCII characters,
  matching the Parquet output and keeping non-English text readable.
- `download` rejects a `--start` in the future and warns when `--end` is very
  recent, and it reports how many hours in the window had no published archive.
- `download` warns when a window starts before 2015-01-01 and a repository or
  owner filter is set, since GHArchive uses the older Timeline schema there.
- Empty filter tokens (as in `apache/spark,,foo`) are dropped, and `--workers`
  must be at least 1.
- The package no longer depends on pandas; Parquet tables are built directly
  with pyarrow.

## [0.1.3] - 2026-06-27

### Fixed
- Parquet output no longer drops events or leaves a half-written file when
  a run mixes events with and without the optional top-level `org` field
  (events from org-owned versus user-owned repos). The writer and the
  JSONL converter now pin an explicit schema covering the canonical
  GHArchive top-level fields instead of inferring one from the first batch.
  This corrects the 0.1.2 note, which described the old first-batch
  behaviour as safe; in multi-hour runs it was not.
- A run that errors on one or more hours now exits non-zero and keeps its
  state file, so the failure is visible and a rerun retries only the
  failed hours. Previously such a run still reported a clean finish.
- A run that matches no events writes a valid empty output (a 0-row
  Parquet file or an empty JSONL file) rather than no file at all.
- `download` rejects a `--start` that is not before `--end` instead of
  silently doing nothing.

### Changed
- The bundled `examples/orchestrator.py` downloads JSONL per month and
  converts to Parquet, so a crashed month can resume.

## [0.1.2] - 2026-04-28

### Changed
- Minimum supported Python is now 3.10. The 3.8 and 3.9 series are both
  upstream EOL. CI runs on 3.10, 3.11, and 3.12.
- `_RunState` no longer requires callers to reach into a private attribute
  to check for resume state. `len(state)` returns the number of completed
  hours.
- CLI help strings for `--start` and `--end` now mention both
  `YYYY-MM-DD` and `YYYY-MM-DD-HH` formats and that `--end` is exclusive,
  matching the README.
- The schema-drift comment in `DataWriter.flush` describes
  `cast(safe=False)` behavior accurately: it allows lossy type coercions
  on shared columns, does not drop rows, and raises if a later batch
  introduces a column the first batch's schema lacks.
- Cloud-warehouse framing in the paper and README no longer makes
  unprovable cost claims; the relevant friction is the cloud billing
  account requirement.
- Paper's case study trimmed to a motivating-use-case paragraph; the
  quantitative findings of the prior Spark study live in that study,
  not here.
- Paper's Performance section notes that throughput numbers depend on
  filter selectivity (tight filter rejects most lines before JSON parse;
  wider filters shift the bottleneck toward parsing).

### Added
- Limitations paragraph in the paper covering network bound, scope
  (filter not query), pre-2015 schema break, and JSONL-only resume.
- Windows PowerShell venv activation in the README's source install
  section.
- A pointer under the basic usage example noting that long runs should
  use JSONL for crash-safe resume.

### Documentation
- Public API now has docstrings: `process_range`, `DataWriter` (class plus
  `write`, `flush`, `close`).
- This file (`CHANGELOG.md`) added.

## [0.1.1] - 2026-04-28

### Added
- `_RunState`: hour-level checkpoint that lets a crashed run resume by
  reading `<output>.state.json` next to the output file. The state file
  records a fingerprint of the run (window plus filters) and is removed
  on clean completion.
- `gharc.jsonl_to_parquet` and `gharc convert <jsonl> <parquet>` CLI
  subcommand for converting a JSONL output to a single Parquet file.
- Python API example in the README.
- `setuptools-scm` derives the package version from the git tag, so the
  installed `gharc.__version__` matches the release.
- `Release` GitHub Actions workflow that builds and publishes to PyPI on
  every published GitHub release via OIDC trusted publishing.

### Changed
- `process_range` flushes the writer after each completed hour, so the
  data for that hour is durable on disk before the hour is marked done in
  the state file.
- `DataWriter` accepts an `append` flag; combined with the resume path,
  this preserves prior JSONL content on restart.
- Improved error logging in `streamer.py`: download failures and HTTP
  status codes are logged at debug level rather than swallowed silently;
  the user-visible failure message includes the URL.

## [0.1.0] - 2026-04-26

### Added
- Initial release.
- `gharc download` CLI that streams hourly GHArchive files, applies
  repository and event-type filters, and writes Parquet or JSONL.
- Per-thread `requests` session for connection pooling across hours.
- Fast byte-level token check before JSON parsing to skip irrelevant
  lines.
- ParquetWriter-based streaming append with JSON-stringified nested
  fields for stable schema across heterogeneous event types.
- Reproducible benchmarks under `benchmarks/`.
- JOSS-style paper draft under `paper/`.
- MIT license, CITATION.cff, Zenodo deposit.

[0.2.1]: https://github.com/aravpanwar/gharc/releases/tag/v0.2.1
[0.2.0]: https://github.com/aravpanwar/gharc/releases/tag/v0.2.0
[0.1.5]: https://github.com/aravpanwar/gharc/releases/tag/v0.1.5
[0.1.4]: https://github.com/aravpanwar/gharc/releases/tag/v0.1.4
[0.1.3]: https://github.com/aravpanwar/gharc/releases/tag/v0.1.3
[0.1.2]: https://github.com/aravpanwar/gharc/releases/tag/v0.1.2
[0.1.1]: https://github.com/aravpanwar/gharc/releases/tag/v0.1.1
[0.1.0]: https://github.com/aravpanwar/gharc/releases/tag/v0.1.0
