"""Opt-in native FreeHand CLI test with synthetic responses and no credentials.

Build a compatible agent image first, then run:
  FREEHAND_NATIVE_DOCKER_TESTS=1 FREEHAND_NATIVE_TEST_IMAGE=<image> \
    python -m unittest tests.test_freehand_native

The test never builds/pulls an image or mounts accounts. The checkout is read
only, networking is disabled, and every test-created file lives in container
tmpfs. Only credential checking and the model response are replaced in memory;
native CLI, JSON events, sessions, resume and bash execution remain real. Usage
is read directly from native files both during a tool call and after shutdown.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(
    os.environ.get("FREEHAND_NATIVE_DOCKER_TESTS") == "1",
    "Set FREEHAND_NATIVE_DOCKER_TESTS=1 and FREEHAND_NATIVE_TEST_IMAGE for the offline native CLI smoke",
)
class FreeHandNativeIntegrationTest(unittest.TestCase):
    def run_fixture(self, fixture):
        image = os.environ.get("FREEHAND_NATIVE_TEST_IMAGE", "")
        self.assertTrue(image and not image.startswith("-") and not any(c.isspace() for c in image),
                        "FREEHAND_NATIVE_TEST_IMAGE must name an existing compatible image; no automatic build or pull")
        name = "freehand-native-smoke-" + uuid.uuid4().hex
        command = [
            "docker", "run", "--rm", "--pull=never", "--init", "--name", name,
            "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,mode=1777",
            "--mount", f"type=bind,src={ROOT},dst=/workspace,readonly",
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--workdir", "/tmp", image,
            "/opt/freehand/bin/python", "-B", f"/workspace/tests/fixtures/{fixture}",
            "--repo", "/workspace",
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        finally:
            # A killed Docker client can leave the container running. This name
            # belongs only to this invocation, including when creation failed.
            subprocess.run(["docker", "rm", "--force", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)
        return result

    def test_native_cli_resume_direct_live_usage_and_detached_cleanup(self):
        result = self.run_fixture('freehand_native_smoke.py')
        self.assertIn("PASS: real CLI new/resume JSON", result.stdout)
        self.assertIn("direct live usage during a native tool", result.stdout)
        self.assertIn("nonzero native exit and exact-session recovery", result.stdout)

    def test_sudo_detached_jobs_are_killed_and_reaped_without_touching_baseline(self):
        result = self.run_fixture('freehand_privileged_cleanup.py')
        self.assertIn('PASS: sudo detached TERM-ignoring jobs killed and reaped', result.stdout)
        self.assertIn('baseline preserved; helpers reaped', result.stdout)


if __name__ == "__main__":
    unittest.main()
