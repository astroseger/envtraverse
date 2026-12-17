"""Regression checks for tick timing on archived Minecraft sessions."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import subprocess
import sys

import pytest

from analysis_scripts.minecraft_realtime import analyze_ticks as analysis


def log(path, starts_ms, *, duration_ms=2, skip=(), dropped=0, footer=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as file:
        file.write(struct.pack(">8sq", b"MCTICK01", 1_000_000))
        written = 0
        for tick, start in enumerate(starts_ms, 1):
            if tick in skip:
                continue
            file.write(struct.pack(">iqq", tick, start * 1_000_000, (start + duration_ms) * 1_000_000))
            written += 1
        if footer:
            file.write(struct.pack(">iqq", -1, written, dropped))
    return path


def task(session: Path, ready, finished):
    (session / "session.json").write_text(json.dumps({"task_id": "kill_zombie", "ready_at": ready}))
    (session / "result.json").write_text(json.dumps({"finished_at": finished}))


def test_normal_20_tps_includes_exact_right_edge(tmp_path):
    path = log(tmp_path / "ticks.bin", range(0, 10_001, 50))
    report = analysis.analyze(path)
    assert report["average_tps"] == report["min_1s_tps"] == report["min_10s_tps"] == 20
    assert report["max_duration_ms"] == 2
    assert report["max_gap_ms"] == 50
    assert not report["warnings"] and not report["errors"]
    assert "No slowdown detected" in analysis.render(report)


def test_catch_up_keeps_average_at_20_but_stall_is_reported(tmp_path):
    starts = list(range(0, 15_001, 50))
    # A 410 ms gap followed by nine intervals of 10 ms.
    starts[101:110] = range(5410, 5500, 10)
    path = log(tmp_path / "ticks.bin", starts)
    game = analysis.analyze(path)
    assert game["average_tps"] == 20
    assert game["min_1s_tps"] == 12
    assert game["long_gaps"] == 1
    assert game["max_gap_after_tick"] == 101
    assert game["max_gap_ms"] == 410
    assert "tick 101 (+5.000s)" in analysis.render(game)
    assert "WARNING" in analysis.render(game)
    assert not analysis.analyze(path, gap_ms=500, min_tps=12)["warnings"]


def test_sustained_slowdown_without_a_long_gap(tmp_path):
    path = log(tmp_path / "ticks.bin", range(0, 15_001, 60))
    game = analysis.analyze(path)
    assert game["long_gaps"] == 0
    assert game["min_1s_tps"] == 16
    assert game["min_10s_tps"] == 16.6
    assert any("over 10s" in w for w in game["warnings"])


def test_only_task_time_by_default_and_full_log_on_request(tmp_path, capsys):
    directory = tmp_path / "run_mc/sessions/example"
    path = log(directory / "telemetry/ticks.bin", [0, 400, *range(450, 2501, 50), 3000])
    task(directory, 1000.5, 1002.5)
    for arg in (tmp_path, tmp_path / "run_mc", directory, path):
        assert analysis.main([str(arg), "--json"]) == 0
        game, = json.loads(capsys.readouterr().out)["games"]
        assert game["scope"] == "task" and game["task_id"] == "kill_zombie"
        assert game["ticks"] == 41 and not game["warnings"]
    assert analysis.analyze(path, all_ticks=True)["long_gaps"] == 2


def test_gap_crossing_deadline_is_clipped(tmp_path):
    path = log(tmp_path / "telemetry/ticks.bin", [0, 50, 100, 150, 800])
    task(tmp_path, 1000, 1000.4)
    game = analysis.analyze(path)
    assert game["max_gap_ms"] == 250
    assert game["average_tps"] == 20
    assert game["long_gaps"] == 1


def test_missing_ticks_do_not_look_like_stalls(tmp_path):
    path = log(tmp_path / "ticks.bin", range(0, 1500, 50), skip=range(8, 17), dropped=9)
    game = analysis.analyze(path)
    assert game["min_1s_tps"] is None
    assert game["average_tps"] == 20 and game["max_gap_ms"] == 50
    assert not game["warnings"] and "dropped 9" in game["errors"][0]
    assert "INCOMPLETE" in analysis.render(game)


def test_invalid_and_missing_logs_do_not_hide_other_sessions(tmp_path, capsys):
    directory = tmp_path / "run_mc/sessions"
    (directory / "a").mkdir(parents=True)
    log(directory / "b/telemetry/ticks.bin", [0, 300, 350], footer=False)
    log(directory / "c/telemetry/ticks.bin", [0, 50, 100])
    (directory / "d/telemetry").mkdir(parents=True)
    (directory / "d/telemetry/ticks.bin").write_bytes(b"wrong format" * 2)
    assert analysis.main([str(tmp_path), "--json"]) == 1
    a, b, c, d = json.loads(capsys.readouterr().out)["games"]
    assert "Missing tick log" in a["errors"][0]
    assert b["long_gaps"] == 1 and b["warnings"] and "Incomplete" in b["errors"][0]
    assert c["average_tps"] == 20 and not c["errors"]
    assert "Unknown tick log format" in d["errors"][0]


def test_cli_from_another_directory_warns_about_slow_final_tick(tmp_path):
    path = log(tmp_path / "ticks.bin", [0], duration_ms=100)
    result = subprocess.run([sys.executable, analysis.__file__, path], capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 1  # Can't estimate TPS from one tick.
    assert "WARNING" in result.stdout and "took 100.00 ms" in result.stdout
    assert "INCOMPLETE" in result.stdout


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_invalid_threshold(tmp_path, value):
    with pytest.raises(SystemExit, match="2"):
        analysis.main([str(tmp_path), "--gap-ms", value])
