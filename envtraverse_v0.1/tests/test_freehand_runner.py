from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.agents.freehand_agent_v1_08_wstop3.agent import freehand_runner as runner_module
from src.agents.freehand_agent_v1_08_wstop3.agent import process_scope as scope_module
from src.agents.freehand_agent_v1_08_wstop3.agent.process_scope import ProcessScope


class FreeHandRunnerTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = self.directory / 'workspace with spaces'
        self.workspace.mkdir()
        self.enterContext(patch.dict(os.environ, FREEHAND_HOME=str(self.directory / 'native')))
        self.callback = Mock()
        self.runner = runner_module.FreeHandRunner(self.workspace, self.directory / 'agent.log',
                                                  'gpt-6.1-sol', 'max', self.callback)
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def native_session(self, sid='20261210-120000-test', *, history=True):
        path = self.runner.home / 'sessions' / sid
        path.mkdir(parents=True, exist_ok=True)
        (path / 'session.json').write_text(json.dumps({'id': sid, 'cwd': str(self.workspace)}))
        (path / 'config.json').write_text(json.dumps({'workdir': str(self.workspace),
                                                     'provider': 'openai-responses', 'auth': 'chatgpt'}))
        (path / 'prompt.md').write_text('Native prompt')
        if history:
            (path / '.state').mkdir(exist_ok=True)
            (path / '.state/meta.json').write_text('{"status":"idle"}')
            (path / 'transcript.json').write_text('{"items":[]}')
        return path

    def event(self, path, *, resumed=False):
        return json.dumps({'type': 'session', 'schema': 1, 'id': path.name,
                           'path': str(path), 'resumed': resumed}) + '\n'

    @staticmethod
    def process(output, *, status=0, stderr=''):
        process = Mock(stdin=Mock(closed=False), stdout=io.StringIO(output), stderr=io.StringIO(stderr))
        process.returncode = status
        process.wait.return_value = status
        process.poll.return_value = status
        return process

    def test_new_and_resumed_turns_use_stdin_exact_id_and_workspace(self):
        path = self.native_session()
        first = self.process(self.event(path))
        second = self.process(self.event(path, resumed=True))
        with patch.object(runner_module.subprocess, 'Popen', side_effect=[first, second]) as popen:
            self.runner.send('First\nmessage')
            self.runner.send('Continue')
        self.callback.assert_called_once_with(path.name)
        first.stdin.write.assert_called_once_with('First\nmessage')
        second.stdin.write.assert_called_once_with('Continue')
        initial, resumed = [entry.args[0] for entry in popen.call_args_list]
        self.assertEqual(initial[:4], ['freehand', '--json', '-p', '-'])
        self.assertEqual(initial[initial.index('--provider') + 1], 'openai-responses')
        self.assertNotIn('--resume', initial)
        self.assertEqual(resumed[resumed.index('--resume') + 1], path.name)
        self.assertNotIn('--provider', resumed)
        self.assertEqual(popen.call_args.kwargs['cwd'], self.workspace)
        self.assertEqual(popen.call_args.kwargs['env']['FREEHAND_HOME'], str(self.runner.home))
        self.assertEqual(popen.call_args.kwargs['env']['PWD'], str(self.workspace))

    def test_id_callback_runs_before_history_is_written(self):
        path = self.native_session(history=False)
        self.callback.side_effect = lambda sid: self.native_session(sid)
        with patch.object(runner_module.subprocess, 'Popen', return_value=self.process(self.event(path))):
            self.runner.send('Start')
        self.callback.assert_called_once_with(path.name)

    def test_retry_and_stderr_refresh_progress_and_keep_diagnostics(self):
        path = self.native_session()
        output = self.event(path) + '{"type":"retry","reason":"429"}\nplain native output\n'
        self.runner.log_file.write_text('previous\n')
        os.utime(self.runner.log_file, (100, 100))
        with patch.object(runner_module.subprocess, 'Popen',
                          return_value=self.process(output, stderr='Retrying connection\n')):
            self.runner.send('Start')
        log = self.runner.log_file.read_text()
        self.assertIn('"type":"retry"', log)
        self.assertIn('plain native output', log)
        self.assertIn('Retrying connection', log)
        self.assertGreater(self.runner.log_file.stat().st_mtime, 100)
        self.assertEqual(self.runner.stderr_log_file.read_text(), 'Retrying connection\n')
        self.assertIn('"type":"retry"', self.runner.events_log_file.read_text())

    def test_zero_exit_returns_with_valid_session_regardless_of_native_status(self):
        path = self.native_session()
        for status in ('done', 'replied', 'context_full', 'error', 'stopped_usage_limit'):
            with self.subTest(status=status):
                self.runner.new_session()
                result = {'type': 'result', 'status': status, 'session': str(path), 'usage': {'model_calls': 5}}
                process = self.process(self.event(path) + json.dumps(result) + '\n')
                with patch.object(runner_module.subprocess, 'Popen', return_value=process):
                    self.assertIsNone(self.runner.send('Start'))
                self.assertEqual(self.runner.last_result, result)
                self.assertEqual(self.runner.last_return_code, 0)
                self.assertIn('freehand_process_exit', self.runner.events_log_file.read_text())

    def test_nonzero_exit_raises_and_preserves_session_result_and_exit_log(self):
        path = self.native_session()
        for status, rc in [('error', 1), ('stopped_usage_limit', 1), ('done', 2), (None, -signal.SIGKILL)]:
            with self.subTest(status=status, returncode=rc):
                self.runner.new_session()
                result = {'type': 'result', 'status': status, 'session': str(path)} if status else None
                output = self.event(path) + (json.dumps(result) + '\n' if result else '')
                with (patch.object(runner_module.subprocess, 'Popen', return_value=self.process(output, status=rc)),
                      self.assertRaises(subprocess.CalledProcessError) as raised):
                    self.runner.send('Start')
                self.assertEqual(raised.exception.returncode, rc)
                self.assertEqual(raised.exception.cmd[0], 'freehand')
                self.assertEqual(self.runner.current_session_id, path.name)
                self.assertEqual(self.runner.last_result, result)
                self.assertEqual(self.runner.last_return_code, rc)
                self.callback.assert_called_with(path.name)
                exit_record = json.loads(self.runner.events_log_file.read_text().splitlines()[-1])
                self.assertEqual(exit_record, {'type': 'freehand_process_exit', 'return_code': rc,
                                               'status': status, 'session_id': path.name})

    def test_nonzero_resume_without_events_raises_but_preserves_existing_session(self):
        path = self.native_session()
        self.runner.resume_session(path.name)
        with (patch.object(runner_module.subprocess, 'Popen', return_value=self.process('', status=2)),
              self.assertRaises(subprocess.CalledProcessError) as raised):
            self.runner.send('Continue')
        self.assertEqual(raised.exception.returncode, 2)
        self.assertEqual(self.runner.current_session_id, path.name)
        self.assertEqual(self.runner.last_return_code, 2)

    def test_nonzero_before_session_event_reports_exit_failure(self):
        with (patch.object(runner_module.subprocess, 'Popen', return_value=self.process('', status=2)),
              self.assertRaises(subprocess.CalledProcessError) as raised):
            self.runner.send('Start')
        self.assertEqual(raised.exception.returncode, 2)
        self.assertIsNone(self.runner.current_session_id)
        self.callback.assert_not_called()
        exit_record = json.loads(self.runner.events_log_file.read_text().splitlines()[-1])
        self.assertEqual(exit_record['return_code'], 2)
        self.assertIsNone(exit_record['session_id'])

    def test_missing_or_prefix_session_never_starts_fresh(self):
        path = self.native_session()
        with patch.object(runner_module.subprocess, 'Popen') as popen:
            for sid in ['missing', path.name[:8]]:
                with self.subTest(sid=sid), self.assertRaisesRegex(RuntimeError, 'missing or invalid'):
                    self.runner.resume_session(sid)
            popen.assert_not_called()

    def test_corrupt_or_wrong_workspace_or_api_key_session_is_rejected(self):
        path = self.native_session()
        for config in ({'workdir': str(self.workspace), 'provider': 'openai-responses', 'auth': 'api_key'},
                       {'workdir': '/wrong', 'provider': 'openai-responses', 'auth': 'chatgpt'}, []):
            with self.subTest(config=config):
                (path / 'config.json').write_text(json.dumps(config))
                with self.assertRaisesRegex(RuntimeError, 'missing or invalid'):
                    self.runner.resume_session(path.name)
        self.native_session()
        (path / 'transcript.json').unlink()
        with self.assertRaisesRegex(RuntimeError, 'missing or invalid'):
            self.runner.resume_session(path.name)

    def test_missing_id_and_changed_id_are_contract_failures(self):
        path = self.native_session()
        with patch.object(runner_module.subprocess, 'Popen', return_value=self.process('{"type":"result","status":"done"}\n')):
            with self.assertRaisesRegex(RuntimeError, 'did not report a session ID'):
                self.runner.send('Start')
        self.runner.resume_session(path.name)
        other = self.native_session('other-session')
        with patch.object(runner_module.subprocess, 'Popen', return_value=self.process(self.event(other, resumed=True))):
            with self.assertRaisesRegex(RuntimeError, 'different session'):
                self.runner.send('Continue')

    def test_session_path_and_schema_are_verified(self):
        path = self.native_session()
        for changed in ({'path': '/wrong'}, {'schema': 2}, {'resumed': True}):
            event = json.loads(self.event(path))
            event.update(changed)
            with self.subTest(changed=changed):
                with patch.object(runner_module.subprocess, 'Popen', return_value=self.process(json.dumps(event) + '\n')):
                    with self.assertRaises(RuntimeError):
                        self.runner.send('Start')

    def test_corrupt_current_transcript_can_use_native_last_good(self):
        path = self.native_session()
        (path / 'transcript.json').write_text('interrupted JSON')
        (path / '.state/transcript.last_good.json').write_text('{"items":[]}')
        self.runner.resume_session(path.name)
        self.assertEqual(self.runner.current_session_id, path.name)
        (path / '.state/transcript.last_good.json').write_text('{"items":null}')
        with self.assertRaisesRegex(RuntimeError, 'missing or invalid'):
            self.runner.resume_session(path.name)

    def test_failed_callback_stops_real_detached_descendants(self):
        path = self.native_session()
        pid_file = self.directory / 'detached.pid'
        code = ("import pathlib,subprocess,sys,time; "
                "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'], "
                "start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
                "pathlib.Path(sys.argv[2]).write_text(str(child.pid)); "
                "sys.stdin.read(); print(sys.argv[1],flush=True); time.sleep(30)")
        self.callback.side_effect = OSError('Cannot persist session')
        with self.assertRaisesRegex(OSError, 'Cannot persist session'):
            self.runner._run_command_once([sys.executable, '-c', code, self.event(path).strip(), str(pid_file)], 'start')
        detached = int(pid_file.read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(detached, 0)

    def test_nonzero_exit_reaps_real_detached_jobs_before_raising(self):
        path = self.native_session()
        pid_file = self.directory / 'detached.pid'
        code = '''
import pathlib, subprocess, sys, time
child_code = "import os,pathlib,signal,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
subprocess.Popen([sys.executable, '-c', child_code, sys.argv[2]], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
deadline = time.monotonic() + 5
while not pathlib.Path(sys.argv[2]).exists():
    assert time.monotonic() < deadline
    time.sleep(.01)
sys.stdin.read()
print(sys.argv[1], flush=True)
raise SystemExit(1)
'''
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.runner._run_command_once([sys.executable, '-c', code, self.event(path).strip(), str(pid_file)], 'Start')
        self.assertEqual(raised.exception.returncode, 1)
        self.assertEqual(self.runner.current_session_id, path.name)
        detached = int(pid_file.read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(detached, 0)
        self.assertEqual(json.loads(self.runner.events_log_file.read_text().splitlines()[-1])['return_code'], 1)

    def test_spawn_failure_and_failed_callback_raise(self):
        with patch.object(runner_module.subprocess, 'Popen', side_effect=FileNotFoundError('freehand')):
            with self.assertRaises(FileNotFoundError):
                self.runner.send('Start')
        path = self.native_session()
        process = self.process(self.event(path))
        process.poll.return_value = None
        self.callback.side_effect = OSError('Cannot save session ID')
        with patch.object(runner_module.subprocess, 'Popen', return_value=process):
            with self.assertRaisesRegex(OSError, 'Cannot save session ID'):
                self.runner.send('Start')
        process.send_signal.assert_called_once_with(signal.SIGINT)

    def test_large_prompt_and_stderr_do_not_deadlock(self):
        path = self.native_session()
        code = ('import signal,sys; signal.alarm(8); '
                "sys.stderr.write('retry\\n' * 20000); sys.stderr.flush(); "
                "assert len(sys.stdin.read()) == 300000; print(sys.argv[1], flush=True)")
        self.runner._run_command_once([sys.executable, '-c', code, self.event(path).strip()], 'x' * 300000)
        self.assertEqual(self.runner.stderr_log_file.read_text(), 'retry\n' * 20000)
        self.assertEqual(self.runner.current_session_id, path.name)


@unittest.skipUnless(sys.platform == 'linux', 'Linux process ownership')
class ProcessScopeTest(unittest.TestCase):
    def test_ordinary_signals_do_not_use_privileged_helper(self):
        with patch.object(scope_module.os, 'kill') as kill, patch.object(scope_module.subprocess, 'run') as run:
            scope_module._signal_owned(123, '456', signal.SIGTERM)
        kill.assert_called_once_with(123, signal.SIGTERM)
        run.assert_not_called()

    def test_privileged_helper_is_fixed_isolated_and_noninteractive(self):
        with (patch.object(scope_module.os, 'kill', side_effect=PermissionError),
              patch.object(scope_module.subprocess, 'run', return_value=Mock(returncode=0)) as run):
            scope_module._signal_owned(123, '456', signal.SIGKILL)
        command = run.call_args.args[0]
        self.assertEqual(command[:6], ['sudo', '-n', '--', '/usr/bin/python3', '-I', '-c'])
        self.assertEqual(command[6], scope_module._PRIVILEGED_SIGNAL)
        self.assertEqual(command[7:], ['123', '456', str(os.getpid()), str(int(signal.SIGKILL))])
        self.assertEqual(run.call_args.kwargs['timeout'], 5)

    def test_privileged_helper_failure_is_not_ignored(self):
        with (patch.object(scope_module.os, 'kill', side_effect=PermissionError),
              patch.object(scope_module.subprocess, 'run', return_value=Mock(returncode=1))):
            with self.assertRaisesRegex(RuntimeError, 'privileged FreeHand descendant pid=123'):
                scope_module._signal_owned(123, '456', signal.SIGTERM)

    def test_privileged_helper_checks_identity_and_ancestry_before_signalling(self):
        with ProcessScope():
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            started = scope_module._processes()[child.pid][1]
            command = [sys.executable, '-I', '-c', scope_module._PRIVILEGED_SIGNAL, str(child.pid)]
            for expected_start, owner in [('wrong-start-time', os.getpid()), (started, 0)]:
                subprocess.run(command + [expected_start, str(owner), str(int(signal.SIGTERM))],
                               check=True, timeout=5)
                self.assertIsNone(child.poll())
            subprocess.run(command + [started, str(os.getpid()), str(int(signal.SIGTERM))],
                           check=True, timeout=5)
            self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)
            # Vanishing before the helper runs is an ordinary cleanup race.
            subprocess.run(command + [started, str(os.getpid()), str(int(signal.SIGKILL))],
                           check=True, timeout=5)

    def test_active_native_turn_forwards_interrupt_and_reaps_detached_jobs(self):
        code = r'''
import json, os, pathlib, signal, subprocess, sys, threading, time
from src.agents.freehand_agent_v1_08_wstop3.agent.freehand_runner import FreeHandRunner
from src.agents.freehand_agent_v1_08_wstop3.agent.process_scope import ProcessScope

root = pathlib.Path(sys.argv[1])
signum = int(sys.argv[2])
home = root / 'home'
work = root / 'workspace'
work.mkdir()
os.environ['FREEHAND_HOME'] = str(home)
session = home / 'sessions' / 'signal-session'
session.mkdir(parents=True)
(session / '.state').mkdir()
(session / 'session.json').write_text(json.dumps({'id': session.name, 'cwd': str(work)}))
(session / 'config.json').write_text(json.dumps({'workdir': str(work), 'provider': 'openai-responses', 'auth': 'chatgpt'}))
(session / 'prompt.md').write_text('Fixture prompt')
(session / '.state/meta.json').write_text('{"status":"running"}')
(session / 'transcript.json').write_text('{"items":[]}')
event = json.dumps({'type': 'session', 'schema': 1, 'id': session.name, 'path': str(session), 'resumed': False})
native = r"""
import os, pathlib, signal, subprocess, sys, time
root = pathlib.Path(sys.argv[2])
def interrupted(_signum, _frame):
    (root / 'native_interrupted').write_text('SIGINT')
    raise SystemExit(130)
signal.signal(signal.SIGINT, interrupted)
(root / 'native.pid').write_text(str(os.getpid()))
child = "import os,pathlib,signal,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
subprocess.Popen([sys.executable, '-c', child, str(root / 'detached.pid')], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not (root / 'detached.pid').exists():
    time.sleep(.01)
sys.stdin.read()
print(sys.argv[1], flush=True)
time.sleep(30)
"""
def interrupted(_signum, _frame):
    raise KeyboardInterrupt
signal.signal(signal.SIGTERM, interrupted)
timer = None
def session_started(_session_id):
    global timer
    timer = threading.Timer(.05, lambda: os.kill(os.getpid(), signum))
    timer.start()
runner = FreeHandRunner(work, root / 'agent.log', 'test-model', 'high', session_started)
try:
    with ProcessScope():
        runner._run_command_once([sys.executable, '-c', native, event, str(root)], 'Fixture prompt')
except KeyboardInterrupt:
    pass
else:
    raise AssertionError('runner did not propagate interruption')
finally:
    if timer is not None:
        timer.join()
assert runner.last_return_code == 130, runner.last_return_code
assert (root / 'native_interrupted').read_text() == 'SIGINT'
events = [json.loads(line) for line in runner.events_log_file.read_text().splitlines()]
exits = [event for event in events if event.get('type') == 'freehand_process_exit']
assert len(exits) == 1 and exits[0]['status'] == 'interrupted' and exits[0]['return_code'] == 130, exits
for name in ('native.pid', 'detached.pid'):
    try:
        os.kill(int((root / name).read_text()), 0)
    except ProcessLookupError:
        pass
    else:
        raise AssertionError(name + ' survived interruption')
'''
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name), tempfile.TemporaryDirectory() as directory:
                # The parent scope also reclaims fixture descendants if an assertion
                # or timeout interrupts the isolated test process.
                with ProcessScope():
                    result = subprocess.run([sys.executable, '-c', code, directory, str(int(signum))],
                                            capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_detached_orphans_are_reaped_and_preexisting_children_survive(self):
        code = '''
import os, pathlib, signal, subprocess, sys, time
from src.agents.freehand_agent_v1_08_wstop3.agent.process_scope import ProcessScope
signal.alarm(12)
unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
try:
    with ProcessScope() as scope:
        launcher = subprocess.Popen([sys.executable, '-c', "import subprocess,sys; p=subprocess.Popen([sys.executable,'-c','import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)'],start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); print(p.pid,flush=True)"], stdout=subprocess.PIPE, text=True)
        detached = int(launcher.communicate(timeout=5)[0])
        assert os.getpgid(detached) == detached
        assert unrelated.poll() is None
        scope.cleanup(grace_seconds=0.2)
        try:
            os.kill(detached, 0)
        except ProcessLookupError:
            pass
        else:
            raise AssertionError('detached child survived cleanup')
        assert unrelated.poll() is None
finally:
    unrelated.kill()
    unrelated.wait()
'''
        subprocess.run([sys.executable, '-c', code], check=True, timeout=15)

    def test_background_jobs_live_between_normal_turn_scopes(self):
        with ProcessScope():
            with ProcessScope(cleanup_on_success=False):
                child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
            self.assertIsNone(child.poll())
        self.assertIsNotNone(child.poll())


if __name__ == '__main__':
    unittest.main()
