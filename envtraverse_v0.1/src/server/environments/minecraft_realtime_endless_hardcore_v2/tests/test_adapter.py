"""Adapter and wire contract tests. No running Minecraft instance is required."""
import json
from uuid import uuid4

import pytest

from environments.minecraft_realtime_v2.catalog import get_task
from environments.minecraft_realtime_v2.compat import (
    EnvironmentError, EnvironmentStartError, FatalEnvironmentError, InvalidActionError,
)
from environments.minecraft_realtime_v2.protocol import RuntimeClient, RuntimeFault, observation
from environments.minecraft_realtime_v2.resources import MEMORY_FRAME_PATH
from environments.minecraft_realtime_v2.settings import Settings as WorldSettings
from environments.minecraft_realtime_endless_hardcore_v2.actions import validate_action
from environments.minecraft_realtime_endless_hardcore_v2.description import environment_description
from environments.minecraft_realtime_endless_hardcore_v2.environment_manager import EnvironmentManager
from environments.minecraft_realtime_endless_hardcore_v2.settings import Settings


def test_settings_round_trip_and_shared_world_options():
    settings = Settings.from_dict({"seed": -65, "render_fps": 20, "capture_fps": 30, "width": 800})
    assert settings.difficulty == "normal"
    assert Settings.from_dict(settings.to_dict()) == settings
    assert "hardcore" not in settings.to_dict()
    assert settings.for_attempt(1) == settings.for_attempt(99) == WorldSettings(seed=-65, render_fps=20, width=800)
    assert Settings(difficulty="hard").for_attempt(1).hardcore is False


def test_seed_sequence_is_reproducible_and_wraps_at_signed_boundary():
    settings = Settings(seed=2**63 - 1, seed_mode="sequence")
    for attempt, seed in ((1, 2**63 - 1), (2, -2**63), (3, -2**63 + 1)):
        assert settings.for_attempt(attempt).seed == seed
        assert Settings.from_dict(settings.to_dict()).for_attempt(attempt).seed == seed
    for number in (True, 0, -1, 1.5):
        with pytest.raises(ValueError):
            settings.for_attempt(number)


@pytest.mark.parametrize("options", [
    {"hardcore": False}, {"hardcore": True}, {"seed_mode": "random"}, {"seed": 2**63},
    {"difficulty": "hardcore"}, {"render_fps": 25}, {"minecraft_task_timeout_seconds": 0},
])
def test_invalid_settings_are_rejected_by_manager_and_host(options):
    with pytest.raises(ValueError):
        Settings.from_dict(options)
    with pytest.raises(ValueError):
        EnvironmentManager(options)


def test_retry_takes_no_parameters_and_input_validation_matches_v2():
    assert validate_action({"id": "retry"}) == {"id": "retry"}
    assert validate_action({"id": "key_press", "key": "e"})["duration_ms"] == 250
    for action in ({"id": "retry", "seed": 5}, {"id": "mouse_move", "x": 640, "y": 30}, {"id": "respawn"}):
        with pytest.raises(RuntimeFault) as raised:
            validate_action(action, width=640)
        assert raised.value.code == "invalid_action"


@pytest.mark.parametrize("mode, text", [("fixed", "same seed"), ("sequence", "new seed")])
def test_public_description_explains_retry_and_frame_location(mode, text):
    task = get_task("kill_zombie")
    settings = Settings(seed_mode=mode, render_fps=20, minecraft_task_timeout_seconds=600)
    description = environment_description(task, settings, latest_frame_path=MEMORY_FRAME_PATH)
    assert task["instruction"] in description
    assert '{"id":"retry"}' in description and "only accepted action" in description
    assert "from scratch" in description and text in description
    assert "600 seconds total" in description and "20 times per second" in description
    assert MEMORY_FRAME_PATH in description and str(settings.seed) not in description


def test_rejections_and_retry_keep_the_same_session_and_resources(monkeypatch):
    session = uuid4().hex
    resources = {"session_id": session, "mem_disk_mounts": [
        {"mount": "/latest_frame", "size_bytes": 10_000_000, "volume": f"envtraverse-mem-{session}-0"}]}
    monkeypatch.setenv("ENVTRAVERSE_RESOURCES", json.dumps(resources))
    calls = []
    replies = iter([RuntimeFault("invalid_action", "still alive"),
                    RuntimeFault("invalid_action", "only retry is available"), False, True])

    def call(client, method, **params):
        calls.append((client.timeout, method, params))
        if method == "start":
            return {"session_id": session, "environment_description": "Play", "observation": observation({})}
        if method == "close":
            return {"closed": True}
        result = next(replies)
        if isinstance(result, RuntimeFault):
            raise result
        return {"observation": observation({"action.json": '{"accepted":true}'}, terminal=result)}

    monkeypatch.setattr(RuntimeClient, "call", call)
    manager = EnvironmentManager({"session_id": session, "seed_mode": "sequence", "request_timeout_seconds": 30})
    manager.start_environment("craft_wooden_pickaxe")
    assert calls[0][2]["resources"] == resources
    assert calls[0][2]["settings"] == Settings(seed_mode="sequence").to_dict()
    with pytest.raises(InvalidActionError, match="still alive"):
        manager.move({"id": "retry"})
    with pytest.raises(InvalidActionError, match="only retry"):
        manager.move({"id": "release_all"})
    assert not manager.move({"id": "retry"}).terminal
    assert calls[-1][0] >= 720 and calls[-1][2]["action"] == {"id": "retry"}
    assert manager.move({"id": "key_down", "key": "w"}).terminal
    assert calls[-1][0] == 30
    with pytest.raises(InvalidActionError, match="terminal"):
        manager.move({"id": "retry"})
    manager.stop()
    assert len(calls) == 6
    assert {args["session_id"] for _, _, args in calls} == {session}
    assert len({args["owner_token"] for _, _, args in calls}) == 1


def test_runtime_error_is_distinct_from_an_invalid_retry(monkeypatch):
    manager = EnvironmentManager()
    monkeypatch.setattr(manager.client, "call", lambda *a, **kw: {
        "session_id": manager.session_id, "environment_description": "Play", "observation": observation({})})
    manager.start_environment("kill_zombie")
    errors = iter([TimeoutError(), RuntimeFault("unavailable", "restart failed")])

    def fail(*args, **kwargs):
        raise next(errors)

    monkeypatch.setattr(manager.retry_client, "call", fail)
    with pytest.raises(EnvironmentError, match="timed out") as error:
        manager.move({"id": "retry"})
    assert not isinstance(error.value, FatalEnvironmentError)
    with pytest.raises(FatalEnvironmentError, match="restart failed"):
        manager.move({"id": "retry"})


def test_peaceful_rejects_hostile_task_before_startup():
    with pytest.raises(EnvironmentStartError, match="hostile"):
        EnvironmentManager({"difficulty": "peaceful"}).start_environment("kill_zombie")
