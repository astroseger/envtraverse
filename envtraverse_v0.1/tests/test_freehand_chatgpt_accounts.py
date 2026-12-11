"""Account lifecycle regression tests using only synthetic credentials and Docker stubs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from freehand_chatgpt_accounts import account_tools as accounts
from src.account_locks import account_lock

SCRIPTS = ROOT / "freehand_chatgpt_accounts"
SOURCE_FILES = ("Dockerfile", "build_docker.sh", "account_tools.py", "account_locks.py",
                "prepare_account.sh", "check_account.sh", "clean_account.sh")
AUTH = {"active": "synthetic", "accounts": {"synthetic": {
    "refresh_token": "test-refresh-secret", "access_token": "test-access-secret",
    "client_id": "test-client", "plan_usage": True, "expires_at": 0}},
    "api_keys": {"OPENAI_API_KEY": "test-saved-api-key"}}
VERSION = "0.1.5"
IMAGE = f"freehand-chatgpt-accounts:{VERSION}-uid{os.getuid()}-gid{os.getgid()}"

DOCKER_STUB = r'''#!/usr/bin/env python3
import csv, json, os, sys, time
from pathlib import Path
root = Path(os.environ['TEST_ROOT'])
args = sys.argv[1:]
with (root / 'docker.log').open('a') as log:
    log.write(json.dumps(args) + '\n')
if args[0] == 'ps':
    if os.environ.get('BUSY_MOUNT'): print('orphan')
    if os.environ.get('FAIL_STOP') and '--format' in args:
        print((root / 'active-name').read_text())
elif args[0] == 'inspect':
    print(json.dumps({'id': 'orphan', 'name': '/orphan-freehand', 'state': 'running',
                      'mounts': [{'Type': 'bind', 'Source': os.environ['BUSY_MOUNT']}]}))
elif args[0] == 'image':
    if os.environ.get('FAIL_QUERY'): sys.exit(23)
    if (root / 'image').exists(): print('test-image-id')
elif args[0] == 'build':
    (root / 'build-context').write_text(sys.stdin.read())
    print('Build progress on stdout')
    if os.environ.get('FAIL_BUILD'): sys.exit(17)
    (root / 'image').touch()
elif args[0] == 'rm':
    if os.environ.get('FAIL_STOP'): sys.exit(9)
elif args[0] == 'run':
    (root / 'active-name').write_text(args[args.index('--name') + 1])
    mount = dict(field.split('=', 1) for field in next(csv.reader([args[args.index('--mount') + 1]])))
    assert mount['target'] == '/home/user/.freehand'
    assert 'readonly' not in mount
    account = Path(mount['source'])
    command = args[args.index('freehand-account') + 1:]
    if command[:2] == ['freehand', 'login']:
        (account / 'auth.json').write_bytes((root / 'fixture.json').read_bytes())
        (account / 'host_id').write_text('urn:uuid:synthetic-host\n')
        (account / 'auth.lock').touch()
        if os.environ.get('FAIL_LOGIN'): sys.exit(18)
        print('Login complete')
    else:
        assert command[0] == '/opt/freehand/bin/python'
        assert command[1] == '-c'
        settings = json.loads(command[3])
        assert settings['auth'] == 'chatgpt'
        assert settings['provider'] == 'openai-responses'
        assert settings['api_base'] == 'https://api.openai.com/v1'
        assert settings['hooks'] == {} and settings['mcp_servers'] == {}
        if os.environ.get('DELAY_LIVE'): time.sleep(5)
        data = json.loads((account / 'auth.json').read_text())
        data['accounts']['synthetic']['access_token'] = 'test-refreshed-access'
        (account / 'auth.json').write_text(json.dumps(data))
        if os.environ.get('FAIL_LIVE'):
            print('test-refresh-secret', file=sys.stderr)
            sys.exit(21)
        print(os.environ.get('LIVE_EVENTS', '{"type":"result","status":"done","summary":"PING"}'))
else:
    raise AssertionError(args)
'''

SHELL = '''flock() {
    exec 9>>"$TEST_ROOT/build.lock"
    command flock "$@"
}
export -f flock
exec bash "$@"
'''


class FreeHandAccountsTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scripts = self.directory / "portable freehand tools"
        self.scripts.mkdir()
        for name in SOURCE_FILES:
            shutil.copyfile(SCRIPTS / name, self.scripts / name)
        self.account = self.directory / "account with spaces,comma"
        self.account.mkdir(mode=0o700)
        self.auth = self.account / "auth.json"
        self.auth.write_text(json.dumps(AUTH))
        (self.account / "host_id").write_text("urn:uuid:synthetic-host\n")
        (self.account / "auth.lock").touch()
        (self.account / "config.json").write_text('{"hooks":{"post_turn":["private command"]}}')
        (self.account / "sessions").mkdir()
        (self.account / "sessions/old-session").write_text("old")
        (self.directory / "fixture.json").write_text(json.dumps(AUTH))
        (self.directory / "image").touch()
        binary_dir = self.directory / "bin"
        binary_dir.mkdir()
        (binary_dir / "docker").write_text(DOCKER_STUB)
        (binary_dir / "docker").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{binary_dir}:{os.environ['PATH']}", TEST_ROOT=str(self.directory),
                        OPENAI_API_KEY="test-host-api-key")
        for name in ("FREEHAND_MODEL", "PYTHONPATH", "PYTHONHOME"):
            self.env.pop(name, None)

    def run_script(self, script, *args, pass_fds=(), **environment):
        result = subprocess.run(["bash", "-c", SHELL, "freehand-test", str(self.scripts / script), *map(str, args)],
                                cwd=self.directory, env=dict(self.env, **environment), capture_output=True,
                                text=True, timeout=15, pass_fds=pass_fds)
        for secret in ("test-refresh-secret", "test-access-secret", "test-saved-api-key", "test-host-api-key"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        return result

    def commands(self):
        path = self.directory / "docker.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_builder_pin_empty_context_and_reuse(self):
        result = self.run_script("build_docker.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, IMAGE + "\n")
        self.assertIn("Build progress", result.stderr)
        build = self.commands()[0]
        self.assertEqual(build[-1], "-")
        self.assertIn("FREEHAND_VERSION=" + VERSION, build)
        self.assertIn(f"USER_ID={os.getuid()}", build)
        self.assertEqual((self.directory / "build-context").read_text(), (SCRIPTS / "Dockerfile").read_text())
        dockerfile = (SCRIPTS / "Dockerfile").read_text()
        self.assertIn("ARG FREEHAND_VERSION=" + VERSION, dockerfile)
        self.assertIn('/opt/freehand/bin/pip install --no-cache-dir "freehand-ai==${FREEHAND_VERSION}"', dockerfile)
        self.assertNotIn("git+https://", dockerfile)
        result = self.run_script("build_docker.sh", "--if-missing")
        self.assertEqual(result.stdout, IMAGE + "\n")
        self.assertEqual(sum(cmd[0] == "build" for cmd in self.commands()), 1)

    def test_build_and_query_errors_do_not_create_account(self):
        (self.directory / "image").unlink()
        for env, code in (({"FAIL_BUILD": "1"}, 17), ({"FAIL_QUERY": "1"}, 23)):
            result = self.run_script("prepare_account.sh", self.directory / "new", **env)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertFalse((self.directory / "new").exists())

    def test_native_login_in_place_resume_and_callback_port(self):
        account = self.directory / "new"
        result = self.run_script("prepare_account.sh", account, "--image", "existing", "--port", "1544", FAIL_LOGIN="1")
        self.assertEqual(result.returncode, 18)
        self.assertTrue(account.exists())
        self.assertNotEqual(self.run_script("prepare_account.sh", account).returncode, 0)
        result = self.run_script("prepare_account.sh", account, "--resume", "--port", "1544")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(account.stat().st_mode & 0o777, 0o700)
        launch = next(cmd for cmd in self.commands() if cmd[0] == "run")
        self.assertIn("host", launch)
        self.assertIn("--no-browser", launch)
        self.assertIn("1544", launch)
        self.assertIn("chatgpt", launch)

    def test_check_preserves_configuration_and_refreshes_original(self):
        original_config = (self.account / "config.json").read_bytes()
        result = self.run_script("check_account.sh", self.account, "--image", "experiment-image",
                                 "--model", "gpt-6-astra", "--effort", "xhigh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.auth.read_text())["accounts"]["synthetic"]["access_token"], "test-refreshed-access")
        self.assertEqual((self.account / "config.json").read_bytes(), original_config)
        launch = next(cmd for cmd in self.commands() if cmd[0] == "run")
        self.assertIn("experiment-image", launch)
        self.assertNotIn("OPENAI_API_KEY", launch)
        self.assertIn(f"FREEHAND_HOME={accounts.DATA_PATH}", launch)
        self.assertFalse(any(cmd[0] in {"image", "build"} for cmd in self.commands()))

    def test_check_rejects_api_key_missing_grant_and_host_identity(self):
        fixtures = ({"api_keys": {"OPENAI_API_KEY": "test-saved-api-key"}},
                    {"active": "synthetic", "accounts": {"synthetic": {"plan_usage": False}}})
        for fixture in fixtures:
            self.auth.write_text(json.dumps(fixture))
            result = self.run_script("check_account.sh", self.account)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("native FreeHand ChatGPT", result.stderr)
        self.assertFalse(any(cmd[0] == "run" for cmd in self.commands()))
        self.auth.write_text(json.dumps(AUTH))
        (self.account / "host_id").unlink()
        self.assertNotEqual(self.run_script("check_account.sh", self.account).returncode, 0)

    def test_check_rejects_failure_malformed_and_nonping_without_echoing_output(self):
        for env in ({"FAIL_LIVE": "1"}, {"LIVE_EVENTS": "test-refresh-secret"},
                    {"LIVE_EVENTS": '{"type":"result","status":"error","summary":"PING"}'},
                    {"LIVE_EVENTS": '{"type":"result","status":"done","summary":"test-refresh-secret"}'}):
            with self.subTest(env=tuple(env)):
                self.assertNotEqual(self.run_script("check_account.sh", self.account, **env).returncode, 0)

    def test_cleanup_preserves_credential_bytes_and_inodes_without_docker_run(self):
        preserved = {name: ((self.account / name).read_bytes(), (self.account / name).stat().st_ino)
                     for name in accounts.PRESERVED}
        directory_inode = self.account.stat().st_ino
        external = self.directory / "external"
        external.write_text("keep")
        (self.account / "linked-data").symlink_to(external)
        result = self.run_script("clean_account.sh", self.account, "--image", "existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.account.stat().st_ino, directory_inode)
        self.assertEqual({p.name for p in self.account.iterdir()},
                         accounts.PRESERVED | {"config.json", *accounts.RUNTIME_DIRECTORIES})
        for name, (data, inode) in preserved.items():
            self.assertEqual((self.account / name).read_bytes(), data)
            self.assertEqual((self.account / name).stat().st_ino, inode)
        self.assertEqual(external.read_text(), "keep")
        self.assertEqual(json.loads((self.account / "config.json").read_text()), accounts.SAFE_SETTINGS)
        self.assertEqual((self.account / "config.json").stat().st_mode & 0o777, 0o600)
        for name in accounts.RUNTIME_DIRECTORIES:
            directory = self.account / name
            self.assertEqual(directory.stat().st_uid, os.getuid())
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(directory.iterdir()), [])
        self.assertEqual([cmd[0] for cmd in self.commands()], ["ps"])

    def test_runtime_directory_repair_preserves_nonempty_inaccessible_history(self):
        original = (self.account / "sessions/old-session").read_bytes()
        with patch.object(accounts.os, "getuid", return_value=-1), patch.object(accounts.os, "access", return_value=False):
            with self.assertRaisesRegex(accounts.AccountError, "existing data was retained"):
                accounts.ensure_runtime_directories(self.account)
        self.assertEqual((self.account / "sessions/old-session").read_bytes(), original)

    def test_runtime_directory_repair_rejects_symlink_without_touching_target(self):
        external = self.directory / "external-runtime"
        external.mkdir()
        (self.account / "trace").symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(accounts.AccountError, "regular directory"):
            accounts.ensure_runtime_directories(self.account)
        self.assertTrue((self.account / "trace").is_symlink())
        self.assertTrue(external.is_dir())

    def test_cleanup_refuses_symlink_credential_and_retains_history(self):
        self.auth.unlink()
        self.auth.symlink_to(self.directory / "fixture.json")
        result = self.run_script("clean_account.sh", self.account)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.account / "sessions/old-session").exists())

    def test_shared_lock_inheritance_and_orphan_guard(self):
        with account_lock(self.account, kind="freehand") as fd:
            result = self.run_script("clean_account.sh", self.account)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Account is in use", result.stderr)
            result = self.run_script("clean_account.sh", self.account, "--lock-fd", fd, pass_fds=(fd,))
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_script("check_account.sh", self.account, BUSY_MOUNT=str(self.auth))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("orphan-freehand", result.stderr)

    def test_timeout_stops_container_and_reports_failed_stop(self):
        result = self.run_script("check_account.sh", self.account, "--timeout", "0.1", DELAY_LIVE="1")
        self.assertEqual(result.returncode, 124, result.stderr)
        self.assertTrue(any(cmd[:2] == ["rm", "--force"] for cmd in self.commands()))
        result = self.run_script("check_account.sh", self.account, "--timeout", "0.1", DELAY_LIVE="1", FAIL_STOP="1")
        self.assertIn("could not stop container", result.stderr)


@unittest.skipUnless(os.environ.get("FREEHAND_ACCOUNTS_DOCKER_TESTS") == "1",
                     "set FREEHAND_ACCOUNTS_DOCKER_TESTS=1 for the offline native refresh test")
class FreeHandNativeRefreshTest(unittest.TestCase):
    @unittest.skipIf(os.getuid() == 0, "requires an unprivileged host UID to reproduce Docker's root-owned mount targets")
    def test_nested_mount_lifecycle_preserves_writable_account_state_and_repairs_legacy_targets(self):
        image = os.environ.get("FREEHAND_ACCOUNTS_TEST_IMAGE") or accounts.build_image()
        with tempfile.TemporaryDirectory(prefix="freehand-mount-lifecycle-") as temporary:
            root = Path(temporary)
            for precreate in (False, True):
                with self.subTest(precreate=precreate):
                    account = root / f"account-{precreate}"
                    account.mkdir(mode=0o700)
                    (account / "auth.json").write_text(json.dumps(AUTH))
                    (account / "host_id").write_text("urn:uuid:synthetic-host\n")
                    (account / "auth.lock").touch()
                    original_auth = (account / "auth.json").read_bytes()
                    nested = []
                    for name in accounts.RUNTIME_DIRECTORIES:
                        output = root / f"output-{precreate}-{name}"
                        output.mkdir(mode=0o700)
                        nested.extend(["--mount", f"type=bind,source={output},target={accounts.DATA_PATH}/{name}"])
                    if precreate:
                        with account_lock(account, kind="freehand"):
                            accounts.clean(account)
                    # Docker creates absent target directories in the account
                    # bind as root before attaching the per-game output mounts.
                    result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--pull=never",
                                             "--mount", accounts.bind_mount(account), *nested, image,
                                             "/opt/freehand/bin/python", "-c",
                                             "from pathlib import Path; Path('/home/user/.freehand/sessions/game').write_text('ok')"],
                                            capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    for name in accounts.RUNTIME_DIRECTORIES:
                        directory = account / name
                        self.assertEqual(directory.stat().st_uid, os.getuid() if precreate else 0)
                        self.assertEqual(os.access(directory, os.W_OK), precreate)
                    # This is the standalone-check path after the game has exited.
                    with account_lock(account, kind="freehand"):
                        accounts.ensure_runtime_directories(account)
                    for name in accounts.RUNTIME_DIRECTORIES:
                        self.assertEqual((account / name).stat().st_uid, os.getuid())
                        self.assertTrue(os.access(account / name, os.W_OK))
                    code = """from pathlib import Path
