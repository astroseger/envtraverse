"""Exercise a death and a fresh world on an already-running host runtime.

Creates and closes its own disposable session. Only the fixture uses Docker
to mark both data volumes and issue private server commands.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from ...minecraft_realtime_v2.protocol import RuntimeClient, RuntimeFault, decode_observation
from ..settings import Settings


def wait_for(description, predicate):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.1)
    raise AssertionError(f"Timed out waiting for {description}")


def containers(attempt):
    backend = json.loads((attempt / "backend.json").read_text())
    return {c["service"]: c["container_id"] for c in backend["containers"]}


def docker(container, *args):
    return subprocess.check_output(["docker", "exec", container, *args], timeout=10, text=True)


def console(server, command):
    docker(server, "python3", "-c", "import sys; open('/proc/1/fd/0','w').write(sys.argv[1]+'\\n')", command)


def run(run_root: Path, seed_mode: str) -> Path:
    root = run_root.resolve()
    alias = uuid4().hex
    identity = {"session_id": alias, "owner_token": uuid4().hex}
    workspace = root / "run" / alias / "run/agent_run"
    workspace.mkdir(parents=True)
    notes = workspace / "notes.txt"
    directory = root / "run_mc/sessions" / alias
    first, second = (directory / "attempts" / name for name in ("000001", "000002"))
    final = directory / "result.json"
    settings = Settings(minecraft_task_timeout_seconds=900, difficulty="normal", render_fps=20,
                        seed_mode=seed_mode)
    client = RuntimeClient(root / "run_mc/socket/runtime.sock", timeout=800)

    def action(kind, **fields):
        reply = client.call("action", **identity, action={"id": kind, **fields})
        return decode_observation(reply["observation"])

    def rejected(kind, **fields):
        try:
            action(kind, **fields)
        except RuntimeFault as error:
            assert error.code == "invalid_action", error
        else:
            raise AssertionError(f"Unexpectedly accepted {kind}")

    def state(attempt):
        return json.loads((attempt / "telemetry/state.json").read_text())

    def seed(server):
        properties = docker(server, "cat", "/data/server.properties")
        return int(next(line.split("=", 1)[1] for line in properties.splitlines() if line.startswith("level-seed=")))

    try:
        client.call("start", **identity, game_id="collect_iron_ingots", settings=settings.to_dict())
        started = time.monotonic()
        rejected("retry")
        old = containers(first)
        first_state = state(first)
        assert first_state["difficulty"] == "normal" and not first_state["hardcore"]
        assert seed(old["server"]) == settings.seed
        markers = {"server": "/data/world/.retry-test", "client": "/data/client/.retry-test"}
        for service, marker in markers.items():
            docker(old[service], "touch", marker)
        # Ordinary respawn would preserve the seven ingots in this world.
        console(old["server"], "gamerule keepInventory true")
        console(old["server"], "give AgentPlayer minecraft:iron_ingot 7")
        wait_for("seven ingots", lambda: any(
            item["item"] == "minecraft:iron_ingot" and item["count"] == 7
            for item in state(first)["player"]["inventory"]))
        console(old["server"], "kill AgentPlayer")
        wait_for("failed first attempt", (first / "result.json").exists)
        assert not final.exists()
        rejected("key_press", key="w")
        rejected("mouse_click", button="left", x=480, y=298)
        rejected("release_all")
        notes.write_text(alias)
        frame = workspace / "latest_frame.jpg"
        old_frame_time = frame.stat().st_mtime_ns

        files, terminal = action("retry")
        assert not terminal, files
        assert notes.read_text() == alias and not final.exists()
        assert frame.stat().st_mtime_ns > old_frame_time and frame.read_bytes().startswith(b"\xff\xd8")
        new = containers(second)
        for service, marker in markers.items():
            assert new[service] != old[service]
            docker(new[service], "test", "!", "-e", marker)
        second_state = state(second)
        assert second_state["session_id"] != first_state["session_id"]
        assert second_state["counters"]["deaths"] == 0 and second_state["player"]["alive"]
        assert not second_state["player"]["inventory"]
        expected_seed = settings.seed if seed_mode == "fixed" else settings.seed + 1
        assert seed(new["server"]) == expected_seed
        rejected("retry")
        files, terminal = action("key_press", key="2")
        assert not terminal and json.loads(files["action.json"])["accepted"], files
        elapsed = time.monotonic() - started
        console(new["server"], "give AgentPlayer minecraft:iron_ingot 8")
        wait_for("overall success", final.exists)
        verdict = json.loads(final.read_text())
        assert verdict["success"] and verdict["elapsed_seconds"] >= elapsed, verdict
        return final
    finally:
        client.call("close", **identity)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--seed-mode", choices=("fixed", "sequence"), default="fixed")
    args = parser.parse_args()
    print(run(args.run_root, args.seed_mode))
