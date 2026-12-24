"""Run the native Iter agent and client offline in a prebuilt agent image.

ITER_NATIVE_DOCKER_TESTS=1 ITER_NATIVE_TEST_IMAGE=<image> \
    python -m pytest -q tests/test_iter_native.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid

from analysis_scripts.extract_raw_cost_tokens import extract_token_counts
from src.controller import run_funs as rf


@unittest.skipUnless(os.environ.get("ITER_NATIVE_DOCKER_TESTS") == "1",
                     "Set ITER_NATIVE_DOCKER_TESTS=1 and ITER_NATIVE_TEST_IMAGE for the offline Iter smoke")
class IterNativeIntegrationTest(unittest.TestCase):
    def test_native_client_channel_and_scientific_tools(self):
        image = os.environ.get("ITER_NATIVE_TEST_IMAGE", "")
        self.assertTrue(image and not image.startswith("-") and not any(c.isspace() for c in image),
                        "ITER_NATIVE_TEST_IMAGE must name a local agent image")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        extra = "First line\nSecond line α"
        prepared = rf.prepare_agent_run("iter_agent_native_v1", root, "http://offline", "alias", {
            "model": "demo", "reasoning_effort": "high", "additional_prompt_text": extra,
        })
        runtime = root / "run"
        # Load the HTTP fixtures in the actual entrypoint's child processes.
        shutil.copyfile(Path(__file__).parent / "fixtures/iter_native_smoke.py", runtime / "sitecustomize.py")
        name = "iter-native-smoke-" + uuid.uuid4().hex
        command = [
            "docker", "run", "--rm", "--pull=never", "--init", "--name", name, "--network", "none",
            "-e", "PYTHONPATH=/home/user/run", "-e", "ITER_CHATGPT_HOME=/tmp/synthetic-account",
            *rf.agent_launch_args(prepared), image, *prepared.command,
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        finally:
            # Killing a timed-out Docker client does not terminate its container.
            subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=20, check=False)
        log = runtime / "agent.log"
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + (log.read_text() if log.exists() else ""))

        # The third request proves that send and nop did not end the native loop.
        workspace = runtime / "agent_run"
        self.assertTrue((workspace / "iter.py").is_file())
        for directory in ("tools", "channels", "transformations", "memory"):
            self.assertTrue((workspace / directory).is_dir(), directory)
        first, second, third = [json.loads(line) for line in (workspace / "requests.jsonl").read_text().splitlines()]
        self.assertEqual(first["model"], "demo")
        self.assertEqual(first["reasoning"], {"effort": "high"})
        self.assertEqual(second["tools"], first["tools"])
        self.assertEqual((workspace / "inspect_task.py").read_bytes(), b"")
        self.assertFalse((workspace / "inspect.py").exists())
        for body in (first, second, third):
            self.assertEqual(body["tool_choice"], "required")
            self.assertTrue(body["tools"])
            tasks = [m["content"] for m in body["input"] if m.get("role") == "user" and extra in m["content"]]
            self.assertEqual(len(tasks), 1)
            self.assertIn("[user]", tasks[0])
            self.assertIn("environment description: /observations/environment_description.md\nstep: 0", tasks[0])
        outputs = {m["call_id"]: m["output"] for m in third["input"] if m["type"] == "function_call_output"}
        for tool, executable in (("python", "python"), ("shell", "python"), ("shell", "python3")):
            self.assertIn(f"/opt/iter-venv/bin/{executable} /opt/iter-venv /usr/lib/python3/dist-packages/numpy/",
                          outputs[tool])
        self.assertIn("workspace helper 42", outputs["python"])
        self.assertIn("SUCCESS", outputs["send"])
        self.assertIn("SUCCESS", outputs["nop"])
        transcript = (workspace / "transcript.txt").read_text()
        self.assertIn("First line Second line α", transcript)
        self.assertIn("[send -> user] finished", transcript)
        self.assertIn(transcript.rstrip(), third["input"][0]["content"])
        self.assertIn("post_task_mode", json.loads((workspace / "loop_state.json").read_text()))
        self.assertEqual(json.loads((runtime / "messages.jsonl").read_text()), {"content": "finished"})
        self.assertEqual(extract_token_counts(log), {
            "input_tokens": 20, "cached_input_tokens": 0, "output_tokens": 24,
        })
        history = json.loads((workspace / "experience.json").read_text())
        self.assertEqual([m["role"] for m in history],
                         ["user", "assistant", "tool", "assistant", "tool", "tool", "tool"])
