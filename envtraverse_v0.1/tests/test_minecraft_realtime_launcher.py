from __future__ import annotations

from importlib import import_module
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from src.controller import run_funs as rf
import run_controller as controller
import run_controller_mc as mc

ROOT = Path(__file__).resolve().parents[1]
ENDLESS = "minecraft_realtime_endless_hardcore_v2"
MINECRAFT_ENVIRONMENTS = ("minecraft_realtime", "minecraft_realtime_v2", ENDLESS)


@pytest.mark.parametrize("name", MINECRAFT_ENVIRONMENTS)
def test_example_selects_matching_environment_and_settings(tmp_path, name):
    paths = rf.RunPaths(tmp_path)
    (paths.run_mc_dir / "socket").mkdir(parents=True)
    (paths.accounts_dir / "codex01").mkdir(parents=True)
    example = ROOT / "run_config_examples" / f"run_config_{name}.yaml"
    config = controller.parse_run_config(example, paths=paths)
    assert config.environment.name == name
    settings = import_module(f"src.server.environments.{name}.settings").Settings
    parameters = config.environment.parameters
    assert settings.from_dict(parameters).to_dict() == parameters
    assert ("capture_fps" in parameters) == (name == "minecraft_realtime")
    if name == ENDLESS:
        assert config.agent == "realtime_agent_v1_08_wstop3"
        assert parameters["seed_mode"] == "fixed"
        assert parameters["difficulty"] == "normal" and "hardcore" not in parameters


