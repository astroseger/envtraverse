"""Controller integration for a single realtime game with an ordered account pool."""
from pathlib import Path
from unittest.mock import Mock, call, patch

import pytest
import yaml

import run_controller as controller
from src.controller import run_backends as rb
from src.controller import run_funs as rf


ROTATE = "rotate_codex_accounts_on_recovery"
ACCOUNTS = ["second", "first"]  # Deliberately different from lock acquisition order.


@pytest.fixture
def paths(tmp_path, monkeypatch):
    paths = rf.RunPaths(tmp_path / "experiment", tmp_path / "external accounts")
    paths.root.mkdir()
    for name in [*ACCOUNTS, "third", "fourth"]:
        directory = paths.accounts_dir / name
        directory.mkdir(parents=True)
        (directory / "auth.json").write_text('{"test": true}')
    # Exercise real file locks on the fixture without querying Docker.
    monkeypatch.setattr(rb, "ensure_account_not_in_use", Mock())
    return paths


def parse(paths, **overrides):
    data = {
        "backend": rb.CODEX_CHATGPT,
        "agent": "realtime_agent_v1_08_wstop3",
        "agent_parameters": {"model": "test", "reasoning_effort": "medium",
                             "codex_account_fast_service_tier": True},
        "environment": "example", "games": ["counter"], "accounts": ACCOUNTS,
        **overrides,
    }
    paths.run_config.write_text(yaml.safe_dump(data))
    return controller.parse_run_config(paths.run_config, paths=paths)


@pytest.mark.parametrize("enabled", [True, False, None], ids=["rotation", "disabled", "default"])
def test_account_preflight_and_agent_launch(paths, enabled):
    config = parse(paths, **({ROTATE: enabled} if enabled is not None else {}))
    backend = rb.create_backend(config)
    images = rf.RunImages.create()
    names = rf.build_container_names(config.games)
    with (
        backend.reserve(),
        patch.object(rb, "run_reserved_live_command") as check,
        patch.object(rb, "clean_codex_account") as clean,
        patch.object(rf, "run_scheduler", return_value=0) as scheduler,
        patch.object(rf, "prepare_agent_run", return_value=rf.LaunchPreparation(["test"])) as prepare,
        patch.object(controller.subprocess, "Popen") as launch,
    ):
        backend.preflight(images.agent)
        assert [Path(c.args[0][2]) for c in check.call_args_list] == [
            paths.accounts_dir / name for name in ACCOUNTS
        ]
        assert clean.call_count == (len(ACCOUNTS) if enabled else 0)
        controller.run_scheduler(config, names, {"alias": "counter"}, images=images, backend=backend)
        slots = scheduler.call_args.kwargs["slots"]
        assert len(slots) == (1 if enabled else len(ACCOUNTS))
        scheduler.call_args.kwargs["launch_agent"](slots[0], "alias", "counter", lambda: None)

        cleaned = ACCOUNTS if enabled else [ACCOUNTS[0]]
        assert clean.call_count == len(cleaned)
        clean.assert_has_calls([
            call(name, account_lock_fd=backend.account_locks[name], fast_service_tier=True, paths=paths)
            for name in cleaned
        ], any_order=True)
        params = prepare.call_args.args[4]
        command = launch.call_args.args[0]
        if enabled:
            assert params[ROTATE] is True and params["accounts"] == ACCOUNTS
            assert f"{paths.accounts_dir}:/codex_accounts" in [arg.removesuffix(":rw") for arg in command]
            assert "CODEX_HOME=/codex_accounts/.active" in command
            assert not any(":/home/user/.codex" in arg for arg in command)
        else:
            assert "accounts" not in params and not params.get(ROTATE)
            assert f"{paths.accounts_dir / ACCOUNTS[0]}:/home/user/.codex" in command
            assert not any("/codex_accounts" in arg for arg in command)


def test_failed_account_check_aborts_before_cleaning_any_account(paths):
    backend = rb.create_backend(parse(paths, **{ROTATE: True}))
    with (
        backend.reserve(),
        patch.object(rb, "run_reserved_live_command", side_effect=[None, RuntimeError("bad account")]),
        patch.object(rb, "clean_codex_account") as clean,
    ):
        with pytest.raises(RuntimeError, match="bad account"):
            backend.preflight("test-image")
        clean.assert_not_called()


@pytest.mark.parametrize("overrides", [
    {ROTATE: "true"}, {ROTATE: 1},
    {"backend": rb.CODEX_API_KEY}, {"agent": "agent_v1_08_wstop3"},
    {"games": ["counter", "other"]}, {"accounts": ["active_account"]},
])
def test_rotation_requires_explicit_boolean_and_supported_run(paths, overrides):
    with pytest.raises(RuntimeError, match="rotate_codex_accounts_on_recovery|rotation"):
        parse(paths, **{ROTATE: True, **overrides})


@pytest.mark.parametrize("key, value", [(ROTATE, True), ("accounts", ACCOUNTS)])
def test_agent_parameters_cannot_enable_or_supply_the_pool(paths, key, value):
    with pytest.raises(RuntimeError, match=key):
        parse(paths, agent_parameters={"model": "test", "reasoning_effort": "medium", key: value})


def test_memory_mount_cannot_hide_active_home(paths):
    with pytest.raises(RuntimeError, match="/codex_accounts"):
        parse(paths, **{ROTATE: True}, mem_disk_mounts=[{"mount": "/codex_accounts/.active", "size": "1mb"}])


@pytest.mark.parametrize("name", ["active_account", ".active/auth.json"])
def test_leftover_rotation_state_is_preserved_and_blocks_reservation(paths, name):
    backend = rb.create_backend(parse(paths, **{ROTATE: True}))
    marker = paths.accounts_dir / name
    marker.parent.mkdir(exist_ok=True)
    marker.write_text("interrupted run")
    with pytest.raises(RuntimeError):
        with backend.reserve():
            pytest.fail("Reserved a pool with unresolved account state")
    assert marker.read_text() == "interrupted run"


def test_interrupted_rotation_is_reported_when_reservation_ends(paths):
    backend = rb.create_backend(parse(paths, **{ROTATE: True}))
    marker = paths.accounts_dir / "active_account"
    with pytest.raises(RuntimeError):
        with backend.reserve():
            marker.write_text(ACCOUNTS[0])
    assert marker.read_text() == ACCOUNTS[0]


def test_disjoint_rotations_cannot_share_the_same_active_home(paths):
    first = rb.create_backend(parse(paths, **{ROTATE: True}))
    other = rb.create_backend(parse(paths, accounts=["third", "fourth"], **{ROTATE: True}))
    with first.reserve():
        with pytest.raises(RuntimeError):
            with other.reserve():
                pytest.fail("Concurrent rotations in the same accounts directory")
    with other.reserve():
        pass  # The first reservation released the shared home.
