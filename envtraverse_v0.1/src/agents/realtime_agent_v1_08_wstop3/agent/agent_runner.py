from __future__ import annotations

import argparse
from contextlib import nullcontext
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from threading import Event

from account_rotation import active_account, prepare_home
from agent import LOG_FILE
from session_inspector import SESSION_HEADER_PATH, SessionInspection, inspect_sessions


ROOT = Path(__file__).resolve().parent
AGENT_PATH = ROOT / "agent.py"
RUNNER_LOG_FILE = ROOT / "agent_runner.log"

# Environment initialization may wait for a long Docker build without agent.log output.
DEFAULT_SUPERVISOR_INACTIVITY_TIMEOUT_SECONDS = 2 * 60 * 60.0
MAX_RECOVERY_ATTEMPTS = 10
POLL_SECONDS = 5.0
# The controller allows 20 seconds for the entire container to stop.
TERMINATE_GRACE_SECONDS = 5.0


def log(message: str) -> None:
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S %z")
    line = f"{timestamp} {message}"
    print(line, flush=True)
    with RUNNER_LOG_FILE.open("a", encoding="utf-8") as log_fh:
        log_fh.write(line + "\n")


def build_agent_command(
    *,
    game_name: str | None,
    recovery: bool,
    model: str,
    reasoning_effort: str,
) -> list[str]:
    command = [
        sys.executable,
        str(AGENT_PATH),
        "--model",
        model,
        "--reasoning-effort",
        reasoning_effort,
    ]
    if recovery:
        command.append("--recovery")
    else:
        if game_name is None:
            raise RuntimeError("game_name is required for master mode.")
        command.extend(["--master", game_name])
    return command


def start_agent(command: list[str]) -> subprocess.Popen[bytes]:
    log(f"agent_runner.py: starting {' '.join(command)}")
    return subprocess.Popen(command, cwd=ROOT, start_new_session=True)


def terminate_agent(process: subprocess.Popen[bytes]) -> None:
    # A crashed agent can leave Codex running in its process group. Wait for
    # those writers too before returning auth.json or starting another agent.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        return

    deadline = time.monotonic() + TERMINATE_GRACE_SECONDS
    while True:
        process.poll()
        try:
            if time.monotonic() >= deadline:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
                return
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            process.wait()
            return
        time.sleep(0.05)


def stop_conditions_met(inspection: SessionInspection) -> bool:
    return inspection.terminal


def inspect_and_should_stop() -> bool:
    if not SESSION_HEADER_PATH.is_file():
        return False
    try:
        inspection = inspect_sessions()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        # A failed status check must not bypass the watchdog. Recovery checks
        # the same session before sending any further prompts.
        log(f"agent_runner.py: session inspection failed ({type(exc).__name__})")
        return False
    log_inspection(inspection)
    return stop_conditions_met(inspection)


def log_inspection(inspection: SessionInspection) -> None:
    log(
        "agent_runner.py: inspection "
        f"step_index={inspection.step_index} "
        f"terminal={inspection.terminal}"
    )


def log_idle_seconds(started_at: float) -> float:
    try:
        last_activity_at = max(LOG_FILE.stat().st_mtime, started_at)
    except FileNotFoundError:
        last_activity_at = started_at
    return time.time() - last_activity_at


def wait_for_agent(
    process: subprocess.Popen[bytes], label: str, stopping: Event, *,
    inactivity_timeout_seconds: float = DEFAULT_SUPERVISOR_INACTIVITY_TIMEOUT_SECONDS,
) -> None:
    started_at = time.time()
    while not stopping.is_set():
        return_code = process.poll()
        if return_code is not None:
            log(f"agent_runner.py: {label} stopped with exit code {return_code}")
            return

        idle_seconds = log_idle_seconds(started_at)
        if idle_seconds >= inactivity_timeout_seconds:
            log(
                "agent_runner.py: agent.log is stale for "
                f"{int(idle_seconds)} seconds; stopping {label}"
            )
            return

        stopping.wait(POLL_SECONDS)


