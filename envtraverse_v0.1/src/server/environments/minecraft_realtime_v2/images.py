"""Build default Minecraft images with Docker's cache and pin each runtime to immutable IDs."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess

if "." in (__package__ or ""):
    from ..minecraft_image_tags import build_image, retained_tags
else:
    if not __package__:  # Direct execution of images.py or smoke.py.
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from minecraft_image_tags import build_image, retained_tags

PREPARED_LABEL = "io.envtraverse.minecraft_realtime_v2.prepared"
PREPARED_VERSION = "1"
DEFAULT_IMAGES = {"server": "minecraft-realtime-v2-server", "client": "minecraft-realtime-v2-client"}


def is_default_image(service: str, reference: str) -> bool:
    default = DEFAULT_IMAGES[service]
    return reference in (default, default + ":latest")


def build_commands(environment, *, verbose=False, run_tags=None):
    """Let Docker check its layer cache once per default image, before starting the runtime."""
    game = Path(__file__).resolve().parent / "game"
    flags = [] if verbose else ["--quiet"]
    for service, default in DEFAULT_IMAGES.items():
        reference = environment.get(f"MC_{service.upper()}_IMAGE", default)
        if not is_default_image(service, reference):
            continue  # Custom images and already pinned IDs belong to the caller.
        context = game / "server" if service == "server" else game
        tags = ["-t", default]
        if run_tags:
            tags.extend(["-t", run_tags[service]])
        yield ["docker", "build", *flags, *tags, "-f", str(game / service / "Dockerfile"), str(context)]


def build_images(environment, *, verbose=False):
    for command in build_commands(environment, verbose=verbose):
        # Even a quiet build prints the image ID. Keep smoke output JSON-only.
        subprocess.run(command, check=True, stdout=None if verbose else subprocess.DEVNULL)


def inspect_image(reference: str) -> dict | None:
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", '{"id":{{json .Id}},"labels":{{json .Config.Labels}}}', reference],
        capture_output=True, text=True, timeout=15)
    if result.returncode:
        if "No such image" in result.stderr or "No such object" in result.stderr:
            return None
        raise RuntimeError("Cannot inspect Docker images; check that the Docker daemon is available")
    image = json.loads(result.stdout)
    if not isinstance(image.get("id"), str) or not image["id"].startswith("sha256:"):
        raise RuntimeError("Docker returned an invalid image identity")
    return {"reference": reference, "id": image["id"],
            "prepared": (image.get("labels") or {}).get(PREPARED_LABEL) == PREPARED_VERSION}


def pin_images(environment=None, *, run_tags=None) -> dict[str, dict]:
    """Mutate only the supplied runtime environment, preserving original references."""
    environment = os.environ if environment is None else environment
    images = {}
    for service, default in DEFAULT_IMAGES.items():
        key = f"MC_{service.upper()}_IMAGE"
        reference = environment.get(key, default)
        # Another build can replace :latest even before both builds finish.
        tag = (run_tags or {}).get(service)
        image = inspect_image(tag or reference)
        if is_default_image(service, reference) and (image is None or not image["prepared"]):
            raise RuntimeError(f"Minecraft {service} image is missing or lacks prepared assets. "
                               "Run host_runtime/setup.sh to inspect the Docker build output.")
        if image is None:
            raise RuntimeError(f"Configured custom Minecraft image does not exist: {reference}")
        image["reference"] = environment.get(key + "_REFERENCE", reference)
        run_tag = tag or environment.get(key + "_RUN_TAG")
        if run_tag:
            image["run_tag"] = run_tag
        images[service] = image
    for service, image in images.items():
        key = f"MC_{service.upper()}_IMAGE"
        environment[key + "_REFERENCE"] = image["reference"]
        if "run_tag" in image:
            environment[key + "_RUN_TAG"] = image["run_tag"]
        environment[key] = image["id"]
    return images


@contextmanager
def runtime_images(root, environment, *, build=build_image):
    """Own only default builds. Compose always receives exact image IDs."""
    defaults = {service: name for service, name in DEFAULT_IMAGES.items()
                if is_default_image(service, environment.get(f"MC_{service.upper()}_IMAGE", name))}
    with retained_tags(root, defaults, inspect_image) as tags:
        for command in build_commands(environment, run_tags=tags):
            build(command)
        yield pin_images(environment, run_tags=tags)


if __name__ == "__main__":
    build_images(os.environ, verbose=True)
