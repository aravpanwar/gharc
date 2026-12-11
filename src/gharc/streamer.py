import requests
import gzip
import json
import concurrent.futures
import threading
import time
import os
import socket
import tempfile
from datetime import datetime
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.util.retry import Retry
from tqdm import tqdm
from .utils import get_url_for_time, date_range, logger
from .filters import passes_filters, passes_prefilter, prefilter_groups
from .storage import DataWriter

try:
    import orjson
    HAS_ORJSON = True
except ImportError:
    HAS_ORJSON = False

_thread_local = threading.local()


class _StoppableRetry(Retry):
    """Let the run's stop signal interrupt urllib3's retry delay.

    urllib3 waits inside the request call between retries, up to about half a
    minute through a burst of 503s. Waiting on the worker's stop signal
    instead lets Ctrl+C end that wait.
    """

    def sleep(self, response=None):
        stop = getattr(_thread_local, "stop", None)
        if stop is None:
            return super().sleep(response)
        delay = None
        if self.respect_retry_after_header and response is not None:
            delay = self.get_retry_after(response)
        if delay is None:
            delay = self.get_backoff_time()
        if stop.wait(delay):
            raise _HourStopped("stopped during a retry backoff")


def get_robust_session():
    """Creates a requests session with retry logic."""
    session = requests.Session()
    retry_strategy = _StoppableRetry(
        total=5,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["HEAD", "GET", "OPTIONS"]
    )
    adapter = _StoppableAdapter(max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session

def _session_for_thread() -> requests.Session:
    # Reuse one HTTP session per worker to retain its connection pool.
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = get_robust_session()
        _thread_local.session = session
    return session

# Return values for download_resumable: the file is here, the archive does not
# exist (a known GHArchive gap, not worth retrying), or a retryable failure.
DOWNLOAD_OK = "ok"
DOWNLOAD_MISSING = "missing"
DOWNLOAD_RETRY = "retry"

DOWNLOAD_ATTEMPTS = 14


class _HourStopped(RuntimeError):
    """Raised inside a worker when the run asked in-flight hours to give up."""


class _OutputFailed(Exception):
    """Writing the output or saving the checkpoint failed for an hour."""

    def __init__(self, ts, cause):
        super().__init__(str(cause))
        self.ts = ts
        self.cause = cause


def _raise_if_stopped(stop, url):
    if stop is not None and stop.is_set():
        raise _HourStopped(f"stopped before {url} finished")


def _live_socket(sock):
    # TLS inside TLS (an HTTPS download through an https:// proxy) reaches us
    # as urllib3's SSLTransport, which is not a socket; the socket it reads
    # from is its `.socket`. A socket whose handle has moved into a TLS
    # wrapper reports fileno -1, and closing it would wake nothing.
    while sock is not None and not isinstance(sock, socket.socket):
        sock = getattr(sock, "socket", None)
    if sock is None or sock.fileno() == -1:
        return None
    return sock


def _response_socket(response):
    # The socket is the only handle another thread can use to wake a read that
    # is blocked on a stalled link. On a kept-alive connection it stays on the
    # urllib3 connection; when the server will close the connection after the
    # response, http.client moves it onto the response's file instead.
    connection = getattr(response.raw, "connection", None)
    sock = getattr(connection, "sock", None)
    if sock is None:
        fp = getattr(getattr(response.raw, "_fp", None), "fp", None)
        sock = getattr(getattr(fp, "raw", None), "_sock", None)
    return sock


def _shut(sock):
    # shutdown wakes a blocked read on Linux and macOS but not on Windows, where
    # only closing the handle does. A plain close() is deferred while the HTTP
    # response's file still holds the socket, so the socket's real close is
    # used when it exists.
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        getattr(sock, "_real_close", sock.close)()
    except OSError:
        pass


class _RunStop(threading.Event):
    """Stop signal shared by a run's workers.

    Setting it also shuts down the socket of every download in progress. A
    worker blocked reading from a stalled connection would otherwise notice
    the stop only when the read timeout expired, more than two minutes later.
    """

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._sockets = set()

    def watch(self, response):
        """Track a streaming response's socket; returns a handle for unwatch."""
        return self.watch_socket(_response_socket(response))

    def watch_socket(self, sock):
        """Track a socket directly; returns a handle for unwatch."""
        sock = _live_socket(sock)
        if sock is None:
            return None
        with self._lock:
            if not self.is_set():
                self._sockets.add(sock)
                return sock
        _shut(sock)
        return None

    def unwatch(self, sock):
        if sock is not None:
            with self._lock:
                self._sockets.discard(sock)

    def set(self):
        with self._lock:
            super().set()
            sockets = list(self._sockets)
            self._sockets.clear()
        for sock in sockets:
            _shut(sock)


class _StoppableConnection:
    """Mixin that lets a stop reach a request still waiting for its headers.

    requests hands back a response only once the headers have arrived, so the
    response's socket can be watched only after that. A server that accepts
    the request and never answers would otherwise hold a stopped worker until
    the read timeout. The connection itself watches its socket while it waits
    for the headers, using the stop signal that process_single_hour leaves on
    the worker thread.

    Through a proxy, an HTTPS request first asks the proxy to open a tunnel
    and waits for its answer inside connect(), before any request is sent.
    The new socket is therefore also watched from the moment it is connected
    until connect() returns. With an https:// proxy, the connection is
    wrapped in TLS before the tunnel request, which empties the original
    socket, so the tunnel wait watches the wrapped socket that is live at
    that point. Opening the TCP connection and the TLS handshakes are still
    bounded by the connect timeout instead.
    """

    _connecting = None

    def _new_conn(self, *args, **kwargs):
        sock = super()._new_conn(*args, **kwargs)
        stop = getattr(_thread_local, "stop", None)
        if isinstance(stop, _RunStop):
            self._connecting = (stop, stop.watch_socket(sock))
        return sock

    def connect(self, *args, **kwargs):
        try:
            return super().connect(*args, **kwargs)
        finally:
            if self._connecting is not None:
                stop, watched = self._connecting
                self._connecting = None
                stop.unwatch(watched)

    def _tunnel(self, *args, **kwargs):
        stop = getattr(_thread_local, "stop", None)
        watched = stop.watch_socket(self.sock) if isinstance(stop, _RunStop) else None
        try:
            return super()._tunnel(*args, **kwargs)
        finally:
            if watched is not None:
                stop.unwatch(watched)

    def getresponse(self, *args, **kwargs):
        stop = getattr(_thread_local, "stop", None)
        watched = stop.watch_socket(self.sock) if isinstance(stop, _RunStop) else None
        try:
            return super().getresponse(*args, **kwargs)
        finally:
            if watched is not None:
                stop.unwatch(watched)


class _StoppableHTTPConnection(_StoppableConnection, HTTPConnection):
    pass


class _StoppableHTTPSConnection(_StoppableConnection, HTTPSConnection):
    pass


class _StoppableHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _StoppableHTTPConnection


class _StoppableHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _StoppableHTTPSConnection


class _StoppableAdapter(HTTPAdapter):
    """requests adapter whose connections let a stop wake the header wait."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = _STOPPABLE_POOLS

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        # Requests through a proxy (HTTP_PROXY, HTTPS_PROXY or the system
        # settings) use a separate manager, which needs the same pools. SOCKS
        # proxies bring their own pool classes and keep them.
        manager = super().proxy_manager_for(proxy, **proxy_kwargs)
        if not proxy.lower().startswith("socks"):
            manager.pool_classes_by_scheme = _STOPPABLE_POOLS
        return manager


_STOPPABLE_POOLS = {
    "http": _StoppableHTTPConnectionPool,
    "https": _StoppableHTTPSConnectionPool,
}


def download_resumable(url: str, temp_path: str, session: requests.Session,
                       stop: threading.Event = None) -> str:
    """Download a file with resume capability.

    Returns ``DOWNLOAD_OK`` once the file is in place, ``DOWNLOAD_MISSING`` if
    the server says the archive does not exist (HTTP 404 or 410), or
    ``DOWNLOAD_RETRY`` for a transient failure the caller should retry. If
    ``stop`` is set mid-transfer the download is abandoned and reported as
    ``DOWNLOAD_RETRY``; the caller checks ``stop`` before retrying.
    """
    resume_header = {}
    mode = 'wb'
    if os.path.exists(temp_path):
        current_size = os.path.getsize(temp_path)
        if current_size > 0:
            resume_header = {'Range': f'bytes={current_size}-'}
            mode = 'ab'
            # Log resume offsets above 1 MiB.
            if current_size > 1024 * 1024:
                tqdm.write(f"   Resuming from {current_size/(1024*1024):.1f} MB")

    try:
        with session.get(url, headers=resume_header, stream=True, timeout=(34, 134)) as r:
            watched = stop.watch(r) if isinstance(stop, _RunStop) else None
            try:
                if r.status_code == 416: # Range not satisfiable (file done)
                    return DOWNLOAD_OK
                if r.status_code in (404, 410):
                    logger.debug(f"HTTP {r.status_code} for {url} (archive not present)")
                    return DOWNLOAD_MISSING
                if r.status_code not in [200, 206]:
                    logger.debug(f"HTTP {r.status_code} for {url}")
                    return DOWNLOAD_RETRY

                if r.status_code == 200 and mode == 'ab':
                    mode = 'wb'

                with open(temp_path, mode) as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if stop is not None and stop.is_set():
                            return DOWNLOAD_RETRY
                        if chunk:
                            f.write(chunk)
            finally:
                if watched is not None:
                    stop.unwatch(watched)
        return DOWNLOAD_OK
    except Exception as e:
        logger.debug(f"Download attempt failed for {url}: {e}")
        return DOWNLOAD_RETRY

def _sweep_archive(path, url, groups, repos, event_types, orgs, actors, stop):
    """Read one downloaded hour and return the events that pass the filters."""
    results = []
    try:
        with gzip.open(path, 'rb') as f:
            for line in f:
                _raise_if_stopped(stop, url)
                try:
                    if HAS_ORJSON:
                        if not passes_prefilter(line, groups):
                            continue
                        event = orjson.loads(line)
                    else:
                        decoded = line.decode('utf-8')
                        if not passes_prefilter(decoded, groups):
                            continue
                        event = json.loads(decoded)

                    if passes_filters(event, repos, event_types, orgs, actors):
                        results.append(event)
                except Exception:
                    # GHArchive occasionally has malformed lines; expected at low rates.
                    continue
    except _HourStopped:
        raise
    except Exception as e:
        # A gzip read error means the download is truncated or corrupt, so the
        # events read so far are incomplete. Fail the hour on a gzip read
        # error so a JSONL rerun retries it instead of recording it as done.
        raise RuntimeError(f"couldn't read archive {url}: {e}") from e
    return results


def process_single_hour(dt: datetime, repos: list, event_types: list,
                        orgs: list = None, actors: list = None,
                        stop: threading.Event = None):
    """Download one hour, keep matching events, delete the temp file.

    Returns the list of events matching the filters (possibly empty), or None if
    GHArchive has no archive for that hour (a known gap), so the caller can tell
    an absent hour apart from an hour that simply had no matches. Setting
    ``stop`` from another thread makes the hour raise at its next downloaded
    chunk, retry, backoff or archive line; a run's ``_RunStop`` also wakes a
    read that is blocked on a stalled connection, including one still waiting
    for the response headers. Opening a connection is bounded by the connect
    timeout instead.
    """
    url = get_url_for_time(dt)
    groups = prefilter_groups(repos, event_types, orgs, actors)
    # orjson parses bytes directly, so matching the tokens as bytes lets a
    # rejected line skip UTF-8 decoding as well as parsing.
    if HAS_ORJSON:
        groups = [[t.encode('utf-8') for t in tokens] for tokens in groups]

    session = _session_for_thread()
    fd, temp_path = tempfile.mkstemp(suffix=".json.gz")
    os.close(fd)
    # The retry policy and the connections run inside requests, where no
    # argument can reach them, so they read the stop signal from thread-local
    # state.
    _thread_local.stop = stop

    try:
        for _ in range(DOWNLOAD_ATTEMPTS):
            _raise_if_stopped(stop, url)
            status = download_resumable(url, temp_path, session, stop)
            if status == DOWNLOAD_OK:
                break
            if status == DOWNLOAD_MISSING:
                logger.debug(f"No archive available at {url}")
                return None
            _raise_if_stopped(stop, url)
            if stop is not None:
                stop.wait(2)
            else:
                time.sleep(2)
        else:
            # Fail the hour after the last attempt for the same reason: a
            # JSONL rerun retries it instead of recording it as empty.
            raise RuntimeError(
                f"failed to download {url} after {DOWNLOAD_ATTEMPTS} attempts "
                f"(run with --debug for details)"
            )

        return _sweep_archive(temp_path, url, groups, repos, event_types,
                              orgs, actors, stop)
    finally:
        _thread_local.stop = None
        if os.path.exists(temp_path):
            os.remove(temp_path)


class _RunMarker:
    """Tracks which hours have been completed so a crashed run can resume.

    State lives next to the output file as <output>.state.json. The fingerprint
    of the run (window + filters) is stored alongside the done-hour list, so
    re-running with different filters against the same output triggers a clear
    error rather than silently mixing data.
    """

    def __init__(self, output_path, fingerprint):
        self._path = str(output_path) + ".state.json"
        self._fingerprint = fingerprint
        self._done = set()
        # The JSONL output size in bytes, recorded after flushing the last
        # completed hour. A resume truncates any bytes past it.
        self._marker_offset = 0
        if os.path.exists(self._path):
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
            except (json.JSONDecodeError, OSError):
                logger.warning(f"State file {self._path} unreadable, starting fresh")
                return
            if payload.get("fingerprint") != fingerprint:
                raise ValueError(
                    f"state file {self._path} belongs to a different run "
                    f"(window or filters changed); remove it or use a new --output"
                )
            self._done = set(payload.get("done_hours", []))
            self._marker_offset = payload.get("committed_offset", 0)

    def __len__(self):
        return len(self._done)

    @property
    def marker_offset(self):
        return self._marker_offset

    def is_done(self, ts):
        return ts.isoformat() in self._done

    def mark_done(self, ts, offset=0):
        done = self._done | {ts.isoformat()}
        # Write to a temporary file and rename it into place so a crash mid-write
        # cannot truncate the existing state and lose all completed hours. Called
        # only from the main thread, so there is no concurrent writer.
        #
        # The in-memory state only advances once the file is in place. If the
        # write fails, a later save must not record this hour as done, or a
        # rerun would trust rows that the saved offset never covered.
        tmp_path = self._path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "fingerprint": self._fingerprint,
                    "done_hours": sorted(done),
                    "committed_offset": offset,
                },
                f,
            )
        os.replace(tmp_path, self._path)
        self._done = done
        self._marker_offset = offset

    def clear(self):
        if os.path.exists(self._path):
            os.remove(self._path)


class _NoMarker:
    """No-op resume state used for Parquet output.

    A closed Parquet file cannot be appended to, so a Parquet run can never be
    resumed. Tracking completed hours would only add a sidecar file that a
    rerun could never use, and rewriting it every hour is wasted work, so
    Parquet runs use this no-op instead.
    """

    marker_offset = 0

    def __len__(self):
        return 0

    def is_done(self, ts):
        return False

    def mark_done(self, ts, offset=0):
        pass

    def clear(self):
        pass


def _run_fingerprint(start, end, repos, event_types, orgs, actors):
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "repos": sorted(repos) if repos else None,
        "event_types": sorted(event_types) if event_types else None,
        "orgs": sorted(orgs) if orgs else None,
        "actors": sorted(actors) if actors else None,
    }


def _sweep_hours(executor, run_hour, hours, depth, interval=0.5):
    """Run hours on the executor and yield ``(hour, future)`` as each finishes.

    Only ``depth`` hours are queued at a time, and the next one is submitted as
    each finishes. The limit bounds the number of futures each wait watches;
    with a whole window queued up front, every wait rescanned all of them (over
    a third of a core for ten years of hours).

    The wait times out every ``interval`` seconds because an untimed wait
    blocks on a lock that Ctrl+C cannot interrupt on Windows. The timeout
    returns control to the interpreter, which then raises KeyboardInterrupt.
    """
    hours = iter(hours)
    pending = {}

    def submit_next():
        hour = next(hours, None)
        if hour is not None:
            pending[executor.submit(run_hour, hour)] = hour

    for _ in range(depth):
        submit_next()
    while pending:
        done, _ = concurrent.futures.wait(
            pending, timeout=interval,
            return_when=concurrent.futures.FIRST_COMPLETED,
        )
        for future in done:
            submit_next()
            yield pending.pop(future), future


def _reconcile_jsonl_marker(output, marker_offset):
    """Truncate a JSONL output to its resume checkpoint before appending.

    Bytes past ``marker_offset`` belong to an hour that was not recorded as
    done, so they are truncated and the hour is written once. An output
    shorter than the checkpoint was truncated or deleted after the checkpoint
    was written, so the checkpoint no longer matches it and the run stops.
    """
    size = os.path.getsize(output) if os.path.exists(output) else 0
    if size < marker_offset:
        raise ValueError(
            f"output {output} is shorter than its resume checkpoint "
            f"({size} < {marker_offset} bytes); it looks truncated or "
            f"deleted, so remove {output}.state.json to start the window over"
        )
    if size > marker_offset:
        with open(output, "r+b") as f:
            f.truncate(marker_offset)


def process_range(start, end, repos, event_types, output, workers,
                  orgs=None, actors=None):
    """Stream-and-filter GHArchive over [start, end) and write matching events.

    Hours in the range are dispatched to a thread pool. Each worker downloads
    the corresponding GHArchive file, applies the filters, and returns
    matching events. The main thread writes them through a DataWriter
    (Parquet via streaming append, or JSONL).

    Crash safety: for JSONL output a `<output>.state.json` file records which
    hours have finished, so restarting the same command picks up where it left
    off. The state file is removed on clean completion. Parquet writers cannot
    append to a closed file, so Parquet output keeps no state file and a rerun
    starts the window over, replacing the earlier file. Use JSONL for runs that
    may need to be resumed and convert afterwards with ``gharc convert``.

    Args:
        start: Inclusive start datetime (rounded to the hour).
        end: Exclusive end datetime (rounded to the hour).
        repos: Optional list of ``owner/name`` repository filters; ``None``
            keeps all repos.
        event_types: Optional list of GHArchive event-type filters
            (e.g. ``["PushEvent", "PullRequestEvent"]``); ``None`` keeps all
            event types.
        output: Path to the output file. Suffix ``.parquet`` or ``.jsonl``
            selects the writer.
        workers: Size of the thread pool. Network-bound on residential
            connections; values above 4 give diminishing returns.
        orgs: Optional list of repository owners to keep (an event passes when
            its owner is listed, or its repo matches ``repos``); ``None`` keeps
            all owners.
        actors: Optional list of actor logins to keep; ``None`` keeps all
            actors.
    """
    fingerprint = _run_fingerprint(start, end, repos, event_types, orgs, actors)
    # Parquet cannot be appended to, so it can never be resumed; skip state
    # tracking for it rather than write a sidecar file no rerun could use.
    if str(output).endswith(".parquet"):
        marker = _NoMarker()
    else:
        marker = _RunMarker(output, fingerprint)

    resuming = len(marker) > 0
    writer = DataWriter(output, append=resuming)
    if resuming and not writer.is_parquet:
        _reconcile_jsonl_marker(output, marker.marker_offset)
    all_timestamps = list(date_range(start, end))
    todo = [t for t in all_timestamps if not marker.is_done(t)]
    skipped = len(all_timestamps) - len(todo)
    if skipped:
        logger.info(f"Resuming: skipping {skipped} hours already in state file")

    if not todo:
        writer.close()
        marker.clear()
        logger.info(f"Nothing to do; output already complete at {output}")
        return

    failed = []
    missing = 0
    # Manage the executor directly rather than with a `with` block, whose exit
    # calls shutdown(wait=True) and would keep downloading every queued hour
    # after Ctrl+C. Pending hours can be cancelled; hours already running
    # cannot, so they are told to stop through `stop`.
    stop = _RunStop()
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)

    def run_hour(ts):
        return process_single_hour(ts, repos, event_types, orgs, actors, stop=stop)

    try:
        with tqdm(
            total=len(todo),
            desc="Processing",
            unit="hr",
            smoothing=0,
            dynamic_ncols=True,
        ) as pbar:

            for ts, future in _sweep_hours(executor, run_hour, todo, depth=workers * 2):
                pbar.update(1)
                try:
                    data = future.result()
                except Exception as exc:
                    failed.append(ts)
                    tqdm.write(f"Worker exception for {ts}: {exc}")
                    continue
                try:
                    if data is None:
                        # No archive published for this hour (a known gap).
                        missing += 1
                    else:
                        for record in data:
                            writer.write(record)
                    # Record the output size in bytes after flushing the hour,
                    # so a resume can skip the hour and truncate anything a
                    # later, unfinished hour wrote past it.
                    writer.flush()
                    offset = os.path.getsize(output) if os.path.exists(output) else 0
                    marker.mark_done(ts, offset)
                except Exception as exc:
                    raise _OutputFailed(ts, exc) from exc
    except _OutputFailed as exc:
        # A failed download only costs that hour, but a failed write or
        # checkpoint leaves the output and the saved offset out of step.
        # Carrying on would flush the stale buffer with the next hour and
        # checkpoint an offset covering rows from an hour that is not done,
        # which a rerun then duplicates. Stop instead: drop the unsaved rows
        # and leave the last good checkpoint for the rerun to trim back to.
        stop.set()
        executor.shutdown(wait=False, cancel_futures=True)
        writer.buffer.clear()
        try:
            writer.close()
        except Exception:
            # The output is already being abandoned; the original error is
            # the one worth reporting.
            pass
        if writer.is_parquet:
            hint = "rerun to start the window over"
        else:
            hint = "rerun the same command to resume from the last saved hour"
        raise RuntimeError(
            f"couldn't write {output} after the hour {exc.ts:%Y-%m-%d %H:00}: "
            f"{exc.cause}; {hint}"
        ) from exc.cause
    except KeyboardInterrupt:
        # Rows buffered for an hour that was not marked done are dropped.
        # KeyboardInterrupt is re-raised so an API caller sees the normal
        # interrupt; the CLI turns it into a non-zero exit.
        stop.set()
        executor.shutdown(wait=False, cancel_futures=True)
        writer.buffer.clear()
        writer.close()
        if writer.is_parquet:
            logger.warning(
                "Interrupted; stopping. Parquet output cannot resume, so rerun "
                "to start the window over."
            )
        else:
            logger.warning("Interrupted; stopping. Rerun the same command to resume.")
        raise
    finally:
        executor.shutdown(wait=True)

    writer.close()

    if missing:
        logger.info(
            f"{missing} of {len(todo)} hours had no published archive and were "
            f"counted as zero events."
        )

    if failed:
        # Signal the failure rather than reporting a clean finish over partial
        # output. JSONL keeps its marker so a rerun retries only the failed
        # hours; Parquet never had one, so its rerun starts the window over.
        if writer.is_parquet:
            hint = (
                "rerun to start the window over, or use JSONL output to retry "
                "only the failed hours"
            )
        else:
            hint = "rerun the same command to retry the failed hours"
        raise RuntimeError(
            f"failed {len(failed)} of {len(todo)} hours, so {output} is "
            f"incomplete; {hint}"
        )

    marker.clear()
    logger.info(f"Done! Data written to {output}")
