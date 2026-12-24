"""Run the prepared realtime agent against a loopback game and a fake Codex."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import pytest

from src.agent_api import AgentMount
from src.agents.realtime_agent_v1_08_wstop3.agent import session_inspector
from src.agents.realtime_agent_v1_08_wstop3.agent.account_rotation import active_account, prepare_home
from src.agents.realtime_agent_v1_08_wstop3.prepare_run import prepare_run
from src.controller.run_funs import prepare_agent_run


TOKEN = "local-test-only-secret"
DESCRIPTION = "Read the live frame and move."
EXTRA = "Use short actions."


def test_controller_prepares_per_run_url_timeouts_and_prompts(tmp_path):
    prep = prepare_agent_run("realtime_agent_v1_08_wstop3", tmp_path, "http://env-7:8879/", "alias", {
        "model": "test", "reasoning_effort": "medium", "http_read_timeout_seconds": 123,
        "supervisor_inactivity_timeout_seconds": 456, "recovery_delay_seconds": 3,
        "max_recovery_attempts": 0,
    })
    assert json.loads((tmp_path / "run/server.json").read_text()) == {
        "server_url": "http://env-7:8879", "http_read_timeout_seconds": 123,
    }
    assert prep.command[prep.command.index("--max-recovery-attempts") + 1] == "0"
    assert prep.command[prep.command.index("--recovery-delay-seconds") + 1] == "3.0"
    assert prep.command[prep.command.index("--supervisor-inactivity-timeout-seconds") + 1] == "456.0"
    prompt = (tmp_path / "run/prompts/main_prompt.md").read_text()
    assert "{{SERVER_URL}}" not in prompt and "http://env-7:8879/game/action" in prompt
    assert "requests.Session()" in prompt and "curl " in prompt
    assert "--max-time" not in prompt
    assert not (tmp_path / "run/session_header").exists()


@pytest.mark.parametrize("configured, expected", [(3900, 900), (123, 123)])
def test_recovery_reads_allow_time_for_pending_actions(tmp_path, monkeypatch, configured, expected):
    config = tmp_path / "server.json"
    config.write_text(json.dumps({"server_url": "http://game", "http_read_timeout_seconds": configured}))
    monkeypatch.setattr(session_inspector, "ROOT", tmp_path)
    monkeypatch.setattr(session_inspector, "SERVER_CONFIG_PATH", config)
    monkeypatch.setattr(session_inspector, "SESSION_HEADER_PATH", tmp_path / "session_header")
    with patch.object(session_inspector.requests.Session, "request") as request:
        request.return_value.status_code = 200
        request.return_value.json.return_value = {
            "session": {"terminal": False, "token": TOKEN},
            "step": {"step_index": 0}, "environment_description": DESCRIPTION,
        }
        session_inspector.start_session("alias")
        session_inspector.inspect_sessions()
        session_inspector.environment_description()
    assert [call.kwargs["timeout"] for call in request.call_args_list] == [
        (10, configured), (10, expected), (10, expected),
    ]


@pytest.mark.parametrize("url", ["", "file:///tmp/test", "http://user:password@game", "http://game/'", "http://game\n"])
def test_reject_unsafe_prompt_urls_before_preparation(tmp_path, url):
    with pytest.raises(ValueError):
        prepare_run(tmp_path, url, "alias", {"model": "test", "reasoning_effort": "medium"})
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("timeout", [0, True, float("nan"), float("inf")])
def test_reject_invalid_timeout(tmp_path, timeout):
    with pytest.raises(RuntimeError, match="http_read_timeout_seconds"):
        prepare_run(tmp_path, "http://game", "alias", {
            "model": "test", "reasoning_effort": "medium", "http_read_timeout_seconds": timeout,
        })


def test_invalid_start_does_not_publish_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(session_inspector, "ROOT", tmp_path)
    monkeypatch.setattr(session_inspector, "SESSION_HEADER_PATH", tmp_path / "session_header")
    payload = {"session": {"terminal": False, "token": "bad\nX-Header: value"},
               "step": {"step_index": 0}, "environment_description": DESCRIPTION}
    monkeypatch.setattr(session_inspector, "_request", lambda *args, **kwargs: payload)
    with pytest.raises(ValueError, match="Invalid session token"):
        session_inspector.start_session("alias")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("terminal, index", [("false", 1), (False, True), (False, -1)])
def test_invalid_progress_does_not_trigger_stop_or_resumption(terminal, index):
    with pytest.raises(ValueError):
        session_inspector.SessionInspection.from_response({
            "session": {"terminal": terminal}, "step": {"step_index": index},
        })

# A single Codex turn may make several HTTP calls before exiting, even on failure.
CODEX = r"""
import json, os, sys
from pathlib import Path
from urllib.request import Request, urlopen