def ensure_fresh_runner_paths() -> None:
    if RUNNER_LOG_FILE.exists():
        raise FileExistsError(f"Fresh supervised run requires this path to be absent: {RUNNER_LOG_FILE}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the agent with recovery supervision.")
    parser.add_argument("GAME_NAME")
    parser.add_argument("--accounts", nargs="+", help="Rotate these Codex accounts in order on recovery.")
    parser.add_argument("--model", default="gpt-5.5")
    parser.add_argument("--reasoning-effort", default="medium")
    parser.add_argument(
        "--supervisor-inactivity-timeout-seconds",
        type=float,
        default=DEFAULT_SUPERVISOR_INACTIVITY_TIMEOUT_SECONDS,
        help="Seconds without agent.log updates before stopping the agent (default: 7200).",
    )
    parser.add_argument(
        "--recovery-delay-seconds",
        type=float,
        default=0.0,
        help="Seconds to wait before every recovery attempt (default: 0).",
    )
    parser.add_argument(
        "--max-recovery-attempts",
        type=int,
        default=MAX_RECOVERY_ATTEMPTS,
        help="Maximum number of recovery attempts; 0 disables recovery (default: 10).",
    )
    args = parser.parse_args(argv)
    if (not math.isfinite(args.supervisor_inactivity_timeout_seconds)
            or args.supervisor_inactivity_timeout_seconds <= 0):
        parser.error("--supervisor-inactivity-timeout-seconds must be a finite, positive number of seconds")
    if not math.isfinite(args.recovery_delay_seconds) or args.recovery_delay_seconds < 0:
        parser.error("--recovery-delay-seconds must be a finite, non-negative number of seconds")
    if args.max_recovery_attempts < 0:
        parser.error("--max-recovery-attempts must be a non-negative integer")
    return args


def supervise(args: argparse.Namespace, stopping: Event) -> int:
    home = prepare_home(args.accounts) if args.accounts else None
    for attempt in range(args.max_recovery_attempts + 1):
        if attempt:
            if args.recovery_delay_seconds > 0:
                log(f"agent_runner.py: waiting {args.recovery_delay_seconds:g} seconds before recovery")
                if stopping.wait(args.recovery_delay_seconds):
                    break
                if inspect_and_should_stop():
                    log("agent_runner.py: stop condition met; stopping supervisor")
                    return 0
            log(f"agent_runner.py: recovery attempt {attempt}/{args.max_recovery_attempts}")

        if stopping.is_set():
            break
        command = build_agent_command(
            game_name=None if attempt else args.GAME_NAME, recovery=bool(attempt),
            model=args.model, reasoning_effort=args.reasoning_effort,
        )
        if home is None:
            credentials = nullcontext()
        else:
            account = args.accounts[attempt % len(args.accounts)]
            log(f"agent_runner.py: using Codex account {account}")
            credentials = active_account(home, account)
        with credentials:
            if stopping.is_set():
                break
            process = start_agent(command)
            try:
                wait_for_agent(
                    process, "recovery" if attempt else "master", stopping,
                    inactivity_timeout_seconds=args.supervisor_inactivity_timeout_seconds,
                )
            finally:
                if home is not None or process.poll() is None:
                    terminate_agent(process)

        # Return credentials before any HTTP check or recovery delay.
        if stopping.is_set():
            break
        if not SESSION_HEADER_PATH.is_file():
            label = "recovery" if attempt else "master"
            log(f"agent_runner.py: {label} stopped without a saved session; not entering recovery")
            return process.returncode or 0
        if inspect_and_should_stop():
            log("agent_runner.py: stop condition met; stopping supervisor")
            return 0
    else:
        log(f"agent_runner.py: recovery attempt limit reached ({args.max_recovery_attempts}); stopping supervisor")
        return 0

    log("agent_runner.py: interrupted")
    return 130


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    ensure_fresh_runner_paths()
    stopping = Event()

    def request_stop(_signum, _frame):
        # Defer shutdown through credential moves and Popen construction.
        stopping.set()

    previous = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return supervise(args, stopping)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
