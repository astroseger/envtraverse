"""Keep Minecraft build results addressable until their host runtime exits."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import threading
from uuid import uuid4

LOGGER = logging.getLogger(__name__)


def build_image(command):
    """A standalone runtime must stop the Buildx plugin before removing its tags."""
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, start_new_session=True)
    try:
        status = process.wait()
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        process.wait()
        raise
    if status:
        raise subprocess.CalledProcessError(status, command)


def _remove_tags(tags, record):
    complete = True
    for tag in tags.values():
        try:
            result = subprocess.run(["docker", "image", "rm", "--no-prune", tag],
                                    capture_output=True, text=True, timeout=30)
            if result.returncode:
                # An interrupted build might not have exported both images.
                error = result.stderr or ""
                if "No such image" in error or "No such object" in error:
                    continue
                LOGGER.warning("Could not remove Minecraft tag %s: %s", tag, error.strip())
                complete = False
        except (OSError, subprocess.SubprocessError):
            LOGGER.exception("Could not remove Minecraft tag %s", tag)
            complete = False
    if complete:
        try:
            record.unlink(missing_ok=True)
        except OSError:
            LOGGER.exception("Could not remove Minecraft image record %s", record)


@contextmanager
def retained_tags(root: Path, defaults: dict[str, str], inspect_image):
    """Only the process building default images owns tags, even for nested launches."""
    if not defaults:
        yield {}
        return
    run_id = uuid4().hex
    tags = {service: f"{name}:run-{run_id}" for service, name in defaults.items()}
    for tag in tags.values():
        if inspect_image(tag) is not None:
            raise RuntimeError(f"Minecraft image tag already exists: {tag}")

    # The runtime creates run_mc/ later and changes its working directory.
    record = root.resolve() / "minecraft_images.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    main = threading.current_thread() is threading.main_thread()
    with ExitStack() as restore:
        # Standalone launches have no controller signal handler during builds.
        if main and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
            previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
            restore.callback(signal.signal, signal.SIGTERM, previous)
        # Never adopt names from disk or from another process's environment.
        with record.open("x", encoding="utf-8") as output:
            json.dump(tags, output, indent=2)
            output.write("\n")
        try:
            yield tags
        finally:
            if main:
                for sig in (signal.SIGTERM, signal.SIGINT):
                    previous = signal.signal(sig, signal.SIG_IGN)
                    restore.callback(signal.signal, sig, previous)
            _remove_tags(tags, record)
