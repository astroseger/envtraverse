from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

import run_controller as controller
from src import account_locks
from src.controller import run_backends as rb
from src.controller import run_funs as rf


class FreeHandBackendTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = rf.RunPaths(root, backend=rb.FREEHAND_CHATGPT)
        self.account = self.paths.accounts_dir / "account01"
        self.account.mkdir(parents=True)
        (self.account / "auth.json").write_text("{}")
        self.settings = {
            "backend": rb.FREEHAND_CHATGPT, "agent": "freehand_agent_v1_08_wstop3",
            "environment": "example", "games": ["counter"], "accounts": ["account01"],
            "agent_parameters": {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
        }

    def parse(self, **changes):
        self.paths.run_config.write_text(yaml.safe_dump({**self.settings, **changes}))
        return controller.parse_run_config(self.paths.run_config, paths=self.paths)

    def test_configuration_selects_account_root_and_backend(self):
        config = self.parse()
        self.assertEqual(config.paths.accounts_dir, self.paths.root / "freehand_chatgpt_accounts")
        self.assertIsInstance(rb.create_backend(config), rb.FreeHandChatGPTBackend)
        self.assertEqual(rb.create_backend(config).slots(10), ["account01"])

    def test_custom_account_root_is_used_in_place(self):
        external = self.paths.root / "existing accounts"
        self.account.parent.rename(external)
        self.paths = replace(self.paths, accounts_root=external)
        config = self.parse()
        arguments = rb.create_backend(config).authentication_args("account01")
        self.assertIn(f"{external / 'account01'}:/home/user/.freehand:rw", arguments)
        self.assertIn("FREEHAND_HOME=/home/user/.freehand", arguments)
        self.assertIn("--init", arguments)
        self.assertNotIn("--privileged", arguments)

    def test_all_harness_families_must_match(self):
        for backend in rb.BACKENDS:
            if backend != rb.FREEHAND_CHATGPT:
                with self.subTest(backend=backend), self.assertRaisesRegex(RuntimeError, "incompatible"):
                    self.parse(backend=backend)
        for agent in ("agent_v1_08_wstop3", "opencode_agent_v1_08_wstop3"):
            with self.subTest(agent=agent), self.assertRaisesRegex(RuntimeError, "incompatible"):
                self.parse(agent=agent)

    def test_model_and_effort_are_validated_before_building(self):
        for model in (None, "", "openai/model", "model#high", "model name", "--help"):
            with self.subTest(model=model), self.assertRaisesRegex(RuntimeError, "model"):
                self.parse(agent_parameters={"model": model, "reasoning_effort": "high"})
        for effort in (None, "", "ultra", [], {}):
            with self.subTest(effort=effort), self.assertRaisesRegex(RuntimeError, "reasoning_effort"):
                self.parse(agent_parameters={"model": "test-model", "reasoning_effort": effort})

    def test_account_auth_file_must_exist_without_symlink(self):
        auth = self.account / "auth.json"
        auth.unlink()
        with self.assertRaisesRegex(RuntimeError, "auth.json"):
            self.parse()
        target = self.paths.root / "credentials"
        target.write_text("{}")
        auth.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "auth.json"):
            self.parse()

    def test_parallel_games_option_remains_api_only(self):
        with self.assertRaisesRegex(RuntimeError, "only valid"):
            self.parse(max_parallel_games=1)

    def test_check_and_cleanup_share_lock_and_built_image(self):
        config = self.parse()
        backend = rb.create_backend(config)
        with patch.object(rb, "ensure_account_not_in_use"), \
             patch.object(rb, "run_reserved_live_command") as check, \
             patch.object(rb, "run_reserved_command") as clean:
            with backend.reserve():
                fd = backend.account_locks["account01"]
                with self.assertRaises(account_locks.AccountLockError):
                    with account_locks.account_lock(self.account, kind="freehand"):
                        self.fail("FreeHand account was unlocked")
                backend.preflight("test-agent:run")
                backend.prepare_game("account01", "alias", "counter", "container", "test-agent:run")
                check.assert_called_once_with([
                    "bash", str(rb.CHECK_FREEHAND_ACCOUNT_SCRIPT), str(self.account),
                    "--lock-fd", str(fd), "--image", "test-agent:run",
                    "--model", "gpt-6.1-sol", "--effort", "high",
                ], fd)
                clean.assert_called_once_with([
                    "bash", str(rb.CLEAN_FREEHAND_ACCOUNT_SCRIPT), str(self.account),
                    "--lock-fd", str(fd), "--image", "test-agent:run",
                ], fd)
                self.assertGreaterEqual(os.fstat(fd).st_size, 0)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_finalization_leaves_native_files_unchanged_for_analysis(self):
        config = self.parse()
        run_dir = config.paths.run_dir / "alias" / "run"
        sessions = run_dir / "freehand_sessions"
        meta = sessions / "session1" / ".state" / "meta.json"
        meta.parent.mkdir(parents=True)
        # An interrupted native write must not turn container finalization into
        # an analysis failure. Analysis reads these files separately, even while
        # a run is still active.
        meta.write_text('{"model_calls": 1, "input_tokens":')
        journal = sessions / "session1" / "log" / "journal.jsonl"
        journal.parent.mkdir()
        journal.write_text('{"event":"model_call","input_tokens":100}\n{"event":')
        before = {path.relative_to(run_dir): path.read_bytes()
                  for path in run_dir.rglob("*") if path.is_file()}
        backend = rb.create_backend(config)
        game = SimpleNamespace(alias="alias", game="counter")
        backend.finalize_game("account01", game, "test-agent:run")
        after = {path.relative_to(run_dir): path.read_bytes()
                 for path in run_dir.rglob("*") if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual((self.account / "auth.json").read_text(), "{}")
        self.assertTrue(meta.exists())

    def test_finalization_before_preparation_does_not_create_results(self):
        config = self.parse()
        rb.create_backend(config).finalize_game(
            "account01", SimpleNamespace(alias="alias", game="counter"), "test-agent:run")
        self.assertFalse(config.paths.run_dir.exists())

    def test_prepared_native_session_mounts_are_kept_outside_reusable_account(self):
        config = self.parse()
        game_dir = config.paths.run_dir / "alias"
        game_dir.mkdir(parents=True)
        preparation = rf.prepare_agent_run(
            config.agent, game_dir, "http://server:8000", "alias", config.agent_parameters)
        mounts = {mount.target: mount.source for mount in preparation.mounts}
        self.assertEqual(mounts["/home/user/.freehand/sessions"], game_dir / "run/freehand_sessions")
        self.assertEqual(mounts["/home/user/.freehand/trace"], game_dir / "run/freehand_trace")
        backend = rb.create_backend(config)
        command = controller.docker_agent_command(
            "account01", "agent", "network", "server", "proxy", preparation,
            agent_image="test-agent:run", backend=backend)
        self.assertIn(f"{self.account}:/home/user/.freehand:rw", command)
        for target, source in mounts.items():
            self.assertIn(f"{source}:{target}:rw", command)


if __name__ == "__main__":
    unittest.main()
