from types import SimpleNamespace
import json
from pathlib import Path

import pytest

from minecraft_realtime_v2 import images


def test_docker_checks_each_default_image_with_its_own_build_context():
    game = Path(images.__file__).parent / "game"
    server, client = images.build_commands({})
    assert server[-5:] == ["-t", "minecraft-realtime-v2-server", "-f",
                           str(game / "server/Dockerfile"), str(game / "server")]
    assert client[-5:] == ["-t", "minecraft-realtime-v2-client", "-f",
                           str(game / "client/Dockerfile"), str(game)]
    assert list(images.build_commands({"MC_SERVER_IMAGE": "custom:local",
                                       "MC_CLIENT_IMAGE": "minecraft-realtime-v2-client:latest"})) == [client]


def test_prepared_images_are_resolved_to_ids_once(monkeypatch):
    refs = []
    def inspect(command, **kwargs):
        refs.append(command[-1])
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({
            "id": "sha256:" + ("1" if command[-1].endswith("server") else "2") * 64,
            "labels": {images.PREPARED_LABEL: images.PREPARED_VERSION}}))
    monkeypatch.setattr(images.subprocess, "run", inspect)
    environment = {}
    resolved = images.pin_images(environment)
    assert refs == ["minecraft-realtime-v2-server", "minecraft-realtime-v2-client"]
    assert environment["MC_SERVER_IMAGE"] == "sha256:" + "1" * 64
    assert environment["MC_CLIENT_IMAGE"] == "sha256:" + "2" * 64
    assert environment["MC_CLIENT_IMAGE_REFERENCE"] == "minecraft-realtime-v2-client"
    assert all(image["prepared"] for image in resolved.values())
    assert list(images.build_commands(environment)) == []


def test_only_default_images_require_prepared_assets(monkeypatch):
    monkeypatch.setattr(images, "inspect_image", lambda ref: {
        "id": "sha256:" + "a" * 64, "reference": ref, "prepared": False})
    with pytest.raises(RuntimeError, match="prepared assets"):
        images.pin_images({})
    custom = {"MC_SERVER_IMAGE": "custom:server", "MC_CLIENT_IMAGE": "custom:client"}
    assert list(images.build_commands(custom)) == []
    assert images.pin_images(custom)["server"]["reference"] == "custom:server"


def test_missing_image_is_distinct_from_unavailable_docker(monkeypatch):
    monkeypatch.setattr(images.subprocess, "run", lambda *args, **kwargs:
        SimpleNamespace(returncode=1, stdout="", stderr="Error: No such image: test"))
    assert images.inspect_image("test") is None
    with pytest.raises(RuntimeError, match="prepared assets"):
        images.pin_images({})
    with pytest.raises(RuntimeError, match="custom:server"):
        images.pin_images({"MC_SERVER_IMAGE": "custom:server"})
    monkeypatch.setattr(images.subprocess, "run", lambda *args, **kwargs:
        SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to Docker daemon"))
    with pytest.raises(RuntimeError, match="daemon"):
        images.inspect_image("test")
