"""Check both prebuilt Minecraft clients with Docker and a host JDK 11+.

RUN_MINECRAFT_GLFW_TESTS=1 python -m pytest -q tests/test_minecraft_glfw.py
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


LWJGL = "/data/client/minecraft/libraries/org/lwjgl"
MODULES = ("lwjgl", "lwjgl-glfw")
VERSION = "3.3.3"


def check_rollover():
    """Run inside the client image on a private Xvfb display."""
    from Xlib import X, XK, display, protocol
    from bridge.input import KEYS
    from client.runtime import launch_command

    options = [option for arg in launch_command() if arg.startswith("--jvm-arg=")
               for option in arg.removeprefix("--jvm-arg=").split(",")]
    overrides = [opt for opt in options if opt.startswith("-Dorg.lwjgl.glfw.libname=")]
    assert overrides == ["-Dorg.lwjgl.glfw.libname=/opt/envtraverse/libglfw.so"], options
    classpath = ":".join(["/probe", *(f"{LWJGL}/{mod}/{VERSION}/*" for mod in MODULES)])
    batches = [
        (0xfffffff0, True),   # First use, just before rollover
        (0xfffffff0, False),  # Duplicate
        (0x10, True),         # Same keys, 32 ms later
        (0x10, False),        # Duplicate after rollover
        (0x0f, False),        # Out of order
        (0xfffffff8, False),  # Delayed event from before rollover
        (0x20, True),         # Stale events must not poison the next press
    ]
    d = display.Display()
    codes = [d.keysym_to_keycode(XK.string_to_keysym(key)) for key in KEYS.values()]
    assert len(set(codes)) == 21 and 0 not in codes
    marker = d.keysym_to_keycode(XK.XK_F12)
    command = ["java", *overrides, "-cp", classpath, "MinecraftGlfwProbe", str(len(batches))]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as java:
        target = d.create_resource_object("window", int(java.stdout.readline()))
        target.set_input_focus(X.RevertToParent, X.CurrentTime)
        for sequence, (timestamp, _) in enumerate(batches, start=1):
            # F12 has its own increasing timestamps. Its release ends each batch
            # even when the correct response is zero callbacks for the game keys.
            for code in [*codes, marker]:
                for event in (protocol.event.KeyPress, protocol.event.KeyRelease):
                    target.send_event(event(
                        detail=code, time=sequence if code == marker else timestamp,
                        window=target, root=d.screen().root, child=X.NONE, same_screen=1,
                        root_x=0, root_y=0, event_x=0, event_y=0, state=0,
                    ), event_mask=X.KeyPressMask | X.KeyReleaseMask)
        d.sync()
        for timestamp, accepted in batches:
            callbacks = json.loads(java.stdout.readline())
            expected = [[code, action] for code in codes for action in (1, 0)] if accepted else []
            assert callbacks == expected, (hex(timestamp), callbacks, expected)
        assert java.wait() == 0
    d.close()


@unittest.skipUnless(os.getenv("RUN_MINECRAFT_GLFW_TESTS") == "1", "Requires local client images")
class MinecraftGlfwTests(unittest.TestCase):
    def test_keyboard_rollover(self):
        for image in ("minecraft-realtime-client", "minecraft-realtime-v2-client"):
            with self.subTest(image=image), tempfile.TemporaryDirectory() as directory:
                docker = ["docker", "run", "--rm", "--pull=never", "--network", "none"]
                # The runtime is a JRE. Compile on the host against the exact image jars.
                root = Path(directory)
                probe = root / "probe"
                probe.mkdir()
                shutil.copy(__file__, probe)
                for mod in MODULES:
                    jar = f"{mod}-{VERSION}.jar"
                    path = f"{LWJGL}/{mod}/{VERSION}/{jar}"
                    (root / jar).write_bytes(subprocess.check_output(
                        [*docker, "--entrypoint", "cat", image, path], timeout=30))
                source = Path(__file__).parent / "fixtures/MinecraftGlfwProbe.java"
                subprocess.run(["javac", "--release", "11", "-proc:none", "-cp", f"{root}/*",
                                "-d", probe, source], check=True, timeout=30)
                subprocess.run([
                    *docker, "--init", "-v", f"{probe}:/probe:ro", "-w", "/probe", "--entrypoint", "timeout",
                    image, "-k", "2s", "20s", "xvfb-run", "-a", "python", "-B", "-c",
                    "from test_minecraft_glfw import check_rollover; check_rollover()",
                ], check=True, timeout=40)
