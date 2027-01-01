"""Exercise overlapping builds with disposable local Docker images.

RUN_MINECRAFT_IMAGE_TESTS=1 python -m pytest -q tests/test_minecraft_run_image_retention.py
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock
from uuid import uuid4

import pytest

from src.server.environments.minecraft_realtime_v2 import images


def test_child_uses_parent_pins_and_custom_images_without_owning_tags(tmp_path, monkeypatch):
    record = tmp_path / "minecraft_images.json"
    server_id = "sha256:" + "1" * 64
    client_id = "sha256:" + "2" * 64
    custom = "caller:client"
    store = {custom: client_id}
    environment = {"MC_CLIENT_IMAGE": custom}
    removed = []

    def inspect(ref):
        if ref in store:
            return {"reference": ref, "id": store[ref], "prepared": store[ref] == server_id}

    def build(command):
        assert custom not in command
        tags = json.loads(record.read_text())
        assert set(tags) == {"server"}
        store[tags["server"]] = server_id

    def remove(command, **kwargs):
        removed.append(command[-1])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(images, "inspect_image", inspect)
    monkeypatch.setattr(subprocess, "run", remove)
    with images.runtime_images(tmp_path, environment, build=build) as pins:
        assert "run_tag" not in pins["client"]
        assert pins["client"]["reference"] == custom
        store.update({server_id: server_id, client_id: client_id})
        with images.runtime_images(tmp_path, environment.copy(), build=pytest.fail) as inherited:
            assert inherited == pins
        assert not removed and record.is_file()
    assert removed == [pins["server"]["run_tag"]]
    assert not record.exists()


def test_launch_never_adopts_tags_from_a_previous_run(tmp_path, monkeypatch):
    record = tmp_path / "minecraft_images.json"
    record.write_text('{"client": "other-run:client"}')
    monkeypatch.setattr(images, "inspect_image", lambda ref: None)
    commands = Mock()
    monkeypatch.setattr(subprocess, "run", commands)
    with pytest.raises(FileExistsError):
        with images.runtime_images(tmp_path, {}, build=commands):
            pytest.fail("stale record was ignored")
    commands.assert_not_called()
    assert json.loads(record.read_text()) == {"client": "other-run:client"}


def test_incomplete_cleanup_keeps_record_and_tries_both_tags(tmp_path, monkeypatch):
    monkeypatch.setattr(images, "inspect_image", lambda ref: None)
    remove = Mock(side_effect=[OSError("daemon unavailable"), subprocess.CompletedProcess([], 0)])
    monkeypatch.setattr(subprocess, "run", remove)
    with pytest.raises(RuntimeError, match="prepared assets"):
        with images.runtime_images(tmp_path, {}, build=lambda _: None):
            pytest.fail("image disappeared before pinning")
    tags = json.loads((tmp_path / "minecraft_images.json").read_text())
    assert [call.args[0][-1] for call in remove.call_args_list] == list(tags.values())


@pytest.mark.skipif(os.getenv("RUN_MINECRAFT_IMAGE_TESTS") != "1", reason="Requires Docker")
def test_retry_uses_original_images_after_another_build(tmp_path, monkeypatch):
    prefix = f"envtraverse-retention-test-{uuid4().hex}"
    built_tags = set()
    for service in images.DEFAULT_IMAGES:
        monkeypatch.setitem(images.DEFAULT_IMAGES, service, f"{prefix}-{service}")

    def start(stack, name):
        root = tmp_path / name
        root.mkdir()
        context = root / "context"
        context.mkdir()

        def build(command):
            # Use the real build tags and replace only the Dockerfile and context.
            tags = [command[i + 1] for i, arg in enumerate(command) if arg == "-t"]
            assert len(tags) == 2 and all(tag.startswith(prefix + "-") for tag in tags)
            built_tags.update(tags)
            service = Path(command[command.index("-f") + 1]).parent.name
            (context / "fixture").write_text(f"{prefix}-{name}-{service}")
            dockerfile = context / "Dockerfile"
            dockerfile.write_text(
                f"FROM scratch\nLABEL {images.PREPARED_LABEL}={images.PREPARED_VERSION}\n"
                'COPY fixture /fixture\nCMD ["/fixture"]\n'
            )
            subprocess.run([*command[:command.index("-f")], "--network=none", "-f", str(dockerfile),
                            str(context)], check=True, timeout=60)

        env = {}
        pins = stack.enter_context(images.runtime_images(root, env, build=build))
        assert set(pins) == set(images.DEFAULT_IMAGES)
        for service, pin in pins.items():
            assert env[f"MC_{service.upper()}_IMAGE"] == pin["id"]
            assert images.inspect_image(pin["run_tag"])["id"] == pin["id"]
        return pins

    def create_world(stack, pins):
        for pin in pins.values():
            container = subprocess.check_output(
                ["docker", "create", "--pull=never", "--network=none", pin["id"]], text=True, timeout=30,
            ).strip()
            stack.callback(subprocess.run, ["docker", "rm", container], check=True, timeout=30)

    # A's containers exist when B replaces :latest. A then tears them down
    # and recreates them by ID before its own runtime exits.
    try:
        with ExitStack() as run_b, ExitStack() as run_a:
            a = start(run_a, "a")
            with ExitStack() as first:
                create_world(first, a)
                b = start(run_b, "b")
            for service, pin in a.items():
                assert pin["id"] != b[service]["id"]
                assert images.inspect_image(pin["run_tag"])["id"] == pin["id"]
            with ExitStack() as retry:
                create_world(retry, a)
            run_a.close()
            for service, pin in b.items():
                assert images.inspect_image(a[service]["run_tag"]) is None
                assert images.inspect_image(pin["run_tag"])["id"] == pin["id"]
                assert images.inspect_image(images.DEFAULT_IMAGES[service])["id"] == pin["id"]
        for pin in b.values():
            assert images.inspect_image(pin["run_tag"]) is None
    finally:
        for tag in built_tags:
            if images.inspect_image(tag) is not None:
                subprocess.run(["docker", "image", "rm", "--no-prune", tag], check=True, timeout=30)
