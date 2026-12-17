#!/usr/bin/env python3
"""Check recorded Minecraft server ticks for short stalls and sustained slowdowns."""
from __future__ import annotations

import argparse
from collections import deque
import json
import math
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.server.environments.minecraft_realtime.tick_log import read_tick_log


SECOND = 1_000_000_000
MS = 1_000_000


class RollingTPS:
    """Minimum number of tick starts per second in a full sliding time window."""

    def __init__(self, seconds: int):
        self.seconds = seconds
        self.span = seconds * SECOND
        self.starts = deque()
        self.minimum = None
        self.at = None

    def add(self, tick: int, start: int):
        # A count can only fall when a tick leaves the window. Check every
        # (anchor, anchor + span], including a tick exactly on the right edge.
        cutoff = start - self.span
        while self.starts and self.starts[0][1] <= cutoff:
            anchor = self.starts.popleft()
            count = len(self.starts) + int(anchor[1] == cutoff)
            rate = count / self.seconds
            if self.minimum is None or rate < self.minimum:
                self.minimum = rate
                self.at = anchor
        self.starts.append((tick, start))


def logs(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    for directory in (path / "run_mc/sessions", path / "sessions", path):
        if directory.is_dir() and directory.name == "sessions":
            if not directory.resolve().is_relative_to(path):
                raise ValueError(f"Sessions directory outside {path}")
            return [session / "telemetry/ticks.bin" for session in sorted(directory.iterdir())
                    if session.is_dir() and not session.is_symlink()]
    if (path / "telemetry").is_dir() or (path / "session.json").is_file():
        return [path / "telemetry/ticks.bin"]
    if (path / "ticks.bin").is_file():
        return [path / "ticks.bin"]
    return []


def metadata(path: Path) -> dict:
    if not path.resolve().is_relative_to(path.parent):
        raise ValueError(f"Metadata outside session directory at {path}")
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def task_bounds(info: dict, result: dict, epoch_ms: int) -> tuple[int, int | None]:
    ready, finished = info.get("ready_at"), result.get("finished_at")
    if ready is None or finished is None:
        return 0, None
    if not all(type(t) in (int, float) and math.isfinite(t) for t in (ready, finished)) or finished < ready:
        raise ValueError("Invalid task timestamps")
    return round(ready * SECOND) - epoch_ms * MS, round(finished * SECOND) - epoch_ms * MS


def analyze(path: Path, *, gap_ms=100.0, min_tps=19.0, all_ticks=False) -> dict:
    path = path.absolute()
    session = path.parent.parent if path.parent.name == "telemetry" else None
    report = {"session_id": session.name if session else path.name, "task_id": None,
              "scope": "full log", "warnings": [], "errors": []}
    windows = [RollingTPS(1), RollingTPS(10)]
    count = intervals = elapsed = long_gaps = 0
    peak_gap = peak_duration = 0
    previous = gap_at = duration_at = None
    origin = 0
    stop = None

    def position(tick, start):
        return f"tick {tick} (+{(start - origin) / SECOND:.3f}s)"

    try:
        if session:
            if not path.resolve().is_relative_to(session):
                raise ValueError(f"Tick log outside session directory at {path}")
            info = metadata(session / "session.json")
            if isinstance(info.get("task_id"), str):
                report["task_id"] = info["task_id"]
        if not path.is_file():
            raise ValueError(f"Missing tick log at {path}")
        with path.open("rb") as source:
            epoch_ms, records = read_tick_log(source)
            if session and not all_ticks:
                origin, stop = task_bounds(info, metadata(session / "result.json"), epoch_ms)
                if stop is not None:
                    report["scope"] = "task"

            for tick, start, end in records:
                # Keep the bracketing starts to catch stalls crossing either task boundary.
                prior, previous = previous, (tick, start)
                if start < origin or (stop is not None and prior is not None and prior[1] > stop):
                    continue
                if prior is not None:
                    last_tick, last_start = prior
                    if tick == last_tick + 1:
                        left = max(origin, last_start)
                        right = start if stop is None else min(start, stop)
                        gap = right - left
                        # Only complete intervals belong in the average TPS denominator.
                        if left == last_start and right == start:
                            intervals += 1
                            elapsed += gap
                        if gap >= gap_ms * MS:
                            long_gaps += 1
                        if gap > peak_gap:
                            peak_gap = gap
                            gap_at = (last_tick, left)
                    else:
                        # Never count time across missing samples as a server stall.
                        for window in windows:
                            window.starts.clear()
                if stop is not None and start > stop:
                    continue
                duration = (end if stop is None else min(stop, end)) - start
                if duration > peak_duration:
                    peak_duration = duration
                    duration_at = (tick, start)
                for window in windows:
                    window.add(tick, start)
                count += 1
    except (OSError, ValueError, OverflowError) as exc:
        report["errors"].append(str(exc))

    if not elapsed and not report["errors"]:
        report["errors"].append("Too few consecutive tick starts to measure TPS")
    report.update(ticks=count, average_tps=intervals * SECOND / elapsed if elapsed else None,
                  max_gap_ms=peak_gap / MS if gap_at else None, long_gaps=long_gaps,
                  max_gap_after_tick=gap_at[0] if gap_at else None,
                  max_duration_ms=peak_duration / MS if count else None)
    warnings = report["warnings"]
    if long_gaps:
        unit = "gap" if long_gaps == 1 else "gaps"
        warnings.append(f"{long_gaps} {unit} >= {gap_ms:g} ms, longest {peak_gap / MS:.2f} ms "
                        f"between {position(*gap_at)} and tick {gap_at[0] + 1}")
    if peak_duration >= gap_ms * MS and (not long_gaps or duration_at != gap_at):
        warnings.append(f"{position(*duration_at)} took {peak_duration / MS:.2f} ms")
    for window in windows:
        report[f"min_{window.seconds}s_tps"] = window.minimum
        report[f"min_{window.seconds}s_start_tick"] = window.at[0] if window.at else None
        if window.minimum is not None and window.minimum < min_tps:
            warnings.append(f"{window.minimum:.2f} TPS below {min_tps:g} over {window.seconds}s "
                            f"starting at {position(*window.at)}")
    if elapsed and windows[0].minimum is None and report["average_tps"] < min_tps:
        warnings.append(f"Short sample averaged {report['average_tps']:.2f} TPS below {min_tps:g}")
    return report


def render(game: dict) -> str:
    def show(key):
        return "n/a" if game[key] is None else f"{game[key]:.2f}"

    name = game["session_id"]
    if game["task_id"]:
        name = f"{game['task_id']} [{name}]"
    lines = [f"{name} ({game['scope']}, {game['ticks']} ticks)  "
             f"avg {show('average_tps')} TPS  min 1s {show('min_1s_tps')}  min 10s {show('min_10s_tps')}  "
             f"max gap {show('max_gap_ms')} ms  max tick {show('max_duration_ms')} ms"]
    lines.extend(f"  WARNING  {warning}" for warning in game["warnings"])
    lines.extend(f"  INCOMPLETE  {error}" for error in game["errors"])
    if not game["warnings"] and not game["errors"]:
        lines.append("  OK  No slowdown detected")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Experiment, run_mc, session directory, or ticks.bin")
    parser.add_argument("--gap-ms", type=float, default=100, help="Warn at this tick duration or gap (default 100 ms)")
    parser.add_argument("--min-tps", type=float, default=19, help="Warn below this rolling TPS (default 19)")
    parser.add_argument("--all-ticks", action="store_true", help="Include startup and ticks after the task verdict")
    parser.add_argument("--json", action="store_true", help="Print structured JSON")
    args = parser.parse_args(argv)
    if not all(math.isfinite(n) and n > 0 for n in (args.gap_ms, args.min_tps)):
        parser.error("Thresholds must be positive finite numbers")
    try:
        paths = logs(args.path.expanduser().resolve())
        if not paths:
            raise ValueError(f"No Minecraft sessions or tick log found at {args.path}")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    games = [analyze(path, gap_ms=args.gap_ms, min_tps=args.min_tps, all_ticks=args.all_ticks) for path in paths]
    if args.json:
        print(json.dumps({"games": games}, indent=2, allow_nan=False))
    else:
        print("\n".join(render(game) for game in games))
    return int(any(game["errors"] for game in games))


if __name__ == "__main__":
    raise SystemExit(main())
