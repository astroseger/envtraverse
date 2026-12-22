"""Iter controller defaults, credential isolation, and shared account reservations."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

import run_controller as controller
from iter_chatgpt_accounts import account_tools
from src import account_locks
from src.controller import run_backends as rb
from src.controller import run_funs as rf


class IterBackendTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = rf.RunPaths(self.root)
        self.account = self.root / "iter_chatgpt_accounts" / "account01"
        self.account.mkdir(parents=True)
        (self.account / "default.json").write_text("synthetic-token")
        (self.account / "host-id").touch()
        self.settings = {
            "backend": "iter_chatgpt_accounts", "agent": "iter_agent_native_v1",
            "environment": "example", "games": ["counter"], "accounts": ["account01"],
            "agent_parameters": {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
        }

    def parse(self, **changes):
        self.paths.run_config.write_text(yaml.safe_dump({**self.settings, **changes}))
        return controller.parse_run_config(self.paths.run_config, paths=self.paths)

    def test_native_timer_defaults_allow_independent_overrides_and_explicit_null(self):
        for settings, expected in (
            ({}, (7200, 10)),
            ({"server_terminal_grace_seconds": 3.5}, (7200, 3.5)),
            ({"server_inactivity_timeout_seconds": None}, (None, 10)),
            ({"server_inactivity_timeout_seconds": 30, "server_terminal_grace_seconds": None}, (30, None)),
        ):
            with self.subTest(settings=settings):
                config = self.parse(**settings)
                self.assertEqual(
                    (config.server_inactivity_timeout_seconds, config.server_terminal_grace_seconds), expected)
        (self.root / "codex_accounts/account01").mkdir(parents=True)
        regular = self.parse(backend=rb.CODEX_CHATGPT, agent="agent_v1")
        self.assertIsNone(regular.server_terminal_grace_seconds)
        self.assertIsNone(regular.server_inactivity_timeout_seconds)

    def test_backend_rejects_mismatched_harnesses_and_invalid_settings(self):
        for backend in rb.BACKENDS - {rb.ITER_CHATGPT}:
            with self.subTest(backend=backend), self.assertRaisesRegex(RuntimeError, "incompatible"):
                self.parse(backend=backend)
        for agent in ("agent_v1", "opencode_agent_v1", "freehand_agent_v1"):
            with self.subTest(agent=agent), self.assertRaisesRegex(RuntimeError, "incompatible"):
                self.parse(agent=agent)
        for key, invalid in (("model", "openai/model"), ("model", "-h"), ("model", None),
                             ("reasoning_effort", "ultra"), ("reasoning_effort", [])):
            with self.subTest(value=invalid), self.assertRaisesRegex(RuntimeError, key):
                self.parse(agent_parameters={**self.settings["agent_parameters"], key: invalid})

    def test_mount_only_one_profile_under_explicit_accounts_root(self):
        external = self.root / "my accounts"
        self.account.parent.rename(external)
        self.paths = replace(self.paths, accounts_root=external)
        backend = rb.create_backend(self.parse())
        agent = rf.prepare_agent_run(backend.config.agent, self.root / "game", "http://server:8879",
                                     "alias", backend.config.agent_parameters)
        command = controller.docker_agent_command(
            "account01", "agent", "network", "server", "proxy", agent,
            agent_image="test-agent:run", backend=backend)
        self.assertIn("--init", command)
        self.assertIn(f"type=bind,source={external}/account01,target=/home/user/.config/iter", command)
        self.assertIn("ITER_CHATGPT_HOME=/home/user/.config/iter", command)
        self.assertIn("ITER_CHATGPT_PROFILE=default", command)
        self.assertIn("LLM_BACKEND=chatgpt", command)
        self.assertFalse(any(arg.startswith("LLM_PROVIDER=") for arg in command))
        self.assertIn("TOOL_CHOICE=required", command)
        self.assertNotIn("synthetic-token", " ".join(command))
        self.assertNotIn("OPENAI_API_KEY", " ".join(command))

    def test_preflight_uses_game_image_and_account_reservation(self):
        backend = rb.create_backend(self.parse())
        self.assertIsInstance(backend, rb.IterChatGPTBackend)
        self.assertEqual(backend.slots(4), ["account01"])
        self.assertEqual(backend.config.paths.accounts_dir, self.account.parent)
        with patch.object(rb, "ensure_account_not_in_use") as check_busy, \
             patch.object(rb, "run_reserved_live_command") as run:
            with backend.reserve():
                check_busy.assert_called_once_with(self.account)
                fd = backend.account_locks["account01"]
                with self.assertRaises(account_locks.AccountLockError):
                    with account_locks.account_lock(self.account, kind="iter"):
                        self.fail("credential directory was unlocked")
                backend.preflight("test-agent:run")
                run.assert_called_once_with([
                    "bash", str(rb.CHECK_ITER_ACCOUNT_SCRIPT), str(self.account),
                    "--lock-fd", str(fd), "--image", "test-agent:run",
                    "--model", "gpt-6.1-sol", "--effort", "high",
                ], fd)
                backend.prepare_game("account01", "alias", "counter", "container", "test-agent:run")
                self.assertEqual((self.account / "default.json").read_text(), "synthetic-token")
                (self.account / "unexpected").touch()
                with self.assertRaisesRegex(RuntimeError, "dedicated"):
                    backend.prepare_game("account01", "next", "counter", "container", "test-agent:run")
                self.assertTrue((self.account / "unexpected").exists())
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_missing_credentials_extra_profiles_and_symlinks_are_rejected(self):
        second = self.account / "other.json"
        second.touch()
        with self.assertRaisesRegex(RuntimeError, "dedicated"):
            self.parse()
        second.unlink()
        for name in (*account_tools.CREDENTIAL_FILES, *account_tools.LOCK_FILES):
            path = self.account / name
            if path.exists():
                path.unlink()
                with self.subTest(missing=name), self.assertRaisesRegex(RuntimeError, name):
                    self.parse()
            path.symlink_to(self.root / "elsewhere")
            with self.subTest(symlink=name), self.assertRaisesRegex(RuntimeError, name):
                self.parse()
            path.unlink()
            path.touch()
