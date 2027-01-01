#!/usr/bin/env python3
"""Report the lives of an endless Real-Time Minecraft experiment.

Usage: python3 analysis_endless_v1.py /path/to/experiment [--json]
Reads only run/ and run_mc/. Live results reflect the latest recorded data.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from analysis_scripts.minecraft_realtime import analysis_v1 as base
from analysis_scripts.minecraft_realtime.analysis_v1 import display, duration, items, number, timestamp
from analysis_scripts.minecraft_realtime.endless_progress import DIMENSIONS, MILESTONES, progress


def interval(start, end):
    return max(0, end - start) if start is not None and end is not None else None


def latest(*times):
    return max((t for t in times if t is not None), default=None)


def outcome(result, status):
    if result.get("success") is True:
        return "completed"
    if result.get("reason") == "death":
        return "death"
    if result.get("success") is False:
        return result.get("status") if result.get("status") in ("error", "invalid", "cancelled") else "failed"
    return status if status in ("running", "starting") else "unknown"


def inventory_snapshot(state, source, started):
    player = state.get("player")
    if not isinstance(player, dict) or not isinstance(player.get("inventory"), list):
        return None
    sections = {name: Counter() for name in ("main", "armor", "offhand")}
    for stack in player["inventory"]:
        if isinstance(stack, dict) and isinstance(stack.get("item"), str) and base.count(stack.get("count")):
            section = stack.get("section", "main")
            if section in sections:
                sections[section][stack["item"]] += stack["count"]
    sampled = timestamp(state)
    return {"source": source, "sampled_at": sampled, "elapsed_seconds": interval(started, sampled),
            "alive": player.get("alive"), **sections}


def death_details(directory, reader, state, deaths):
    # One life per world. Server chat supplies environmental causes that
    # trusted death events alone cannot distinguish (e.g. lava vs falling).
    data = deaths[0].get("data", {}) if deaths else {}
    name = data.get("name") or state.get("expected_player") or "AgentPlayer"
    messages = base.death_messages(directory, {str(name)}, reader)
    text = messages[0][1] if len(messages) == 1 else ""
    attacker = data.get("direct_attacker")
    cause = attacker.get("name") if isinstance(attacker, dict) else None
    return {"cause": base.environmental_cause(text) or cause or "Unknown",
            "message": text or None, "dimension": data.get("dimension"),
            "time": timestamp(deaths[0]) if deaths else None}


def analyze_attempt(directory, reader, n, start_event, session_end):
    metadata = reader.object(directory / "session.json")
    settings = metadata.get("settings") or {}
    events = base.merged_events(directory, reader)
    result, result_source = base.recorded_result(directory, events, reader)
    started = number(metadata.get("ready_at"))
    if started is None:
        started = timestamp(start_event)
    elapsed = number(result.get("elapsed_seconds"))
    ended = number(result.get("finished_at"))
    if ended is None and elapsed is not None and started is not None:
        ended = started + elapsed
    if not result:
        # A death event can arrive before the monitor saves the verdict.
        ended = next((timestamp(e) for e in events if e.get("type") == "death"), None)
        if session_end is not None and ended is not None and ended > session_end:
            ended = None

    # The monitor keeps recording after the verdict, including during retries.
    # A later death or kill in that tail must not count toward this life.
    state = reader.object(directory / "verdict_state.json").get("state")
    telemetry = reader.object(directory / "telemetry/state.json")
    source = "verdict_state.json"
    if not isinstance(state, dict) or not state:
        state, source = telemetry, "telemetry/state.json"
    observed = latest(number(metadata.get("created_at")), started, ended, timestamp(telemetry), timestamp(state),
                      next((timestamp(e) for e in reversed(events) if timestamp(e) is not None), None))
    if session_end is not None:
        observed = min(session_end, observed) if observed is not None else session_end
    cutoff = min((t for t in (ended, session_end) if t is not None), default=None)
    if cutoff is not None:
        events = [e for e in events if timestamp(e) is None or timestamp(e) <= cutoff]
        if timestamp(state) is not None and timestamp(state) > cutoff:
            state = {}

    stats, deaths = base.gameplay_stats(events, state, reader)
    status = outcome(result, metadata.get("status"))
    death = None
    if status == "death" or stats["deaths"]:
        death = death_details(directory, reader, state, deaths)
        if not result:
            status = "death"
    if elapsed is None:
        elapsed = interval(started, ended if ended is not None else observed)
    accepted, action_types = base.action_stats(directory, reader)
    evidence = progress(directory, reader, events, state, stats, started, cutoff if cutoff is not None else observed)
    furthest = next((d for d in reversed(DIMENSIONS) if d in evidence["dimensions"]), None)
    return {
        "number": n, "seed": settings.get("seed", start_event.get("seed")), "started_at": started,
        "finished_at": ended, "observed_through": observed, "elapsed_seconds": elapsed,
        "outcome": status, "reason": result.get("reason"), "result_source": result_source,
        "death": death, "accepted_actions": accepted, "action_types": action_types,
        "kill_count": sum(stats["kills"].values()) if stats["kills"] is not None else None,
        "kills": stats["kills"], "crafted": stats["crafted"], "furthest_dimension": furthest, **evidence,
        "inventory_snapshot": inventory_snapshot(state, source, started),
    }


def retry_times(attempts, starts, retries, end):
    """Attribute each transition to the life that requested it."""
    by_number = {a["number"]: a for a in attempts}
    for n, attempt in by_number.items():
        requested = timestamp(retries.get(n, {}))
        next_start = timestamp(starts.get(n + 1, {}))
        if next_start is None:
            next_start = by_number.get(n + 1, {}).get("started_at")
        attempt["retry_at"] = requested
        attempt["wait_seconds"] = attempt["restart_seconds"] = None
        if attempt["death"] and (n in retries or n == attempts[-1]["number"]):
            until = requested if n in retries else end
            attempt["wait_seconds"] = interval(attempt["finished_at"], until)
        if n in retries:
            attempt["restart_seconds"] = interval(requested, next_start if next_start is not None else end)


def analyze_game(root, directory, costs):
    reader = base.Reader(root)
    metadata = reader.object(directory / "session.json")
    settings = metadata.get("settings") or {}
    events = list(reader.events(directory / "events.jsonl"))
    starts = {e["attempt"]: e for e in events if e.get("type") == "attempt_started" and base.count(e.get("attempt"))}
    retries = {e["attempt"]: e for e in events if e.get("type") == "retry" and base.count(e.get("attempt"))}
    # Only the outer verdict answers whether the whole task succeeded. In a
    # live game avoid scanning potentially hundreds of thousands of observations.
    if metadata.get("status") in ("running", "starting"):
        result, source = base.recorded_result(directory, events, reader)
    else:
        result, source = base.saved_result(root, directory.name, directory, events, reader)
    finished = number(result.get("finished_at"))
    paths = {int(p.name): p for p in (directory / "attempts").iterdir() if p.name.isdecimal() and p.is_dir()}
    for n in starts.keys() | retries.keys():
        if n not in paths:
            reader.warn(f"Missing directory for attempt {n}")
            paths[n] = directory / "attempts" / f"{n:06d}"
    attempts = [analyze_attempt(paths[n], reader, n, starts.get(n, {}), finished) for n in sorted(paths)]
    if base.count(result.get("attempts")) is not None and result["attempts"] != len(attempts):
        reader.warn(f"Session lists {result['attempts']} attempts but found {len(attempts)} records")

    started = number(metadata.get("ready_at"))
    if started is None and attempts:
        started = attempts[0]["started_at"]
    end = finished
    if end is None:
        end = latest(*(a["observed_through"] for a in attempts), *(timestamp(e) for e in events))
    elapsed = number(result.get("elapsed_seconds"))
    if elapsed is None:
        elapsed = interval(started, end)
    retry_times(attempts, starts, retries, end)
    status = outcome(result, metadata.get("status"))
    if status == "running" and attempts:
        last = attempts[-1]
        if last["number"] in retries or last["outcome"] == "starting":
            status = "restarting"
        elif last["death"]:
            status = "waiting_for_retry"
    if status == "unknown":
        reader.warn("No overall task verdict was saved")

    causes = Counter(a["death"]["cause"] for a in attempts if a["death"])
    reached = Counter(key for a in attempts for key in a["milestones"])
    actions = [a["accepted_actions"] for a in attempts if a["accepted_actions"] is not None]
    return {
        "session_id": directory.name, "task_id": metadata.get("task_id") or result.get("task_id", "unknown"),
        "difficulty": settings.get("difficulty"), "seed_mode": settings.get("seed_mode"),
        "outcome": status, "reason": result.get("reason"), "result_source": source,
        "started_at": started, "finished_at": finished, "observed_through": end, "elapsed_seconds": elapsed,
        "attempt_count": len(attempts), "started_attempts": sum(a["started_at"] is not None for a in attempts),
        "deaths": sum(causes.values()), "death_causes": causes, "retries": len(retries),
        "wait_seconds": sum(a["wait_seconds"] or 0 for a in attempts),
        "restart_seconds": sum(a["restart_seconds"] or 0 for a in attempts),
        "reached": {key: reached[key] for key, _ in MILESTONES},
        "accepted_actions": sum(actions) if actions else None,
        "missing_action_logs": [a["number"] for a in attempts if a["accepted_actions"] is None],
        "cost_tokens": costs.get(directory.name), "attempts": attempts, "warnings": reader.warnings,
    }


def analyze_run(root):
    root = Path(root).expanduser().resolve()
    sessions = [p for p in (root / "run_mc/sessions").glob("*")
                if (p / "attempts").resolve().is_relative_to(root / "run_mc") and (p / "attempts").is_dir()]
    if not sessions:
        raise ValueError(f"No endless Minecraft sessions found under {root}/run_mc/sessions")
    reader = base.Reader(root)
    costs = base.session_costs(root, reader)
    games = [analyze_game(root, path, costs) for path in sessions]
    for game in games:
        game["warnings"] = reader.warnings + game["warnings"]
    return sorted(games, key=lambda g: (g["started_at"] if g["started_at"] is not None else float("inf"), g["session_id"]))


DIMENSION_NAMES = {"minecraft:overworld": "Overworld", "minecraft:the_nether": "Nether", "minecraft:the_end": "End"}


def dimension_name(value):
    return DIMENSION_NAMES.get(value, value or "?")


def table(headers, rows):
    def row(values):
        return "| " + " | ".join("?" if v is None else display(v) for v in values) + " |"
    return [row(headers), row(["---"] * len(headers)), *(row(values) for values in rows)]


def outcome_text(record):
    if record.get("death") and record["outcome"] == "death":
        return "Death – " + record["death"]["cause"]
    label = record["outcome"].replace("_", " ").capitalize()
    reason = record["reason"]
    return f"{label} ({reason})" if reason and reason not in ("goal_achieved", "cancelled") else label


def progress_cells(attempt, columns):
    milestones = attempt["milestones"]
    yield attempt["number"]
    for key, _ in columns:
        if key not in milestones:
            yield "—"
        else:
            yield duration(milestones[key]) if milestones[key] is not None else "yes"


def details(a):
    lines = [f"### Attempt {a['number']} · {display(outcome_text(a))}", ""]
    if a["death"]:
        death = a["death"]
        text = death["message"] or death["cause"]
        lines.append(f"- Death in {display(dimension_name(death['dimension']))} · {display(text)}")
    if a["wait_seconds"] is not None:
        lines.append(f"- Waiting for retry · {duration(a['wait_seconds'])}")
    if a["restart_seconds"] is not None:
        lines.append(f"- Restart · {duration(a['restart_seconds'])}")
    dimensions = ", ".join(display(dimension_name(d)) for d in a["dimensions"])
    lines.extend([f"- Visited · {dimensions or 'unknown'}", f"- Credited kills · {items(a['kills'])}",
                  f"- Crafted · {items(a['crafted'])}"])
    if a["advancements"] is None:
        lines.append("- Advancements unavailable (no saved server log)")
    else:
        names = [f"{display(v['name'])} ({duration(v['elapsed_seconds'])})" for v in a["advancements"]]
        lines.append("- Advancements · " + (", ".join(names) or "none recorded"))
    snapshot = a["inventory_snapshot"]
    if snapshot is None:
        lines.append("- Inventory snapshot unavailable")
    else:
        clock = duration(snapshot["elapsed_seconds"])
        life = {True: "alive", False: "dead"}.get(snapshot["alive"], "unknown")
        death_time = a["death"] and a["death"]["time"]
        timing = ""
        if death_time is not None and snapshot["sampled_at"] is not None:
            delta = death_time - snapshot["sampled_at"]
            timing = f", {abs(delta):.3f} s {'before' if delta >= 0 else 'after'} death"
        lines += [f"- Inventory snapshot at {clock} ({life}{timing}, `{snapshot['source']}`)",
                  f"  - Main · {items(snapshot['main'])}", f"  - Armor · {items(snapshot['armor'])}",
                  f"  - Offhand · {items(snapshot['offhand'])}"]
    return lines


def render_report(games):
    lines = []
    for game in games:
        attempts = game["attempts"]
        cost = game["cost_tokens"]
        reached = game["reached"]
        lines += [f"# {display(game['task_id'])} · {display(game['session_id'])}", "",
                  "## Experiment summary", ""]
        lines += table(["Outcome", "Difficulty", "Seed mode", "Duration", "Attempts", "Worlds ready",
                        "Deaths", "Actions", "Cost tokens (M)"],
                       [(outcome_text(game), game["difficulty"], game["seed_mode"], duration(game["elapsed_seconds"]),
                         game["attempt_count"], game["started_attempts"], game["deaths"], game["accepted_actions"],
                         None if cost is None else f"{cost / 1_000_000:,.2f}")])
        lines.append("")
        if game["observed_through"] is not None and game["finished_at"] is None:
            as_of = datetime.fromtimestamp(game["observed_through"], timezone.utc)
            lines.append(f"- Latest record · {as_of:%Y-%m-%d %H:%M:%S UTC}")
        lines += [f"- Attempts reaching the Nether · {reached['nether']}, "
                  f"the End · {reached['end']}, defeating the dragon · {reached['dragon']}",
                  f"- Death causes · {items(game['death_causes'])}",
                  f"- Retries · {game['retries']}, waiting after death · {duration(game['wait_seconds'])}, "
                  f"restarting · {duration(game['restart_seconds'])}"]
        if game["missing_action_logs"]:
            numbers = ", ".join(map(str, game["missing_action_logs"]))
            lines.append(f"- Action total covers recorded inputs only. Missing action logs for attempts {numbers}.")
        lines.extend(f"- Warning · {display(w)}" for w in game["warnings"])
        lines += ["", "## Attempts", ""]
        rows = [(a["number"], a["seed"], duration(a["elapsed_seconds"]), a["accepted_actions"],
                 a["kill_count"], dimension_name(a["furthest_dimension"]), outcome_text(a)) for a in attempts]
        lines += table(["Attempt", "Seed", "Duration", "Actions", "Kills", "Furthest dimension", "Outcome"], rows)
        lines += ["", "## Progress by attempt", "",
                  "Times run from world readiness to the first recorded milestone. "
                  "“yes” means the time is unknown. “—” means no evidence was recorded.",
                  "Full iron armor means all four pieces were crafted. Diamonds! comes from server chat."]
        for columns in (MILESTONES[:7], MILESTONES[7:]):
            lines.append("")
            lines += table(["Attempt", *(label for _, label in columns)], (progress_cells(a, columns) for a in attempts))
        lines += ["", "## Attempt details"]
        for a in attempts:
            lines += ["", *details(a)]
        lines.append("")
    return "\n".join(lines).rstrip()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_root", type=Path, help="Experiment directory containing run/ and run_mc/")
    parser.add_argument("--json", action="store_true", help="Print structured JSON instead of Markdown")
    args = parser.parse_args(argv)
    try:
        games = analyze_run(args.run_root)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"games": games}, indent=2, ensure_ascii=False, allow_nan=False) if args.json else render_report(games))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
