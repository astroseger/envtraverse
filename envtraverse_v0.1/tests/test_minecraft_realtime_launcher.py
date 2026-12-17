from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.controller import run_funs as rf
import run_controller_mc as mc


def test_session_id_is_assigned_and_cannot_be_overridden(tmp_path):
    paths = rf.RunPaths(tmp_path)
    assert paths.run_mc_dir == tmp_path / "run_mc"
    environment = rf.EnvironmentConfig("minecraft_realtime", {"minecraft_task_timeout_seconds": 10}, [])
    command = rf.docker_server_command("server", "internet", "internal", environment,
                                      "f" * 32, "craft_wooden_pickaxe", image="server:example", paths=paths)
    parameters = json.loads(command[command.index("--parameters") + 1])
    assert parameters == {"minecraft_task_timeout_seconds": 10, "session_id": "f" * 32}
    with pytest.raises(RuntimeError, match="session_id"):
        rf.parse_environment_config({"environment": "minecraft_realtime",
            "environment_parameters": {"session_id": "a" * 32}}, tmp_path / "config.yaml", paths=paths)


def test_wrapper_refuses_existing_run_without_starting_any_process(tmp_path, monkeypatch):
    (tmp_path / "run_mc").mkdir()
    monkeypatch.setattr(mc, "start_process", lambda *a, **k: pytest.fail("unexpected process"))
    with pytest.raises(RuntimeError, match="already exists"):
        mc.run_experiment(ROOT, tmp_path / "config.yaml", paths=rf.RunPaths(tmp_path), accept_eula=True)


def test_wrapper_requires_eula_before_starting_any_process(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("environment: minecraft_realtime\n")
    monkeypatch.delenv("EULA", raising=False)
    monkeypatch.setattr(mc, "start_process", lambda *a, **k: pytest.fail("unexpected process"))
    with pytest.raises(RuntimeError, match="EULA"):
        mc.run_experiment(ROOT, config, paths=rf.RunPaths(tmp_path))


def test_wrapper_reports_invalid_render_fps_before_image_preparation(tmp_path, monkeypatch, capsys):
    config = tmp_path / "run_config.yaml"
    config.write_text("environment: minecraft_realtime\nenvironment_parameters:\n  render_fps: 15\n")
    monkeypatch.setattr(mc, "build_commands", lambda *a, **kw: pytest.fail("unexpected image preparation"))
    assert mc.main(["--run-root", str(tmp_path), "--accept-eula"]) == 1
    assert "render_fps must be an integer multiple of 10" in capsys.readouterr().err


def test_wrapper_builds_before_pinning_and_drains_runtime_after_controller(tmp_path, monkeypatch):
    monkeypatch.delenv("MC_SERVER_IMAGE", raising=False)
    monkeypatch.delenv("MC_CLIENT_IMAGE", raising=False)
    config = tmp_path / "config.yaml"
    config.write_text("environment: minecraft_realtime\n")
    calls = []
    class Process:
        stdout = iter(())
        def __init__(self, label): self.label = label
    class Thread:
        def __init__(self, **kwargs): pass
        def start(self): pass
        def join(self, **kwargs): pass
    def start(root, command, **kwargs):
        calls.append(("start", command))
        return Process("runtime" if command[1].endswith("run.sh") else "setup")
    def pin(environment):
        calls.append(("pin", None))
        return {}
    monkeypatch.setattr(mc, "start_process", start)
    monkeypatch.setattr(mc, "pin_images", pin)
    monkeypatch.setattr(mc.subprocess, "Popen", lambda *a, **kw: Process("controller"))
    monkeypatch.setattr(mc, "wait_process", lambda *a, **kw: 0)
    monkeypatch.setattr(mc, "wait_ready", lambda *a, **kw: {"status": "ready"})
    monkeypatch.setattr(mc.threading, "Thread", Thread)
    monkeypatch.setattr(mc, "stop_process", lambda p, **kw: calls.append(("stop", p.label)) if p else None)
    assert mc.run_experiment(ROOT, config, paths=rf.RunPaths(tmp_path), accept_eula=True) == 0
    builds = [command for kind, command in calls if kind == "start" and command[:2] == ["docker", "build"]]
    assert len(builds) == 2
    assert calls.index(("pin", None)) == len(builds)
    for command in builds:
        assert "--no-cache" not in command
        assert "--pull" not in command
    assert [label for kind, label in calls if kind == "stop"] == ["setup", "controller", "runtime"]
    runtime_command = next(command for kind, command in calls
                           if kind == "start" and command[1].endswith("run.sh"))
    assert "--max-sessions" not in runtime_command


def test_failed_build_aborts_instead_of_pinning_an_old_image(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("environment: minecraft_realtime\n")
    monkeypatch.delenv("MC_SERVER_IMAGE", raising=False)
    monkeypatch.setattr(mc, "start_process", lambda *a, **kw: object())
    monkeypatch.setattr(mc, "wait_process", lambda *a, **kw: 1)
    monkeypatch.setattr(mc, "stop_process", lambda *a, **kw: None)
    monkeypatch.setattr(mc, "pin_images", lambda env: pytest.fail("unexpected image pin"))
    with pytest.raises(RuntimeError, match="image setup failed"):
        mc.run_experiment(ROOT, config, paths=rf.RunPaths(tmp_path), accept_eula=True)
