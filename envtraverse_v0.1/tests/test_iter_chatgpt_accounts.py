"""Portable Iter scripts, noninteractive checks, and synthetic credential rotation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from iter_chatgpt_accounts import account_tools as tools
from src.account_locks import account_lock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "iter_chatgpt_accounts"
DOCKER = r'''#!/usr/bin/env python3
import csv, json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
with open("commands", "a") as log:
    log.write(json.dumps(args) + "\n")
if args[0] == "run":
    mount = next(csv.reader([args[args.index("--mount") + 1]]))
    kind, source, target = mount
    assert kind == "type=bind" and target == "target=/home/user/.config/iter"
    assert "ITER_CHATGPT_HOME=/home/user/.config/iter" in args and "ITER_CHATGPT_PROFILE=default" in args
    directory = Path(source.split("=", 1)[1])
    profile = directory / "default.json"
    if "login" in args:
        profile.write_text("synthetic-secret")
        (directory / "host-id").touch()
    else:
        assert profile.read_text() == "synthetic-secret"
        if os.environ.get("TEST_DELAY"):
            time.sleep(5)
        if os.environ.get("TEST_CHECK_ERROR"):
            print("ITER_CHECK_ERROR", os.environ["TEST_CHECK_ERROR"])
            print("synthetic-secret", file=sys.stderr)
            sys.exit(1)
        if os.environ.get("TEST_FAILURE"):
            print("HTTP 429 synthetic-secret", file=sys.stderr)
            sys.exit(1)
        print(os.environ.get("TEST_RESPONSE", "PING"))
elif args[0] not in ("ps", "rm"):
    raise AssertionError(args)
'''


class IterAccountsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.account = self.root / "account, with spaces"
        self.scripts = self.root / "standalone"
        self.scripts.mkdir()
        for name in ("check_account.sh", "prepare_account.sh", "account_tools.py", "account_locks.py"):
            shutil.copyfile(SCRIPTS / name, self.scripts / name)
        docker = self.root / "docker"
        docker.write_text(DOCKER)
        docker.chmod(0o755)

    def call(self, operation, *args, pass_fds=(), **env):
        result = subprocess.run(
            ["bash", str(self.scripts / f"{operation}_account.sh"), str(self.account),
             "--image", "pinned", *args],
            cwd=self.root, env={"PATH": f"{self.root}:{os.environ['PATH']}", "OPENAI_API_KEY": "test-key", **env},
            text=True, capture_output=True, timeout=10, pass_fds=pass_fds)
        self.assertNotIn("synthetic-secret", result.stdout + result.stderr)
        return result

    def commands(self):
        return [json.loads(line) for line in (self.root / "commands").read_text().splitlines()]

    def test_account_and_agent_images_pin_the_same_commit(self):
        def pin(dockerfile):
            contents = dockerfile.read_text()
            self.assertIn("--branch chatgpt-subscription-pr https://github.com/astroseger/iter.git", contents)
            return re.search(r"ARG ITER_COMMIT=([a-f0-9]{40})", contents)[1]
        self.assertEqual(pin(SCRIPTS / "Dockerfile"), pin(ROOT / "src/agents/iter_agent_native_v1/Dockerfile"))

    def test_login_and_live_check_with_borrowed_lock(self):
        result = self.call("prepare", "--port", "1544")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.account.stat().st_mode & 0o777, 0o700)
        command = self.commands()[-1]
        self.assertEqual(command[-6:], [tools.ITER_PYTHON, "/opt/iter/chatgpt_cli.py", "login", "--no-browser", "--port", "1544"])
        self.assertIn("host", command)
        self.assertNotEqual(self.call("prepare").returncode, 0)
        self.assertEqual(self.call("prepare", "--resume").returncode, 0)
        with account_lock(self.account, kind="iter") as fd:
            self.assertIn("in use", self.call("check").stderr)
            result = self.call("check", "--lock-fd", str(fd), "--model", "gpt-test", "--effort", "minimal",
                               pass_fds=(fd,))
            self.assertEqual(result.returncode, 0, result.stderr)
            command = self.commands()[-1]
            self.assertNotIn("host", command)
            self.assertNotIn("test-key", " ".join(command))
            self.assertNotIn("OPENAI_API_KEY", " ".join(command))
            self.assertEqual(command[-6:], ["pinned", tools.ITER_PYTHON, "-c", tools.LIVE_CHECK, "gpt-test", "minimal"])

    def test_check_shows_iter_error_without_other_container_output(self):
        self.assertEqual(self.call("prepare").returncode, 0)
        reason = ("ChatGPT request failed (subscription_sharing_usage_limit_exceeded). "
                  "Check your ChatGPT usage at https://chatgpt.com/settings/usage.")
        result = self.call("check", TEST_CHECK_ERROR=reason)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn(reason, result.stderr)
        self.assertNotIn("Check the account grant", result.stderr)

    def test_unexpected_responses_timeout_and_errors_fail_safely(self):
        self.assertEqual(self.call("prepare").returncode, 0)
        self.assertNotEqual(self.call("check", TEST_RESPONSE="synthetic-secret").returncode, 0)
        self.assertNotEqual(self.call("check", TEST_CHECK_ERROR="bad output\nsynthetic-secret").returncode, 0)
        result = self.call("check", TEST_FAILURE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HTTP 429", result.stderr)
        self.assertEqual(self.call("check", "--timeout", "0.2", TEST_DELAY="1").returncode, 124)
        launched, stopped = self.commands()[-2:]
        self.assertEqual(stopped, ["rm", "--force", launched[launched.index("--name") + 1]])

    @unittest.skipUnless(os.getenv("ITER_ACCOUNTS_TEST_IMAGE"), "set ITER_ACCOUNTS_TEST_IMAGE for offline Docker test")
    def test_login_cli_in_docker(self):
        result = subprocess.run([
            "docker", "run", "--rm", "--pull=never", "--network", "none",
            os.environ["ITER_ACCOUNTS_TEST_IMAGE"], tools.ITER_PYTHON, "/opt/iter/chatgpt_cli.py", "login", "--help",
        ], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--no-browser", result.stdout)
        self.assertIn("--port", result.stdout)

    @unittest.skipUnless(os.getenv("ITER_ACCOUNTS_TEST_IMAGE"), "set ITER_ACCOUNTS_TEST_IMAGE for offline Docker test")
    def test_native_token_rotation_and_ping_in_docker(self):
        self.account.mkdir()
        profile = self.account / "default.json"
        profile.write_text(json.dumps({"client_id": "synthetic-client", "session": {
            "access_token": "expired", "refresh_token": "old-refresh", "expires_at": 0,
            "scope": "chatgpt.tokens.use.direct"}}))
        original_inode = profile.stat().st_ino
        # Keep native profile/SDK conversion. Replace the token exchange and HTTP transport only.
        simulate = """import json, sys, httpx
