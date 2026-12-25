"""Credential-free tests of Iter preparation, startup and task delivery."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from src.agents.iter_agent_native_v1 import prepare_run as prepare
from src.agents.iter_agent_native_v1.agent import start
from src.agents.iter_agent_native_v1.agent.channels import user as channel
from src.controller.run_funs import prepare_agent_run


class NativeIterTest(unittest.TestCase):
    def setUp(self):
        self.game = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.game / "run"
        self.workspace = self.run / "agent_run"

    def prepare(self, helpers=None, **settings):
        parameters = {"model": "gpt-6.1-sol", "reasoning_effort": "high", **settings}
        return prepare_agent_run(
            "iter_agent_native_v1", self.game, "http://server:8879", "alias", parameters, helpers,
        )

    def test_defaults_and_isolated_mounts(self):
        launch = self.prepare(unrelated="private-setting")
        self.assertEqual(launch.command, ["python3", "start.py", "alias"])
        self.assertEqual(launch.environment, {
            "LLM_BACKEND": "chatgpt", "LLM_MODEL": "gpt-6.1-sol", "REASONING_EFFORT": "high",
            "TOOL_CHOICE": "required",
            "DYNAMIC_TIMEOUT": "300.0", "INIT_WAIT": "0",
        })
        self.assertEqual([(m.source.name, m.target, m.read_only) for m in launch.mounts], [
            ("client", "/client", False), ("observations", "/observations", False),
            ("run", "/home/user/run", False),
        ])
        self.assertEqual(json.loads((self.game / "client/client_config.json").read_text()), {
            "server_url": "http://server:8879", "observations_path": "/observations",
            "http_read_timeout_seconds": 3900,
        })
        for path in self.run.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"private-setting", path.read_bytes())
        self.assertFalse((self.run / "agent_runner.py").exists())
        self.assertFalse((self.run / "client").exists())
        self.assertFalse((self.run / "prompts").exists())
        for name in ("client.py", "client_storage.py"):
            self.assertEqual((self.game / "client" / name).read_bytes(),
                             (prepare.SOURCE / "client" / name).read_bytes())
        self.assertFalse(self.workspace.exists())

    def test_invalid_parameters_fail_before_writing_files(self):
        for key, value in (
            ("model", "openai/id"), ("model", "id#high"), ("reasoning_effort", "unknown"),
            ("additional_prompt_text", []), ("dynamic_timeout", False), ("dynamic_timeout", -1),
            ("dynamic_timeout", float("inf")), ("http_read_timeout_seconds", 0),
        ):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(RuntimeError, key):
                self.prepare(**{key: value})
            self.assertEqual(list(self.game.iterdir()), [])

    def setup_start(self, terminal=False):
        checkout = self.game / "checkout"
        (checkout / "channels").mkdir(parents=True)
        (checkout / "channels/terminal.py").touch()
        (checkout / "prompt.txt").write_text("Iter system prompt")
        (checkout / "iter.py").touch()
        (checkout / ".gitignore").touch()
        (checkout / "utils.py").write_text("# Iter utilities")
        description = self.game / "observations/environment_description.md"
        self.enterContext(patch.multiple(start, ROOT=self.run, CLIENT=self.game / "client",
                                         ITER=checkout, DESCRIPTION=description))

        def initialize(command, *, cwd, encoding):
            self.assertEqual(command, ["python3", str(self.game / "client/client.py"), "start", "alias"])
            self.assertEqual(cwd, self.workspace)
            description.parent.chmod(0o755)
            description.write_text("Description")
            start.CLIENT.chmod(0o755)
            (start.CLIENT / ".client_session.json").write_text(json.dumps({"terminal": terminal}))
            return "step 0\nresult\n"

        self.enterContext(patch.object(start.subprocess, "check_output", side_effect=initialize))
        self.enterContext(patch.object(start.os, "dup2"))
        self.enterContext(patch.object(start.os, "chdir"))
        return self.enterContext(patch.object(start.os, "execv"))

    def test_channel_delivers_initial_task_once_and_logs_messages(self):
        helpers = self.game / "helpers"
        helpers.mkdir()
        (helpers / "task_helper.py").write_text("# Task utilities")
        extra = "  Custom Ω\r\nsecond line  "
        launch = self.prepare(helpers, additional_prompt_text=extra,
                              dynamic_timeout=42.5, http_read_timeout_seconds=120)
        self.assertEqual(launch.environment["DYNAMIC_TIMEOUT"], "42.5")
        self.assertEqual(json.loads((self.game / "client/client_config.json").read_text())[
            "http_read_timeout_seconds"], 120)
        execute = self.setup_start()
        start.main("alias")
        start.os.chdir.assert_called_once_with(self.workspace)
        execute.assert_called_once_with(start.PYTHON, [start.PYTHON, "-u", "iter.py"])
        self.assertTrue((self.workspace / "iter.py").is_file())
        self.assertFalse((self.workspace / ".gitignore").exists())
        self.assertFalse((self.workspace / "iter").exists())
        self.assertEqual((self.workspace / "utils.py").read_text(), "# Iter utilities")
        self.assertEqual((self.workspace / "task_helper.py").read_text(), "# Task utilities")
        self.assertEqual((self.workspace / "prompt.txt").read_text(), "Iter system prompt")
        self.assertFalse((self.workspace / "channels/terminal.py").exists())
        self.assertTrue((self.workspace / "channels/user.py").is_file())
        prompts = prepare.SOURCE / "prompts"
        expected = ((prompts / "main_prompt.md").read_text().strip() + "\n\n" + extra + "\n\n"
                    + (prompts / "continuation_string.txt").read_text().strip()
                    + "\n\nThe initial output of the game client:\nstep 0\nresult\n")
        with patch.object(channel, "RUN", self.run):
            self.assertEqual(channel.receive([]), expected)
            history = [{"role": "user", "content": expected}]
            channel.send("first\nsecond")
            self.assertIsNone(channel.receive(history))
            channel.send("done")
        self.assertEqual([json.loads(line)["content"] for line in (self.run / "messages.jsonl")
                          .read_text().splitlines()], ["first\nsecond", "done"])

    def test_terminal_initialization_never_launches_iter(self):
        self.prepare()
        execute = self.setup_start(terminal=True)
        start.main("alias")
        execute.assert_not_called()

    def test_helper_cannot_replace_iter_module(self):
        helpers = self.game / "helpers"
        helpers.mkdir()
        (helpers / "utils.py").write_text("# Task utilities")
        self.prepare(helpers)
        self.setup_start()
        with self.assertRaisesRegex(FileExistsError, r"conflicts with Iter: utils\.py"):
            start.prepare_workspace()
        self.assertEqual((self.workspace / "utils.py").read_text(), "# Iter utilities")

    def test_client_failure_keeps_diagnostic_and_exit_code(self):
        self.prepare()
        execute = self.setup_start()
        start.subprocess.check_output.side_effect = subprocess.CalledProcessError(
            1, ["client.py"], output="Client storage error\n",
        )
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
            start.main("alias")
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(output.getvalue(), "Client storage error\n")
        execute.assert_not_called()

    def test_cannot_inherit_iter_state_from_initial_files(self):
        self.prepare()
        execute = self.setup_start()
        for name in ("experience.json", "experience.tmp", "loop_state.json", "loop_state.tmp",
                     "transcript.txt", ".transcript_state"):
            with self.subTest(name=name), patch.object(start, "ROOT", self.game / name):
                shutil.copytree(self.run, start.ROOT)
                helpers = start.ROOT / "workspace_init"
                helpers.mkdir()
                (helpers / name).touch()
                with self.assertRaises(FileExistsError) as error:
                    start.main("alias")
                self.assertIn(name, str(error.exception))
        execute.assert_not_called()
