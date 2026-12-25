import csv
import io
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

from minecraft_realtime_v2.tick_log import export_csv


TESTS = Path(__file__).parent
OBSERVER = TESTS.parent / "game/server/src/main/java/io/minecraftrealtime/observer"


def run_writer_test(name, directory, *dependencies):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("Java writer integration requires a JDK")
    sources = [OBSERVER / f"{source}.java" for source in (name, *dependencies)]
    subprocess.run(["javac", "-d", directory, *sources, TESTS / f"{name}Test.java"],
                   check=True, timeout=30)
    subprocess.run(["java", "-ea", "-cp", directory, f"io.minecraftrealtime.observer.{name}Test", directory],
                   check=True, timeout=20)


def test_event_log_retries_in_order_without_dropping_or_duplicating_lines(tmp_path):
    run_writer_test("EventLog", tmp_path)


def test_telemetry_writer_keeps_events_and_coalesces_pending_snapshots(tmp_path):
    run_writer_test("TelemetryWriter", tmp_path, "EventLog")


@pytest.fixture(scope="module")
def logs(tmp_path_factory):
    directory = tmp_path_factory.mktemp("tick-logs")
    run_writer_test("TickLog", directory)
    return directory


def test_writer_drains_partial_batch_and_preserves_timing(logs):
    csv_file = io.StringIO()
    with (logs / "normal.bin").open("rb") as source:
        export_csv(source, csv_file)
    rows = list(csv.DictReader(io.StringIO(csv_file.getvalue())))
    assert [r["tick"] for r in rows] == ["41", "42", "43"]
    assert [r["duration_ms"] for r in rows] == ["2.0", "80.0", "1.0"]
    assert [r["interval_ms"] for r in rows] == ["", "50.0", "80.0"]
    assert int(rows[2]["start_unix_ms"]) - int(rows[0]["start_unix_ms"]) == 130


def test_blocked_writer_drops_without_overwriting_and_recovers(logs):
    csv_file = io.StringIO()
    with (logs / "overflow.bin").open("rb") as source, pytest.raises(ValueError, match="dropped 2048 ticks"):
        export_csv(source, csv_file)
    rows = list(csv.DictReader(io.StringIO(csv_file.getvalue())))
    assert [int(r["tick"]) for r in rows] == [*range(1, 2049), 4097]
    assert rows[-1]["interval_ms"] == ""


@pytest.mark.parametrize("tail", [b"", b"partial", struct.pack(">iqq", -1, 2, 0)])
def test_incomplete_logs_retain_readable_samples_and_report_failure(tail):
    data = struct.pack(">8sq", b"MCTICK01", 1000) + struct.pack(">iqq", 3, 0, 500_000)
    csv_file = io.StringIO()
    with pytest.raises(ValueError, match="footer"):
        export_csv(io.BytesIO(data + tail), csv_file)
    assert csv_file.getvalue().endswith("3,0,500000,1000,0.5,\n")


def test_tick_gap_is_reported_even_with_a_clean_footer():
    data = struct.pack(">8sq", b"MCTICK01", 1000)
    data += struct.pack(">iqq", 3, 0, 500_000) + struct.pack(">iqq", 6, 150_000_000, 151_000_000)
    data += struct.pack(">iqq", -1, 2, 0)
    csv_file = io.StringIO()
    with pytest.raises(ValueError, match="2 missing tick numbers"):
        export_csv(io.BytesIO(data), csv_file)
    assert csv_file.getvalue().endswith("6,150000000,151000000,1150,1.0,\n")
