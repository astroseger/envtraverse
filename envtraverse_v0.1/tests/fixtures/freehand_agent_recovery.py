"""Offline CLI/environment stand-ins around the real FreeHand agent and supervisor.

The production agent, runner, session validation, process scopes, and supervisor
all execute unchanged. Only their filesystem roots and polling interval change.
No FreeHand installation, credentials, network, or model service is involved.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def save(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value))
    temporary.replace(path)


def append(path: Path, value: dict) -> None:
    with path.open("a") as stream:
        stream.write(json.dumps(value) + "\n")


def root() -> Path:
    return Path(os.environ["FREEHAND_RECOVERY_TEST_ROOT"])


def client(argv: list[str]) -> int:
    directory = root()
    if argv[0] == "start":
        save(directory / "client/.client_session.json", {"step_index": 0, "terminal": False})
        (directory / "observations/environment_description.md").write_text("Offline test environment.")
    elif argv != ["status"]:
        raise ValueError(f"unexpected client command: {argv}")
    print("current observation")
    return 0


def native(argv: list[str]) -> int:
    directory = root()
    prompt = sys.stdin.read()
    calls_path = directory / "native-invocations.jsonl"
    turn = len(calls_path.read_text().splitlines()) + 1 if calls_path.exists() else 1
    resumed = "--resume" in argv
    session_id = argv[argv.index("--resume") + 1] if resumed else "offline-session"
    session = Path(os.environ["FREEHAND_HOME"]) / "sessions" / session_id
    session.mkdir(parents=True, exist_ok=True)
    (session / ".state").mkdir(exist_ok=True)
    save(session / "session.json", {"id": session_id, "cwd": os.getcwd()})
    save(session / "config.json", {
        "provider": "openai-responses", "auth": "chatgpt", "workdir": os.getcwd(),
    })
    (session / "prompt.md").write_text("Offline native prompt.")
    save(session / ".state/meta.json", {"status": "running"})
    save(session / "transcript.json", {"items": [{"role": "user", "content": prompt}]})
    append(calls_path, {
        "turn": turn, "argv": argv, "agent_pid": os.getppid(), "prompt": prompt,
        "persisted_id_before_turn": (directory / ".freehand_session_id").read_text().strip()
        if (directory / ".freehand_session_id").exists() else None,
    })
    print(json.dumps({"type": "session", "schema": 1, "id": session_id,
                      "path": str(session), "resumed": resumed}), flush=True)

    scenario = os.environ["FREEHAND_RECOVERY_TEST_SCENARIO"]
    failed_turn = 2 if scenario == "continuation-failure" else 1
    failed = scenario != "zero-error-status" and turn == failed_turn
    terminal = scenario == "terminal-failure" or turn > failed_turn
    if scenario == "zero-error-status":
        terminal = turn == 2
    save(directory / "client/.client_session.json", {"step_index": turn, "terminal": terminal})
    status = "error" if failed or (scenario == "zero-error-status" and turn == 1) else "done"
    save(session / ".state/meta.json", {"status": status})
    print(json.dumps({"type": "result", "status": status, "session": str(session)}), flush=True)
    return 1 if failed else 0


def configure_agent():
    directory = root()
    repository = Path(os.environ["FREEHAND_RECOVERY_TEST_REPOSITORY"])
    sys.path.insert(0, str(repository / "src/agents/freehand_agent_v1_08_wstop3/agent"))
    import session_inspector
    session_inspector.CLIENT_DIR = directory / "client"
    session_inspector.CLIENT_SCRIPT_PATH = directory / "client/client.py"
    session_inspector.CLIENT_STATE_PATH = directory / "client/.client_session.json"
    session_inspector.OBSERVATIONS_DIR = directory / "observations"
    session_inspector.ENVIRONMENT_DESCRIPTION_PATH = directory / "observations/environment_description.md"
    import agent
    agent.DEFAULT_AGENT_RUN_DIR = directory / "workspace"
    agent.WORKSPACE_INIT_DIR = directory / "absent-workspace-template"
    agent.LOG_FILE = directory / "agent.log"
    agent.SESSION_ID_FILE = directory / ".freehand_session_id"
    agent.SESSION_ID_TEMP_FILE = directory / ".freehand_session_id.tmp"
    return agent


def run_agent(argv: list[str]) -> int:
    agent = configure_agent()
    result = agent.main(argv)
    append(root() / "agent-results.jsonl", {
        "pid": os.getpid(), "recovery": "--recovery" in argv, "returncode": result,
    })
    return result


def entrypoint(path: Path, role: str) -> None:
    path.write_text(
        f"#!{sys.executable}\nimport runpy, sys\nsys.argv[1:1] = [{role!r}]\n"
        f"runpy.run_path({str(Path(__file__).resolve())!r}, run_name='__main__')\n"
    )
    path.chmod(0o700)


def supervise(repository: Path, directory: Path, scenario: str) -> int:
    os.environ.update(FREEHAND_RECOVERY_TEST_ROOT=str(directory),
                      FREEHAND_RECOVERY_TEST_REPOSITORY=str(repository),
                      FREEHAND_RECOVERY_TEST_SCENARIO=scenario,
                      FREEHAND_HOME=str(directory / "native-home"))
    for name in ("bin", "client", "observations", "native-home"):
        (directory / name).mkdir()
    entrypoint(directory / "bin/freehand", "native")
    entrypoint(directory / "client/client.py", "client")
    os.environ["PATH"] = str(directory / "bin") + os.pathsep + os.environ["PATH"]
    configure_agent()
    import agent_runner
    agent_runner.ROOT = directory
    agent_runner.AGENT_PATH = Path(__file__).resolve()
    agent_runner.RUNNER_LOG_FILE = directory / "agent_runner.log"
    agent_runner.POLL_SECONDS = 0.025
    agent_runner.TERMINATE_GRACE_SECONDS = 0.15
    return agent_runner.main([
        scenario, "--model", "offline-model", "--reasoning-effort", "high",
        "--supervisor-inactivity-timeout-seconds", "5", "--max-recovery-attempts", "1",
    ])


if __name__ == "__main__":
    if sys.argv[1] == "supervise":
        raise SystemExit(supervise(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
    if sys.argv[1] == "native":
        raise SystemExit(native(sys.argv[2:]))
    if sys.argv[1] == "client":
        raise SystemExit(client(sys.argv[2:]))
    raise SystemExit(run_agent(sys.argv[1:]))