from freehand import session
d = session.create(Path.cwd(), interactive=False, overrides={'auth': 'chatgpt', 'provider': 'openai-responses'})
assert d.parent == Path('/home/user/.freehand/sessions')
print('standalone-session-ok')
"""
                    result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--pull=never",
                                             "--mount", accounts.bind_mount(account), "-e", f"FREEHAND_HOME={accounts.DATA_PATH}",
                                             image, "/opt/freehand/bin/python", "-c", code],
                                            capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "standalone-session-ok")
                    self.assertEqual((account / "auth.json").read_bytes(), original_auth)

    def test_live_code_uses_native_headless_chatgpt_and_isolates_saved_settings(self):
        image = os.environ.get("FREEHAND_ACCOUNTS_TEST_IMAGE") or accounts.build_image()
        with tempfile.TemporaryDirectory(prefix="freehand-synthetic-check-") as temporary:
            account = Path(temporary)
            (account / "auth.json").write_text(json.dumps(AUTH))
            (account / "host_id").write_text("urn:uuid:synthetic-host\n")
            config = account / "config.json"
            config.write_text(json.dumps({"auth": "api_key", "provider": "anthropic",
                                          "api_base": "https://invalid.example",
                                          "hooks": {"post_turn": ["touch /home/user/.freehand/unwanted"]}}))
            original = config.read_bytes()
            prefix = """from freehand.runtime import auth, agent