def test_endless_runtime_help_outside_repo(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    script = ROOT / "src/server/environments" / ENDLESS / "host_runtime/run.sh"
    result = subprocess.run(["bash", str(script), "--help"], cwd=tmp_path, text=True,
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "--run-root" in result.stdout


def test_minecraft_revision_marks_local_changes_and_tolerates_missing_git(monkeypatch):
    log = Mock()
    monkeypatch.setattr(rf.LOGGER, "info", log)
    git = Mock(side_effect=["a" * 40 + "\n", " M settings.py\n", FileNotFoundError()])
    monkeypatch.setattr(controller.subprocess, "check_output", git)
    controller.log_minecraft_revision("minecraft_realtime_v2")
    assert log.call_args.args[1:] == ("minecraft_realtime_v2", "a" * 40, True)
    assert git.call_args.args[0][-1] == "src/server/environments/minecraft_realtime_v2"
    controller.log_minecraft_revision("minecraft_realtime")
    assert "git_head=unavailable" in log.call_args.args[0]


def test_endless_revision_includes_the_shared_v2_game(monkeypatch):
    git = Mock(side_effect=["b" * 40, " M src/server/environments/minecraft_realtime_v2/game/client/runtime.py"])
    monkeypatch.setattr(controller.subprocess, "check_output", git)
    controller.log_minecraft_revision(ENDLESS)
    assert git.call_args.args[0][-2:] == [
        f"src/server/environments/{ENDLESS}", "src/server/environments/minecraft_realtime_v2"]


@pytest.mark.parametrize("name", MINECRAFT_ENVIRONMENTS)
def test_session_id_is_assigned_and_cannot_be_overridden(tmp_path, name):
    paths = rf.RunPaths(tmp_path)
    assert paths.run_mc_dir == tmp_path / "run_mc"
    environment = rf.EnvironmentConfig(name, {"minecraft_task_timeout_seconds": 10}, [])
    command = rf.docker_server_command("server", "internet", "internal", environment,
                                      "f" * 32, "craft_wooden_pickaxe", image="server:example", paths=paths)
    assert command[command.index("--environment") + 1] == name
    parameters = json.loads(command[command.index("--parameters") + 1])
    assert parameters == {"minecraft_task_timeout_seconds": 10, "session_id": "f" * 32}
    with pytest.raises(RuntimeError, match="session_id"):
        rf.parse_environment_config({"environment": name,
            "environment_parameters": {"session_id": "a" * 32}}, tmp_path / "config.yaml", paths=paths)


@pytest.mark.parametrize("name", MINECRAFT_ENVIRONMENTS)
def test_missing_server_mount_points_to_selected_runtime(tmp_path, name):
    config = {"environment": name, "server_mounts": [{"source": "./run_mc/socket", "target": "/run/minecraft-realtime"}]}
    with pytest.raises(RuntimeError, match=f"/{name}/host_runtime/run.sh"):
        rf.parse_environment_config(config, tmp_path / "config.yaml", paths=rf.RunPaths(tmp_path))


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


def test_wrapper_rejects_unknown_minecraft_version(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("environment: minecraft_realtime_v3\n")
    with pytest.raises(RuntimeError, match=" or ".join(MINECRAFT_ENVIRONMENTS)):
        mc.run_experiment(ROOT, config, paths=rf.RunPaths(tmp_path), accept_eula=True)


@pytest.mark.parametrize("name", MINECRAFT_ENVIRONMENTS)
def test_wrapper_reports_invalid_render_fps_before_image_preparation(tmp_path, monkeypatch, capsys, name):
    config = tmp_path / "run_config.yaml"
    config.write_text(f"environment: {name}\nenvironment_parameters:\n  render_fps: 15\n")
    monkeypatch.setattr(mc, "start_process", lambda *a, **kw: pytest.fail("unexpected image preparation"))
    assert mc.main(["--run-root", str(tmp_path), "--accept-eula"]) == 1
    assert "render_fps must be an integer multiple of 10" in capsys.readouterr().err


@pytest.mark.parametrize("name,tag", [
    ("minecraft_realtime", "minecraft-realtime"),
    ("minecraft_realtime_v2", "minecraft-realtime-v2"),
    (ENDLESS, "minecraft-realtime-v2"),
])
def test_wrapper_builds_before_pinning_and_drains_runtime_after_controller(tmp_path, monkeypatch, name, tag):
    monkeypatch.delenv("MC_SERVER_IMAGE", raising=False)
    monkeypatch.delenv("MC_CLIENT_IMAGE", raising=False)
    config = tmp_path / "config.yaml"
    config.write_text(f"environment: {name}\n")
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
    game_package = "minecraft_realtime_v2" if name == ENDLESS else name
    monkeypatch.setattr(f"src.server.environments.{game_package}.images.pin_images", pin)
    monkeypatch.setattr(mc.subprocess, "Popen", lambda *a, **kw: Process("controller"))
    monkeypatch.setattr(mc, "wait_process", lambda *a, **kw: 0)
    monkeypatch.setattr(mc, "wait_ready", lambda *a, **kw: {"status": "ready"})
    monkeypatch.setattr(mc.threading, "Thread", Thread)
    monkeypatch.setattr(mc, "stop_process", lambda p, **kw: calls.append(("stop", p.label)) if p else None)
    assert mc.run_experiment(ROOT, config, paths=rf.RunPaths(tmp_path), accept_eula=True) == 0
    builds = [command for kind, command in calls if kind == "start" and command[:2] == ["docker", "build"]]
    assert len(builds) == 2
    assert calls.index(("pin", None)) == len(builds)
    packages = ROOT / "src/server/environments"
    for service, command in zip(("server", "client"), builds):
        assert command[command.index("-t") + 1] == f"{tag}-{service}"
        assert Path(command[command.index("-f") + 1]) == packages / game_package / "game" / service / "Dockerfile"
        assert "--no-cache" not in command
        assert "--pull" not in command
    assert [label for kind, label in calls if kind == "stop"] == ["setup", "controller", "runtime"]
    runtime_command = next(command for kind, command in calls
                           if kind == "start" and command[1].endswith("run.sh"))
    assert Path(runtime_command[1]) == packages / name / "host_runtime/run.sh"
    assert "--max-sessions" not in runtime_command


def test_failed_build_aborts_instead_of_pinning_an_old_image(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("environment: minecraft_realtime\n")
    monkeypatch.delenv("MC_SERVER_IMAGE", raising=False)
    monkeypatch.setattr(mc, "start_process", lambda *a, **kw: object())
    monkeypatch.setattr(mc, "wait_process", lambda *a, **kw: 1)
    monkeypatch.setattr(mc, "stop_process", lambda *a, **kw: None)
    monkeypatch.setattr("src.server.environments.minecraft_realtime.images.pin_images",
                        lambda env: pytest.fail("unexpected image pin"))
    with pytest.raises(RuntimeError, match="image setup failed"):
        mc.run_experiment(ROOT, config, paths=rf.RunPaths(tmp_path), accept_eula=True)
