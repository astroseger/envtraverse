"""Offline process-tree fixture for the real FreeHand supervisor.

The supervisor and ProcessScope are production code. Only the agent executable,
local paths, and polling/grace constants are substituted; no accounts or model
services are used. Every child has a finite fallback lifetime.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import types


def identity(pid: int) -> dict | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, ValueError, IndexError):
        return None
    return {"pid": pid, "started": fields[19], "state": fields[0],
            "ppid": int(fields[1]), "session": os.getsid(pid)}


def save(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value))
    temporary.replace(path)


def await_file(path: Path, timeout: float = 4.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError(f"fixture did not create {path.name}")
        time.sleep(0.01)


def still_same(record: dict) -> bool:
    current = identity(record["pid"])
    return current is not None and current["started"] == record["started"]


def worker(root: Path, name: str, ignore_term: bool) -> int:
    if ignore_term:
        def ignored(_signum, _frame):
            (root / f"{name}.term-received").touch()
        signal.signal(signal.SIGTERM, ignored)
    save(root / f"{name}.pid.json", identity(os.getpid()))
    time.sleep(20)
    return 0


def launch_worker(root: Path, name: str, ignore_term: bool = False) -> subprocess.Popen:
    child = subprocess.Popen([sys.executable, __file__, "worker", str(root), name,
                              "ignore" if ignore_term else "normal"],
                             start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await_file(root / f"{name}.pid.json")
    return child


def fake_agent(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--reasoning-effort")
    parser.add_argument("--master")
    parser.add_argument("--recovery", action="store_true")
    args = parser.parse_args(argv)
    root = Path(os.environ["FREEHAND_SUPERVISOR_TEST_ROOT"])
    if args.recovery:
        old = [json.loads((root / f"{name}.pid.json").read_text())
               for name in ("master", "normal-job", "stubborn-job")]
        remaining = [record["pid"] for record in old if still_same(record)]
        save(root / "recovery.json", {"remaining_previous_processes": remaining})
        save(root / "client-state.json", {"terminal": True, "step_index": 2})
        return 31 if remaining else 0

    # Make the supervisor's agent grace deadline real, in addition to its
    # detached-job escalation. Both ignored TERM deliveries are recorded.
    signal.signal(signal.SIGTERM, lambda *_: (root / "master.term-received").touch())
    save(root / "master.pid.json", identity(os.getpid()))
    launch_worker(root, "normal-job")
    launch_worker(root, "stubborn-job", ignore_term=True)
    save(root / "client-state.json", {"terminal": args.master == "terminal-stale", "step_index": 1})
    (root / "master.ready").touch()
    if args.master == "abrupt":
        os._exit(17)
    time.sleep(20)
    return 0


def supervise(repository: Path, root: Path, scenario: str) -> int:
    agent_dir = repository / "src/agents/freehand_agent_v1_08_wstop3/agent"
    sys.path.insert(0, str(agent_dir))
    # agent_runner imports only this constant from agent.py. Avoid loading the
    # actual game agent when substituting its executable with this fixture.
    stub = types.ModuleType("agent")
    stub.LOG_FILE = root / "agent.log"
    sys.modules["agent"] = stub
    import session_inspector
    session_inspector.CLIENT_STATE_PATH = root / "client-state.json"
    spec = importlib.util.spec_from_file_location("real_freehand_supervisor", agent_dir / "agent_runner.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = root
    module.AGENT_PATH = Path(__file__).resolve()
    module.RUNNER_LOG_FILE = root / "agent_runner.log"
    module.POLL_SECONDS = 0.025
    module.TERMINATE_GRACE_SECONDS = 0.15

    # This child predates the supervisor's ProcessScope and must be excluded
    # from its cleanup even though it is also our descendant.
    unrelated = launch_worker(root, "unrelated")
    try:
        timeout = "0.4" if scenario in {"stale", "terminal-stale"} else "10"
        result = module.main([scenario, "--model", "offline-model", "--reasoning-effort", "high",
                              "--supervisor-inactivity-timeout-seconds", timeout,
                              "--max-recovery-attempts", "1"])
        save(root / "supervisor-result.json", {
            "returncode": result, "unrelated_alive_after_supervision": unrelated.poll() is None,
        })
        return result
    finally:
        unrelated.terminate()
        try:
            unrelated.wait(timeout=2)
        except subprocess.TimeoutExpired:
            unrelated.kill()
            unrelated.wait(timeout=2)


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        raise SystemExit(worker(Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "ignore"))
    if sys.argv[1] == "supervise":
        raise SystemExit(supervise(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
    raise SystemExit(fake_agent(sys.argv[1:]))