auth.post_form = lambda *args, **kwargs: {
    'access_token': 'synthetic-access', 'refresh_token': 'synthetic-refresh',
    'expires_in': 3600, 'scope': auth.PLAN_SCOPE}
def send(self, token, kind):
    assert kind == 'chatgpt' and token == 'synthetic-access'
    assert self.cfg['api_base'] == 'https://api.openai.com/v1'
    return {'status': 'completed', 'model': self.cfg['model'],
            'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
                        'content': [{'type': 'output_text', 'text': 'PING'}]}],
            'usage': {'input_tokens': 10, 'output_tokens': 1}}
agent.Agent._send_request = send
"""
            command = accounts.live_command("gpt-6.1-sol")
            command[2] = prefix + command[2]
            result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--pull=never",
                                     "--mount", accounts.bind_mount(account), "-e", f"FREEHAND_HOME={accounts.DATA_PATH}",
                                     image, *command], capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            accounts.validate_ping(result.stdout)
            self.assertEqual(config.read_bytes(), original)
            self.assertFalse((account / "unwanted").exists())
            metas = list((account / "sessions").glob("*/.state/meta.json"))
            self.assertEqual(len(metas), 1)
            self.assertEqual(json.loads(metas[0].read_text())["auth"], "chatgpt")

    def test_native_atomic_refresh_updates_original_bind_without_copying_credentials(self):
        image = os.environ.get("FREEHAND_ACCOUNTS_TEST_IMAGE") or accounts.build_image()
        with tempfile.TemporaryDirectory(prefix="freehand-synthetic-account-") as temporary:
            account = Path(temporary)
            auth_file = account / "auth.json"
            auth_file.write_text(json.dumps(AUTH))
            host_id = account / "host_id"
            host_id.write_text("urn:uuid:synthetic-host\n")
            lock = account / "auth.lock"
            lock.touch()
            original_inode = auth_file.stat().st_ino
            host_bytes = host_id.read_bytes()
            lock_inode = lock.stat().st_ino
            code = """import sys
