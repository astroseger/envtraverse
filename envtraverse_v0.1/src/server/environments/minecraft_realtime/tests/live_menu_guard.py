"""Exercise menu exits on a fresh session of an already-running host runtime.

Run python -m <environment>.tests.live_menu_guard --run-root /absolute/experiment
with Docker access. Only fixture setup, deaths and the final kick use the private
server console. The test saves screenshots and a report under run_mc/sessions.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from ..protocol import RuntimeClient, decode_observation
from ..settings import Settings


def run(run_root: Path) -> Path:
    root = run_root.resolve()
    alias = uuid4().hex
    identity = {"session_id": alias, "owner_token": uuid4().hex}
    workspace = root / "run" / alias / "run/agent_run"
    workspace.mkdir(parents=True)
    directory = root / "run_mc/sessions" / alias
    output = directory / "menu-validation"
    result = directory / "result.json"
    client = RuntimeClient(root / "run_mc/socket/runtime.sock", timeout=620)

    def console(command):
        subprocess.run(["docker", "exec", server, "python3", "-c",
                        "import sys; open('/proc/1/fd/0','w').write(sys.argv[1]+'\\n')", command],
                       check=True, timeout=10)

    def act(kind, **fields):
        reply = client.call("action", **identity, action={"id": kind, **fields})
        files, terminal = decode_observation(reply["observation"])
        assert not terminal and json.loads(files["action.json"])["accepted"], files
        time.sleep(.16)

    def key(name):
        act("key_press", key=name, duration_ms=65)

    def click(x, y):
        act("mouse_click", button="left", x=x, y=y)

    def snapshot(name):
        (output / f"{name}.jpg").write_bytes((workspace / "latest_frame.jpg").read_bytes())

    def wait_state(description, predicate):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert not result.exists(), result.read_text()
            state = json.loads((directory / "telemetry/state.json").read_text())
            assert state["connected"] and state["counters"]["disconnects"] == 0, state
            if predicate(state):
                return state
            time.sleep(.05)
        raise AssertionError(f"Timed out waiting for {description}: {state}")

    def fresh_state():
        # Wait for server ticks after a click so a stale snapshot cannot hide an exit.
        now = time.time()
        return wait_state("fresh telemetry", lambda s: s["time_ms"] / 1000 >= now + .5)

    def die(n, *, check_delay=False):
        console("kill AgentPlayer")
        if check_delay:
            # Respawn must still ignore clicks during its first 20 client ticks.
            time.sleep(.4)
            click(480, 298)
            snapshot("respawn-disabled")
        wait_state(f"death {n}", lambda s: s["counters"]["deaths"] == n)
        time.sleep(1.3)
        assert fresh_state()["counters"]["respawns"] == n - 1

    def respawned(n):
        wait_state(f"respawn {n}", lambda s: s["counters"]["respawns"] == n and s["player"]["alive"])
        time.sleep(1)

    try:
        settings = Settings(minecraft_task_timeout_seconds=600, difficulty="peaceful", render_fps=20)
        client.call("start", **identity, game_id="craft_wooden_pickaxe", settings=settings.to_dict())
        output.mkdir()
        backend = json.loads((directory / "backend.json").read_text())
        server = next(c["container_id"] for c in backend["containers"] if c["service"] == "server")
        console("item replace entity AgentPlayer inventory.22 with minecraft:stone")

        # Server join precedes the client finishing terrain loading. Check actual controls.
        deadline = time.monotonic() + 30
        while True:
            key("2")
            if fresh_state()["player"]["selected_slot"] == 1:
                break
            assert time.monotonic() < deadline, "Client never accepted hotbar input"

        # Default 960x540, GUI scale 2. Exercise the old Disconnect hitbox twice,
        # including after returning from Options (which rebuilds the pause menu).
        key("escape")
        time.sleep(.6)  # Allow the first blurred menu to render on software GL.
        click(480, 364)
        snapshot("pause")
        click(380, 316)
        time.sleep(.5)
        snapshot("options")
        key("escape")
        time.sleep(.3)
        click(480, 364)
        key("3")
        assert fresh_state()["player"]["selected_slot"] == 1, "Pause menu did not stay open"
        key("escape")
        key("3")
        wait_state("resumed hotbar input", lambda s: s["player"]["selected_slot"] == 2)

        # Same coordinate as Run04's Title Screen click must still work in inventory.
        key("e")
        click(480, 360)
        wait_state("inventory pickup", lambda s: s["player"]["cursor_stack"]["item"] == "minecraft:stone")
        snapshot("inventory")
        click(480, 360)
        key("escape")
        key("4")
        wait_state("closed inventory", lambda s: s["player"]["selected_slot"] == 3)

        # Run04. Deliberately allow both vanilla delays to expire. The final
        # relative click would confirm quitting, just below ordinary Respawn.
        die(1)
        click(480, 360)
        key("e")
        act("mouse_move", dx=1, dy=0)
        key("9")
        act("mouse_down", button="right")
        time.sleep(1.6)
        act("mouse_up", button="right")
        key("2")
        act("mouse_move", dx=-37, dy=-41)
        act("mouse_click", button="left")
        assert fresh_state()["counters"]["respawns"] == 0
        snapshot("run04")
        click(480, 298)  # Between the two confirmation buttons, inside normal Respawn.
        respawned(1)

        # Run05. Repeated shift-clicks across the old Title Screen row.
        die(2)
        act("key_down", key="shift")
        for x in (372, 444, 480, 516, 552, 588, 624):
            click(x, 341)
        act("key_up", key="shift")
        snapshot("run05")
        click(640, 302)
        respawned(2)

        # Reverse tab order used to select Title Screen. Only Respawn remains.
        die(3, check_delay=True)
        act("key_down", key="shift")
        key("tab")
        act("key_up", key="shift")
        snapshot("keyboard")
        key("space")
        respawned(3)
        counters = fresh_state()["counters"]

        console("kick AgentPlayer menu guard test")
        deadline = time.monotonic() + 20
        while not result.exists():
            assert time.monotonic() < deadline, "Server kick failed to invalidate the session"
            time.sleep(.1)
        verdict = json.loads(result.read_text())
        assert verdict["status"] == "invalid" and verdict["reason"] == "player_disconnected", verdict
        report = output / "report.json"
        report.write_text(json.dumps({"before_kick": counters, "after_kick": verdict}, indent=2) + "\n")
        return report
    finally:
        RuntimeClient(client.socket_path, timeout=10).call("close", **identity)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True, type=Path)
    print(run(parser.parse_args().run_root))