workspace = Path(sys.argv[sys.argv.index("--cd") + 1])
description = workspace / "environment_description.md"
assert description.is_file()
turns = Path("turns.jsonl")
index = len(turns.read_text().splitlines()) if turns.exists() else 0
resume = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else None
if "CODEX_HOME" in os.environ:
    home = Path(os.environ["CODEX_HOME"])
    name = (home.parent / "active_account").read_text().strip()
    assert not (home.parent / name / "auth.json").exists()
    assert (home / "config.toml").read_text() == ("second" if not index else "session config")
    (home / "config.toml").write_text("session config")
    history = home / "history"
    assert not (home / "old-session").exists()
    assert not index or history.read_text() == str(index - 1)
    history.write_text(str(index))
    auth = home / "auth.json"
    # A token refresh can replace the file instead of editing it in place.
    refreshed = home / "refresh.tmp"
    refreshed.write_text(auth.read_text() + f"-{index}")
    refreshed.replace(auth)
with turns.open("a") as log:
    print(json.dumps({"resume": resume, "prompt": sys.stdin.read(), "cwd": str(workspace)}), file=log)
print(json.dumps({"type": "thread.started", "thread_id": resume or f"thread-{index}"}), flush=True)
count, exit_code = json.loads(os.environ["TEST_TURNS"])[index]
key, value = (workspace.parent / "session_header").read_text().strip().split(": ", 1)
for _ in range(count):
    request = Request(os.environ["TEST_URL"] + "/game/action",
                      data=b'{"action":{"id":"release_all"}}',
                      headers={key: value, "Content-Type": "application/json"})
    with urlopen(request, timeout=2) as response:
        json.load(response)
if exit_code and count == 0:
    # Exercise recovery with a session header but no workspace description.
    description.unlink()