from freehand.runtime import auth
store = auth.Store()
step = int(sys.argv[1])
def refresh(url, fields, **kwargs):
    assert fields['refresh_token'] == ('test-refresh-secret' if step == 1 else 'synthetic-rotated-refresh-1')
    return {'access_token': f'synthetic-rotated-access-{step}',
            'refresh_token': f'synthetic-rotated-refresh-{step}',
            'expires_in': 3600, 'scope': auth.PLAN_SCOPE}
auth.post_form = refresh
assert store.access_token(force_refresh=step > 1) == f'synthetic-rotated-access-{step}'
assert store.has_login()
print('native-refresh-ok')
"""
            for step in (1, 2):
                # Each run has a fresh native Store in a new container. The second
                # must read the token saved by the first, even after fresh-game
                # cleanup, rather than reuse any exported/cached credential.
                result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--pull=never",
                                         "--mount", accounts.bind_mount(account), "-e", f"FREEHAND_HOME={accounts.DATA_PATH}",
                                         image, "/opt/freehand/bin/python", "-c", code, str(step)],
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "native-refresh-ok")
                self.assertNotEqual(auth_file.stat().st_ino, original_inode)
                refreshed = json.loads(auth_file.read_text())["accounts"]["synthetic"]
                self.assertEqual(refreshed["refresh_token"], f"synthetic-rotated-refresh-{step}")
                self.assertEqual(auth_file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(host_id.read_bytes(), host_bytes)
                self.assertEqual(lock.stat().st_ino, lock_inode)
                latest_bytes = auth_file.read_bytes()
                original_inode = auth_file.stat().st_ino
                with account_lock(account, kind="freehand"):
                    accounts.clean(account)
                self.assertEqual(auth_file.read_bytes(), latest_bytes)
                self.assertEqual(auth_file.stat().st_ino, original_inode)

    def test_native_refresh_failures_preserve_current_tokens_unless_grant_is_invalid(self):
        image = os.environ.get("FREEHAND_ACCOUNTS_TEST_IMAGE") or accounts.build_image()
        with tempfile.TemporaryDirectory(prefix="freehand-synthetic-failure-") as temporary:
            account = Path(temporary)
            auth_file = account / "auth.json"
            auth_file.write_text(json.dumps(AUTH))
            (account / "host_id").write_text("urn:uuid:synthetic-host\n")
            original = auth_file.read_bytes()
            code = """import io, json, sys, urllib.error
