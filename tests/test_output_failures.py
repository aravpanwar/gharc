"""A failed write or checkpoint must not leave a rerun with duplicate rows."""
import json
import os
from datetime import datetime
from unittest.mock import patch

import pytest

from gharc import storage
from gharc.streamer import _RunMarker, _run_fingerprint, process_range

START = datetime(2024, 1, 1, 0)
END = datetime(2024, 1, 1, 3)


def one_row_per_hour(dt, repos, event_types, orgs=None, actors=None, stop=None):
    return [{"id": str(dt.hour)}]


def run(out):
    with patch("gharc.streamer.process_single_hour", side_effect=one_row_per_hour):
        process_range(START, END, None, None, str(out), 1)


def ids(out):
    return sorted(json.loads(line)["id"] for line in out.read_text(encoding="utf-8").splitlines())


def test_write_failure_stops_the_run_and_the_rerun_has_no_duplicates(tmp_path):
    out = tmp_path / "out.jsonl"
    real_flush = storage.DataWriter.flush
    calls = {"n": 0}

    def disk_fills_up(self):
        # The second hour's flush gets its row onto disk, then fails the way
        # a full disk does, leaving the row both written and still buffered.
        calls["n"] += 1
        if calls["n"] == 2 and self.buffer:
            with open(self.filename, "a", encoding="utf-8") as f:
                f.write(json.dumps(self.buffer[0]) + "\n")
            raise OSError("no space left on device")
        return real_flush(self)

    with patch.object(storage.DataWriter, "flush", disk_fills_up):
        with pytest.raises(RuntimeError, match="couldn't write"):
            run(out)

    run(out)

    assert ids(out) == ["0", "1", "2"]
    assert not (tmp_path / "out.jsonl.state.json").exists()


def test_checkpoint_failure_stops_the_run_and_the_rerun_has_no_duplicates(tmp_path):
    out = tmp_path / "out.jsonl"
    real_replace = os.replace
    calls = {"n": 0}

    def locked_on_second_save(src, dst):
        if str(dst).endswith(".state.json"):
            calls["n"] += 1
            if calls["n"] == 2:
                raise PermissionError("state file is locked")
        return real_replace(src, dst)

    with patch("gharc.streamer.os.replace", locked_on_second_save):
        with pytest.raises(RuntimeError, match="couldn't write"):
            run(out)

    saved = json.loads((tmp_path / "out.jsonl.state.json").read_text(encoding="utf-8"))
    # Only the hour whose save succeeded is recorded.
    assert saved["done_hours"] == ["2024-01-01T00:00:00"]

    run(out)

    assert ids(out) == ["0", "1", "2"]
    assert not (tmp_path / "out.jsonl.state.json").exists()


def test_failed_save_does_not_reach_the_next_save(tmp_path):
    out = tmp_path / "out.jsonl"
    marker = _RunMarker(str(out), _run_fingerprint(START, END, None, None, None, None))
    marker.mark_done(datetime(2024, 1, 1, 0), 10)

    with patch("gharc.streamer.os.replace", side_effect=PermissionError("locked")):
        with pytest.raises(PermissionError):
            marker.mark_done(datetime(2024, 1, 1, 1), 20)

    assert not marker.is_done(datetime(2024, 1, 1, 1))
    assert marker.marker_offset == 10


def test_rerun_with_nothing_left_removes_the_state_file(tmp_path):
    out = tmp_path / "out.jsonl"
    out.write_bytes(b'{"id": "0"}\n')
    marker = _RunMarker(str(out), _run_fingerprint(START, END, None, None, None, None))
    for hour in range(3):
        marker.mark_done(datetime(2024, 1, 1, hour), out.stat().st_size)

    run(out)

    assert not (tmp_path / "out.jsonl.state.json").exists()
    assert ids(out) == ["0"]