sys.exit(exit_code)
"""


def run_agent(tmp_path, turns, *, accounts=None):
    """Each (action count, Codex exit code) pair describes one turn."""
    run = tmp_path / "run"
    workspace = run / "agent_run"
    template = tmp_path / "template"
    template.mkdir()
    (template / "helper.txt").write_text("prepared")
    codex = tmp_path / "codex"
    codex.write_text(f"#!{sys.executable}\n" + CODEX)
    codex.chmod(0o700)
    starts, inspections = [], []
    terminal_step = sum(count for count, _ in turns)
    step = 0

    class Game(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, **fields):
            artifact = {"name": "action.json" if step else "ready.json", "content_base64": "e30="}
            data = json.dumps({
                "session": {"token": TOKEN, "terminal": step == terminal_step},
                "step": {"step_index": step, "artifacts": [artifact]},
                **fields,
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            nonlocal step
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/game/start":
                starts.append((body, workspace.is_dir()))
                self.reply(environment_description=DESCRIPTION)
            elif self.path == "/game/action" and self.headers.get("X-Session-Token") == TOKEN:
                step += 1
                self.reply(action=body["action"])
            else:
                self.send_error(403)

        def do_GET(self):
            if self.headers.get("X-Session-Token") != TOKEN:
                self.send_error(403)
                return
            if self.path == "/game/environment-description":
                self.reply(environment_description=DESCRIPTION)
                return
            if self.path != "/game/last-step":
                self.send_error(404)
                return
            inspections.append(step)
            self.reply()

    with HTTPServer(("127.0.0.1", 0), Game) as game:
        url = f"http://127.0.0.1:{game.server_port}"
        rotation = {"rotate_codex_accounts_on_recovery": True, "accounts": accounts} if accounts else {}
        prep = prepare_run(tmp_path, url, "public-alias", {
            "model": "test", "reasoning_effort": "medium", "max_recovery_attempts": 2 if accounts else 1,
            "additional_prompt_text": EXTRA,
            **rotation,
        }, initial_files_dir=template)
        assert prep.mounts == [AgentMount(run, "/home/user/run")]
        assert prep.command[:2] == ["python3", "agent_runner.py"]
        prompt = (run / "prompts/main_prompt.md").read_text()
        assert url in prompt and "/game/action" in prompt and "session_header" in prompt
        assert "/client/" not in prompt and "/observations" not in prompt
        server_thread = threading.Thread(target=game.serve_forever, args=(0.01,))
        server_thread.start()
        try:
            # Shorten only the supervisor's process polling interval.
            launch = "import agent_runner as r; r.POLL_SECONDS = 0.02; raise SystemExit(r.main())"
            result = subprocess.run(
                [sys.executable, "-c", launch, *prep.command[2:]], cwd=run, timeout=15,
                capture_output=True, text=True,
                env={**prep.environment, "PATH": str(tmp_path), "HOME": str(tmp_path),
                     **({"CODEX_HOME": str(tmp_path / "pool/.active")} if accounts else {}),
                     "TEST_URL": url, "TEST_TURNS": json.dumps(turns)},
            )
        finally:
            game.shutdown()
            server_thread.join()

    assert result.returncode == 0, result.stdout + result.stderr
    assert starts == [({"game_id": "public-alias"}, True)]
    assert step == terminal_step
    assert (workspace / "helper.txt").read_text() == "prepared"
    assert (workspace / "environment_description.md").read_text().strip() == DESCRIPTION
    header = run / "session_header"
    assert header.read_text() == f"X-Session-Token: {TOKEN}\n"
    assert stat.S_IMODE(header.stat().st_mode) == 0o600
    assert TOKEN not in result.stdout + result.stderr
    assert all(TOKEN not in path.read_text() for path in run.glob("*.log"))
    assert not (tmp_path / "client").exists() and not (tmp_path / "observations").exists()
    for name in ("client.py", ".client_session.json", "ready.json", "action.json"):
        assert not list(run.rglob(name))
    assert not list(run.rglob("step_*")) and not list(run.rglob("action_*.txt"))
    calls = run / "turns.jsonl"
    records = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    assert len(records) == len(turns)
    assert all(Path(turn["cwd"]) == workspace and TOKEN not in turn["prompt"] for turn in records)
    if records:
        assert prompt.strip() in records[0]["prompt"] and EXTRA in records[0]["prompt"]
    return records, inspections


def test_direct_moves_and_progress_between_turns(tmp_path):
    records, inspections = run_agent(tmp_path, [(3, 0), (3, 0), (0, 0), (2, 0)])
    assert [turn["resume"] for turn in records] == [None, "thread-0", "thread-0", "thread-0"]
    assert 3 in inspections and inspections.count(6) >= 2 and inspections[-1] == 8
    assert EXTRA in records[1]["prompt"] and EXTRA in records[2]["prompt"]
    stuck = tmp_path / "run/prompts/stuck_reminder_prompt.txt"
    assert records[3]["prompt"] == stuck.read_text().strip()


@pytest.mark.parametrize("steps, resume", [(0, None), (4, "thread-0")])
def test_recovery_uses_server_progress_without_restarting_game(tmp_path, steps, resume):
    records, inspections = run_agent(tmp_path, [(steps, 17), (2, 0)])
    assert steps in inspections and inspections[-1] == steps + 2
    assert records[1]["resume"] == resume
    if not steps:
        assert records[1]["prompt"] == records[0]["prompt"]


def test_terminal_start_never_invokes_codex(tmp_path):
    run_agent(tmp_path, [])


def test_terminal_action_prevents_recovery_after_codex_failure(tmp_path):
    _, inspections = run_agent(tmp_path, [(2, 17)])
    assert inspections[-1] == 2


@pytest.fixture
def pool(tmp_path):
    root = tmp_path / "pool"
    for name in ("first", "second"):
        (root / name).mkdir(parents=True)
        (root / name / "auth.json").write_text(name)
        (root / name / "config.toml").write_text(name)
    (root / ".active").mkdir()
    (root / ".active/old-session").touch()
    return root


def test_rotation_preserves_thread_and_home_between_recoveries(tmp_path, pool):
    records, _ = run_agent(tmp_path, [(1, 0), (1, 17), (1, 17), (1, 0)], accounts=["second", "first"])
    assert [turn["resume"] for turn in records] == [None, "thread-0", "thread-0", "thread-0"]
    assert (pool / "second/auth.json").read_text() == "second-0-1-3"
    assert (pool / "first/auth.json").read_text() == "first-2"
    assert (pool / "second/config.toml").read_text() == "second"
    assert not (pool / "active_account").exists()
    assert not (pool / ".active/auth.json").exists()


@pytest.mark.parametrize("leftover", ["active_account", ".active/auth.json"])
def test_rotation_keeps_unfinished_home_intact(pool, monkeypatch, leftover):
    monkeypatch.setenv("CODEX_HOME", str(pool / ".active"))
    (pool / leftover).write_text("unfinished")
    with pytest.raises(RuntimeError, match="Previous rotation"):
        prepare_home(["first"])
    assert (pool / leftover).read_text() == "unfinished"
    assert (pool / ".active/old-session").exists()


def test_return_never_overwrites_another_credential(pool):
    with pytest.raises(FileExistsError):
        with active_account(pool / ".active", "first"):
            (pool / "first/auth.json").write_text("unexpected")
    assert (pool / "first/auth.json").read_text() == "unexpected"
    assert (pool / ".active/auth.json").read_text() == "first"
    assert (pool / "active_account").read_text().strip() == "first"


def test_shutdown_waits_for_last_credential_write(tmp_path, pool):
    prep = prepare_run(tmp_path, "http://unused", "alias", {
        "model": "test", "reasoning_effort": "medium",
        "rotate_codex_accounts_on_recovery": True, "accounts": ["second", "first"],
    })
    run = tmp_path / "run"
    (run / "worker.py").write_text("""
import os, signal, time
from pathlib import Path
def finish(*args):
    time.sleep(0.05)
    (Path(os.environ['CODEX_HOME']) / 'auth.json').write_text('last refresh')
    raise SystemExit
signal.signal(signal.SIGTERM, finish)
Path('ready').touch()
signal.pause()
""")
    launch = "import agent_runner as r; r.AGENT_PATH = r.ROOT / 'worker.py'; raise SystemExit(r.main())"
    with subprocess.Popen(
        [sys.executable, "-c", launch, *prep.command[2:]], cwd=run,
        env={**os.environ, "CODEX_HOME": str(pool / ".active")},
    ) as runner:
        try:
            deadline = time.monotonic() + 5
            while not (run / "ready").exists() and runner.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert (run / "ready").exists()
            assert (pool / "active_account").read_text().strip() == "second"
            runner.send_signal(signal.SIGTERM)
            assert runner.wait(timeout=10) == 130
        finally:
            if runner.poll() is None:
                runner.kill()
    assert (pool / "second/auth.json").read_text() == "last refresh"
    assert (pool / "first/auth.json").read_text() == "first"
    assert not (pool / "active_account").exists()
    assert not (pool / ".active/auth.json").exists()
