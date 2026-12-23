"""Start a single environment session, then replace this process with Iter."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
ITER = Path("/opt/iter")
PYTHON = "/opt/iter-venv/bin/python"
CLIENT = Path("/client")
DESCRIPTION = Path("/observations/environment_description.md")
ITER_STATE_FILES = {
    "experience.json", "experience.tmp", "loop_state.json", "loop_state.tmp",
    "transcript.txt", ".transcript_state",
}


def prepare_workspace() -> Path:
    workspace = ROOT / "agent_run"
    # Iter discovers its writable components and experience relative to cwd.
    shutil.copytree(ITER, workspace, ignore=shutil.ignore_patterns(
        "tests", "__pycache__", ".git", "terminal.py",
    ))
    # Keep task files such as inspect.py off the import path of Iter and its workers.
    core = workspace / "iter"
    core.mkdir()
    for module in sorted(workspace.glob("*.py")):
        module.rename(core / module.name)
    shutil.copy2(ROOT / "channels/user.py", workspace / "channels")
    helpers = ROOT / "workspace_init"
    if helpers.is_dir():
        for path in helpers.iterdir():
            target = workspace / path.name
            if target.exists() or path.name in ITER_STATE_FILES:
                raise FileExistsError(f"Environment helper conflicts with Iter: {path.name}")
            if path.is_dir():
                shutil.copytree(path, target)
            else:
                shutil.copy2(path, target)
    return workspace


def main(alias: str) -> None:
    # Keep the same log for startup failures, terminal starts and native Iter.
    with (ROOT / "agent.log").open("xb") as log:
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
    workspace = prepare_workspace()
    try:
        screen = subprocess.check_output(
            ["python3", str(CLIENT / "client.py"), "start", alias], cwd=workspace, encoding="utf-8",
        )
    except subprocess.CalledProcessError as exc:
        # client.py reports initialization failures on stdout.
        print(exc.output, end="")
        raise SystemExit(exc.returncode) from None
    if not DESCRIPTION.read_text(encoding="utf-8").strip():
        raise RuntimeError("The client did not save an environment description")
    if json.loads((CLIENT / ".client_session.json").read_text(encoding="utf-8"))["terminal"]:
        print("The environment was already terminal at initialization.")
        return

    instructions = (ROOT / "instructions.md").read_bytes()
    (ROOT / "initial_prompt.md").write_bytes(
        instructions + b"\n\nThe initial output of the game client:\n" + screen.encode("utf-8")
    )
    os.chdir(workspace)
    os.execv(PYTHON, [PYTHON, "-u", "iter/iter.py"])


if __name__ == "__main__":
    main(sys.argv[1])
