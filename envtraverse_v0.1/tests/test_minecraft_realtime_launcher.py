from __future__ import annotations

from functools import partial
from importlib import import_module
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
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


def mock_launcher(tmp_path, monkeypatch, name, *, failure=None):
    """Exercise the real image lifecycle with a simulated Docker image store."""
    for key in ("MC_SERVER_IMAGE", "MC_CLIENT_IMAGE"):
        for suffix in ("", "_REFERENCE", "_RUN_TAG"):
            monkeypatch.delenv(key + suffix, raising=False)
    config = tmp_path / "config.yaml"
    config.write_text(f"environment: {name}\n")
    package = rf.MINECRAFT_GAME_PACKAGES[name]
    images = import_module(f"src.server.environments.{package}.images")
    ids = {"server": "sha256:" + "1" * 64, "client": "sha256:" + "2" * 64}
    store = {}
    state = SimpleNamespace(builds=[], events=[], tags={}, ids=ids, store=store)

    def inspect(reference):
        if reference not in store:
            return None
        return {"reference": reference, "id": store[reference], "prepared": True}

    def start(root, command, **kwargs):
        if command[:2] == ["docker", "build"]:
            # Crash recovery must be possible even if the first build fails.
            state.tags = json.loads((tmp_path / "minecraft_images.json").read_text())
            service = ("server", "client")[len(state.builds)]
            state.builds.append(command)
            if not (failure == "build" and service == "client"):
                store[state.tags[service]] = ids[service]
                # Another run has already replaced the shared tag by pin time.
                store[images.DEFAULT_IMAGES[service]] = "sha256:" + "f" * 64
            return SimpleNamespace(label="setup", service=service)
        state.runtime_command = command
        state.runtime_env = dict(kwargs["env"])
        return SimpleNamespace(label="runtime", stdout=StringIO())

    def wait(process, shutdown, **kwargs):
        if process.label == "setup" and len(state.builds) == 2:
            if failure == "interrupt":
                raise KeyboardInterrupt
            if failure == "build":
                return 1
        return 0

    def ready(*args, **kwargs):
        if failure == "startup":
            raise RuntimeError("runtime startup failed")
        return {"status": "ready"}

    def stop(process, **kwargs):
        if process:
            if process.label == "setup":
                assert kwargs.get("group")
                state.events.append("stop-" + process.service)
            else:
                state.events.append("stop-" + process.label)

    def remove(command, **kwargs):
        assert command[:4] == ["docker", "image", "rm", "--no-prune"]
        for tag in command[4:]:
            assert tag in state.tags.values()
            state.events.append("remove")
            if store.pop(tag, None) is None:
                return subprocess.CompletedProcess(command, 1, stderr=f"No such image: {tag}")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(images, "inspect_image", inspect)
    monkeypatch.setattr(mc, "start_process", start)
    monkeypatch.setattr(mc, "stop_process", stop)
    monkeypatch.setattr(mc, "wait_process", wait)
    monkeypatch.setattr(mc, "wait_ready", ready)
    monkeypatch.setattr(mc.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(label="controller"))
    monkeypatch.setattr(mc.subprocess, "run", remove)
    state.launch = partial(mc.run_experiment, ROOT, config, paths=rf.RunPaths(tmp_path), accept_eula=True)
    return state


@pytest.mark.parametrize("name,tag", [
    ("minecraft_realtime", "minecraft-realtime"),
    ("minecraft_realtime_v2", "minecraft-realtime-v2"),
    (ENDLESS, "minecraft-realtime-v2"),
])
def test_wrapper_keeps_run_images_until_runtime_stops(tmp_path, monkeypatch, name, tag):
    run = mock_launcher(tmp_path, monkeypatch, name)
    assert run.launch() == 0
    assert len(run.builds) == 2
    packages = ROOT / "src/server/environments"
    game_package = "minecraft_realtime_v2" if name == ENDLESS else name
    assert set(run.tags) == {"server", "client"}
    assert len({t.split(":run-")[-1] for t in run.tags.values()}) == 1
    for service, command in zip(("server", "client"), run.builds):
        default = f"{tag}-{service}"
        assert re.fullmatch(default + r":run-[0-9a-f]{32}", run.tags[service])
        assert [command[i + 1] for i, flag in enumerate(command) if flag == "-t"] == [default, run.tags[service]]
        assert Path(command[command.index("-f") + 1]) == packages / game_package / "game" / service / "Dockerfile"
        assert "--no-cache" not in command
        assert "--pull" not in command
        key = f"MC_{service.upper()}_IMAGE"
        assert run.runtime_env[key] == run.ids[service]
        assert run.runtime_env[key + "_REFERENCE"] == default
        assert run.runtime_env[key + "_RUN_TAG"] == run.tags[service]
        assert default in run.store and run.tags[service] not in run.store
    assert run.events[-4:] == ["stop-controller", "stop-runtime", "remove", "remove"]
    assert run.events.count("remove") == 2
    assert not (tmp_path / "minecraft_images.json").exists()
    assert Path(run.runtime_command[1]) == packages / name / "host_runtime/run.sh"
    assert "--max-sessions" not in run.runtime_command


@pytest.mark.parametrize("failure", ["build", "interrupt", "startup"])
def test_wrapper_releases_run_tags_on_failure(tmp_path, monkeypatch, failure):
    run = mock_launcher(tmp_path, monkeypatch, ENDLESS, failure=failure)
    if failure == "interrupt":
        assert run.launch() == 130
        assert run.events.index("stop-client") < run.events.index("remove")
    else:
        message = "image setup failed" if failure == "build" else "runtime startup failed"
        with pytest.raises(RuntimeError, match=message):
            run.launch()
    if failure == "startup":
        assert run.events.index("stop-runtime") < run.events.index("remove")
    else:
        assert not hasattr(run, "runtime_command")
    assert len(run.builds) == 2
    assert not set(run.tags.values()).intersection(run.store)
    assert not (tmp_path / "minecraft_images.json").exists()
