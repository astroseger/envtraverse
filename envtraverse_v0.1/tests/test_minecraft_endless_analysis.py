"""Read-only endless Minecraft reports from saved and in-progress sessions."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from analysis_scripts.minecraft_realtime import analysis_endless_v1 as analysis


def write(path, *values):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(v) + "\n" for v in values), encoding="utf-8")
    return path


def game(root, alias="one", status="running"):
    path = root / "run_mc/sessions" / alias
    write(path / "session.json", {"task_id": "kill_ender_dragon", "status": status, "ready_at": 100,
                                 "settings": {"seed_mode": "sequence", "difficulty": "hard"}})
    (path / "attempts").mkdir()
    return path


def world(path, n, started, status="running"):
    directory = path / "attempts" / f"{n:06d}"
    write(directory / "session.json", {"ready_at": started, "status": status, "settings": {"seed": n - 1}})
    return directory


def event(seq, kind, time, **data):
    return {"seq": seq, "type": kind, "time_ms": time * 1000, "data": data}


def result(reason, at, elapsed):
    success = reason == "goal_achieved"
    return {"status": "succeeded" if success else "failed", "success": success, "reason": reason,
            "finished_at": at, "elapsed_seconds": elapsed}


def usage(root, alias, cost):
    path = root / "run" / alias
    server = path / "server/server.log"
    server.parent.mkdir(parents=True)
    server.write_text(f"2027-01-01T00:00:00+0000 INFO [MainThread] env-server.server: "
                      f"starting requested_game_id={alias} game_id=kill_ender_dragon\n", encoding="utf-8")
    write(path / "run/agent.log", {"type": "thread.started", "thread_id": "one"},
          {"type": "turn.completed", "usage": {"output_tokens": cost}})


def test_separate_lives_and_recorded_session_cost(tmp_path):
    path = game(tmp_path, status="closed")
    usage(tmp_path, path.name, 2_300_000)
    write(path / "events.jsonl", {"type": "attempt_started", "time": 100, "attempt": 1},
          {"type": "retry", "attempt": 1, "time": 128}, {"type": "attempt_started", "time": 154, "attempt": 2})
    write(path / "result.json", result("goal_achieved", 190, 90))
    first = world(path, 1, 100, "closed")
    second = world(path, 2, 154, "closed")
    events = [event(1, "craft", 104, item="minecraft:shield", count=1),
              event(2, "kill", 105, entity_type="minecraft:sheep", credited_to_player=True),
              event(3, "dimension_change", 106, dimension="minecraft:the_nether", from_dimension="minecraft:overworld"),
              event(4, "death", 120, dimension="minecraft:the_nether")]
    write(first / "events.jsonl", *events)
    write(first / "telemetry/events.jsonl", *events,
          event(5, "kill", 121, entity_type="minecraft:blaze", credited_to_player=True))
    write(first / "result.json", result("death", 120, 20))
    write(first / "verdict_state.json", {"recorded_at": 120, "state": {
        "time_ms": 119500, "last_event_seq": 3, "player": {"alive": True, "inventory": [
            {"item": "minecraft:torch", "count": 2, "section": "main"},
            {"item": "minecraft:torch", "count": 5, "section": "main"},
            {"item": "minecraft:golden_boots", "count": 1, "section": "armor"},
            {"item": "minecraft:shield", "count": 1, "section": "offhand"},
        ]}}})
    write(first / "telemetry/state.json", {"time_ms": 126000, "player": None, "counters": {"dragon_kills": 1}})
    (first / "containers.log").write_text(
        "[00:02:00] [Server thread/INFO]: AgentPlayer tried to swim in lava\n", encoding="utf-8")
    write(second / "events.jsonl", event(1, "craft", 156, item="minecraft:shield", count=1),
          event(2, "dimension_change", 180, dimension="minecraft:the_end"),
          event(3, "dragon_defeated", 188, credited_to_player=True),
          {"type": "goal_achieved", "time": 189, "data": result("goal_achieved", 189, 35)})
    for attempt in (first, second):
        write(attempt / "actions.jsonl", {"action_id": 1, "accepted": True, "action": {"id": "key_press"}},
              {"type": "action_applied", "seq": 1, "data": {"action": {"id": "key_press"}}},
              {"action_id": 2, "accepted": False, "action": {"id": "key_press"}})

    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["elapsed_seconds"], g["cost_tokens"]) == ("completed", 90, 2_300_000)
    assert (g["attempt_count"], g["started_attempts"], g["deaths"], g["retries"]) == (2, 2, 1, 1)
    assert (g["wait_seconds"], g["restart_seconds"], g["accepted_actions"]) == (8, 26, 2)
    assert g["death_causes"] == {"Lava": 1}
    assert [g["reached"][key] for key in ("nether", "end", "dragon", "shield")] == [1, 1, 1, 2]
    a, b = g["attempts"]
    assert a["seed"] == 0
    assert a["kills"] == {"minecraft:sheep": 1}
    assert a["crafted"] == {"minecraft:shield": 1}
    assert a["milestones"] == {"nether": 6, "shield": 4}
    assert b["milestones"] == {"end": 26, "dragon": 34, "shield": 2}
    assert b["result_source"] == "events.jsonl"
    snapshot = a["inventory_snapshot"]
    assert snapshot["elapsed_seconds"] == 19.5 and snapshot["alive"]
    assert snapshot["main"] == {"minecraft:torch": 7}
    assert snapshot["armor"] == {"minecraft:golden_boots": 1}
    assert snapshot["offhand"] == {"minecraft:shield": 1}
    assert b["inventory_snapshot"] is None
    report = analysis.render_report([g])
    assert "Death in Nether" in report and "tried to swim in lava" in report
    assert "2.30" in report and "00:00:34" in report


def test_live_then_dead_waiting_then_restarting(tmp_path):
    path = game(tmp_path)
    attempt = world(path, 1, 100)
    write(attempt / "telemetry/state.json", {"time_ms": 105000, "player": {
        "alive": True, "inventory": [], "dimension": "minecraft:overworld"}})
    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["elapsed_seconds"]) == ("running", 5)
    (a,) = g["attempts"]
    assert a["inventory_snapshot"]["source"] == "telemetry/state.json"
    assert a["advancements"] is None
    assert a["accepted_actions"] is None
    assert a["kills"] is None
    write(attempt / "events.jsonl", event(1, "death", 106, direct_attacker={"name": "Drowned"}))
    write(attempt / "result.json", result("death", 106, 6))
    write(attempt / "telemetry/state.json", {"time_ms": 112000, "player": None})
    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["elapsed_seconds"], g["wait_seconds"]) == ("waiting_for_retry", 12, 6)
    assert g["death_causes"] == {"Drowned": 1}
    write(path / "events.jsonl", {"type": "retry", "attempt": 1, "time": 113})
    world(path, 2, None, "starting")
    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["wait_seconds"], g["started_attempts"]) == ("restarting", 7, 1)


def test_timeout_during_restart_and_unstarted_world(tmp_path):
    path = game(tmp_path, status="closed")
    write(world(path, 1, 100, "closed") / "result.json", result("death", 105, 5))
    write(path / "events.jsonl", {"type": "retry", "attempt": 1, "time": 108})
    failed = world(path, 2, None, "closed")
    write(failed / "result.json", dict(result("startup_failed", 130, 0), status="error"))
    write(failed / "verdict_state.json", {"state": None})
    write(path / "result.json", result("minecraft_task_timeout", 125, 25))
    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["reason"], g["restart_seconds"]) == ("failed", "minecraft_task_timeout", 17)
    assert (g["attempt_count"], g["started_attempts"], g["deaths"]) == (2, 1, 1)
    assert g["attempts"][1]["outcome"] == "error"
    assert g["reached"]["dragon"] == 0


def test_death_precedes_verdict_and_later_records_do_not_count(tmp_path):
    path = game(tmp_path)
    attempt = world(path, 1, 100)
    write(attempt / "events.jsonl",
          event(1, "death", 108, dimension="minecraft:overworld"),
          event(2, "kill", 109, entity_type="minecraft:blaze", credited_to_player=True))
    write(attempt / "telemetry/state.json", {
        "time_ms": 112000, "player": {"inventory": []}, "counters": {"dragon_kills": 1}})
    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["wait_seconds"]) == ("waiting_for_retry", 4)
    (a,) = g["attempts"]
    assert (a["elapsed_seconds"], a["kills"], a["milestones"]) == (8, {}, {})
    assert a["inventory_snapshot"] is None


def test_timeout_precedes_late_death(tmp_path):
    path = game(tmp_path, status="closed")
    attempt = world(path, 1, 100, "closed")
    write(attempt / "events.jsonl", event(1, "join", 100), event(2, "death", 112))
    write(path / "result.json", result("minecraft_task_timeout", 110, 10))
    (g,) = analysis.analyze_run(tmp_path)
    assert (g["outcome"], g["deaths"]) == ("failed", 0)
    assert g["attempts"][0]["elapsed_seconds"] == 10


def test_closed_partial_archive_and_independent_sessions(tmp_path):
    path = game(tmp_path, status="closed")
    directory = world(path, 1, 100, "closed")
    write(directory / "result.json", result("goal_achieved", 121, 21))
    other = game(tmp_path, alias="two")
    directory = world(other, 1, 100)
    events = write(directory / "events.jsonl", event(1, "join", 100))
    with events.open("a") as f:
        f.write('{"time":')
    snapshot = write(tmp_path / "outside.json", {"counters": {"dragon_kills": 1}})
    (directory / "verdict_state.json").symlink_to(snapshot)
    usage(tmp_path, "two", 10)
    a, b = analysis.analyze_run(tmp_path)
    assert a["outcome"] == "unknown" and a["cost_tokens"] is None
    assert b["outcome"] == "running" and b["cost_tokens"] == 10
    assert b["reached"]["dragon"] == 0
    assert any("malformed" in w for w in b["warnings"])
    assert any("outside" in w for w in b["warnings"])


def test_json_cli_from_another_directory_and_no_writes(tmp_path):
    path = game(tmp_path)
    world(path, 1, 100)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    run = subprocess.run([sys.executable, str(Path(analysis.__file__).resolve()), str(tmp_path), "--json"],
                         cwd=tmp_path, text=True, capture_output=True, check=True)
    assert json.loads(run.stdout)["games"][0]["task_id"] == "kill_ender_dragon"
    assert before == {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}


def test_no_endless_sessions(tmp_path):
    (tmp_path / "run_mc/sessions/regular").mkdir(parents=True)
    with pytest.raises(ValueError, match="No endless"):
        analysis.analyze_run(tmp_path)
