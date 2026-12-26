"""Build default Minecraft images with Docker's cache and pin each runtime to immutable IDs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

PREPARED_LABEL = "io.envtraverse.minecraft_realtime_v2.prepared"
PREPARED_VERSION = "1"
DEFAULT_IMAGES = {"server": "minecraft-realtime-v2-server", "client": "minecraft-realtime-v2-client"}


def is_default_image(service: str, reference: str) -> bool:
    default = DEFAULT_IMAGES[service]
    return reference in (default, default + ":latest")


def build_commands(environment, *, verbose=False):
    """Let Docker check its layer cache once per default image, before starting the runtime."""
    game = Path(__file__).resolve().parent / "game"
    flags = [] if verbose else ["--quiet"]
    for service, default in DEFAULT_IMAGES.items():
        reference = environment.get(f"MC_{service.upper()}_IMAGE", default)
        if not is_default_image(service, reference):
            continue  # Custom images and already pinned IDs belong to the caller.
        context = game / "server" if service == "server" else game
        yield ["docker", "build", *flags, "-t", default, "-f", str(game / service / "Dockerfile"), str(context)]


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


def pin_images(environment=None) -> dict[str, dict]:
    """Mutate only the supplied runtime environment, preserving original references."""
    environment = os.environ if environment is None else environment
    images = {}
    for service, default in DEFAULT_IMAGES.items():
        reference = environment.get(f"MC_{service.upper()}_IMAGE", default)
        image = inspect_image(reference)
        if is_default_image(service, reference) and (image is None or not image["prepared"]):
            raise RuntimeError(f"Minecraft {service} image is missing or lacks prepared assets. "
                               "Run host_runtime/setup.sh to inspect the Docker build output.")
        if image is None:
            raise RuntimeError(f"Configured custom Minecraft image does not exist: {reference}")
        images[service] = image
    for service, image in images.items():
        key = f"MC_{service.upper()}_IMAGE"
        image["reference"] = environment.get(key + "_REFERENCE", image["reference"])
        environment[key + "_REFERENCE"] = image["reference"]
        environment[key] = image["id"]
    return images


if __name__ == "__main__":
    build_images(os.environ, verbose=True)