from types import SimpleNamespace
sys.path.insert(0, '/opt/iter')
import chatgpt_auth, chatgpt_provider
def exchange(client_id, grant_type, refresh_token):
    assert (client_id, grant_type, refresh_token) == ('synthetic-client', 'refresh_token', 'old-refresh')
    return {'access_token': 'fresh', 'refresh_token': 'new-refresh', 'expires_in': 3600}
chatgpt_auth._tokens = exchange

def receive(request):
    assert request.headers['authorization'] == 'Bearer fresh'
    body = json.loads(request.content)
    assert body['model'] == 'gpt-test' and body['reasoning']['effort'] == 'high'
    assert body['tools'] == [] and body['store'] is False
    event = {'type': 'response.completed', 'response': {'id': 'resp_test', 'model': 'gpt-test',
        'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'PING'}]}]}}
    return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                          content='data: ' + json.dumps(event) + '\\n\\n')
client = httpx.Client(transport=httpx.MockTransport(receive))
chatgpt_provider.httpx = SimpleNamespace(Client=lambda **kwargs: client, HTTPError=httpx.HTTPError)
"""
        result = subprocess.run([
            "docker", "run", "--rm", "--pull=never", "--network", "none", *tools.account_args(self.account),
            os.environ["ITER_ACCOUNTS_TEST_IMAGE"], tools.ITER_PYTHON, "-c", simulate + tools.LIVE_CHECK,
            "gpt-test", "high",
        ], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "PING")
        self.assertNotEqual(original_inode, profile.stat().st_ino)
        self.assertEqual(json.loads(profile.read_text())["session"]["refresh_token"], "new-refresh")
        self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