from freehand.runtime import auth
error_code = sys.argv[1]
def refresh(*args, **kwargs):
    raise urllib.error.HTTPError('https://auth.openai.com/api/accounts/oauth/token',
        400 if error_code == 'invalid_grant' else 503, 'synthetic', {},
        io.BytesIO(json.dumps({'error': error_code}).encode()))
auth.post_form = refresh
try:
    auth.Store().access_token()
except auth.AuthError as exc:
    assert isinstance(exc, auth.NeedLogin) == (error_code == 'invalid_grant')
    print('expected-native-refresh-failure')
else:
    raise AssertionError('expected synthetic refresh failure')
"""
            for error_code in ("temporarily_unavailable", "invalid_grant"):
                result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--pull=never",
                                         "--mount", accounts.bind_mount(account), "-e", f"FREEHAND_HOME={accounts.DATA_PATH}",
                                         image, "/opt/freehand/bin/python", "-c", code, error_code],
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "expected-native-refresh-failure")
                if error_code == "temporarily_unavailable":
                    self.assertEqual(auth_file.read_bytes(), original)
                else:
                    record = json.loads(auth_file.read_text())["accounts"]["synthetic"]
                    self.assertNotIn("refresh_token", record)
                    self.assertNotIn("access_token", record)
                    self.assertEqual(record["client_id"], "test-client")


if __name__ == "__main__":
    unittest.main()
