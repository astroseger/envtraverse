from __future__ import annotations

import importlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from src.agents.freehand_agent_v1_08_wstop3.agent.process_scope import ProcessScope

ROOT = Path(__file__).resolve().parents[1]
CONFIG = {'model': 'gpt-6.1-sol', 'reasoning_effort': 'max'}


def load_modules(agent_name):
    agent_dir = ROOT / 'src/agents' / agent_name / 'agent'
    names = ('agent', 'agent_funs', 'freehand_runner', 'process_scope', 'session_inspector')
    previous = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    sys.path.insert(0, str(agent_dir))
    try:
        spec = importlib.util.spec_from_file_location('freehand_agent_subject', agent_dir / 'agent.py')
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        sys.modules['agent'] = agent
        spec = importlib.util.spec_from_file_location('freehand_supervisor_subject', agent_dir / 'agent_runner.py')
        supervisor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(supervisor)
        return agent, supervisor
    finally:
        sys.path.pop(0)
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(previous)


class FreeHandPreparationTest(unittest.TestCase):
    agent_name = 'freehand_agent_v1_08_wstop3'
    reference_agent_name = 'agent_v1_08_wstop3'

    def setUp(self):
        self.agent_dir = ROOT / 'src/agents' / self.agent_name
        self.prepare_run = importlib.import_module(f'src.agents.{self.agent_name}.prepare_run').prepare_run

    def test_native_session_and_trace_mounts_are_game_local_and_credentials_are_not_copied(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            prepared = self.prepare_run(path, 'http://server:8879', 'test-game', {
                **CONFIG, 'private_config': 'must-not-expose', 'additional_prompt_text': 'Extra instructions\n',
                'http_read_timeout_seconds': 100, 'supervisor_inactivity_timeout_seconds': 110,
                'recovery_delay_seconds': 2, 'max_recovery_attempts': 3,
            })
            self.assertEqual((path / 'run/prompts/additional_prompt_text.txt').read_text(), 'Extra instructions\n')
            self.assertTrue((path / 'run/freehand_runner.py').is_file())
            self.assertFalse((path / 'run/codex_runner.py').exists())
            self.assertFalse((path / 'run/client').exists())
            by_target = {mount.target: mount for mount in prepared.mounts}
            for name in ('sessions', 'trace'):
                mount = by_target[f'/home/user/.freehand/{name}']
                self.assertEqual(mount.source, path / 'run' / f'freehand_{name}')
                self.assertFalse(mount.read_only)
                self.assertTrue(mount.source.is_dir())
            self.assertNotIn('/home/user/.freehand', by_target)
            self.assertIn('/client', by_target)
            self.assertIn('/observations', by_target)
            args = prepared.command
            for flag, value in (('--model', 'gpt-6.1-sol'), ('--reasoning-effort', 'max'),
                                ('--supervisor-inactivity-timeout-seconds', '110.0'),
                                ('--recovery-delay-seconds', '2.0'), ('--max-recovery-attempts', '3')):
                self.assertEqual(args[args.index(flag) + 1], value)
            self.assertEqual(json.loads((path / 'client/client_config.json').read_text())['http_read_timeout_seconds'], 100)
            for file in path.rglob('*'):
                if file.is_file():
                    self.assertNotIn(b'must-not-expose', file.read_bytes())

    def test_bad_native_options_fail_before_writing_run_files(self):
        for changed in ({'model': 'openai/model'}, {'model': '-model'}, {'model': 'model#high'},
                        {'model': ''}, {'model': 'a b'}, {'reasoning_effort': 'ultra'},
                        {'reasoning_effort': False}, {'max_recovery_attempts': -1},
                        {'additional_prompt_text': None}, {'supervisor_inactivity_timeout_seconds': 0}):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(RuntimeError):
                    self.prepare_run(Path(directory), 'http://server', 'game', {**CONFIG, **changed})
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_source_and_prepared_prompts_match_reference_bytes(self):
        reference = ROOT / 'src/agents' / self.reference_agent_name / 'agent/prompts'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.prepare_run(path, 'http://server:8879', 'test-game', CONFIG)
            for name in ('main_prompt.md', 'continuation.txt', 'continuation_string.txt',
                         'stuck_reminder_prompt.txt'):
                with self.subTest(prompt=name):
                    expected = (reference / name).read_bytes()
                    self.assertEqual((self.agent_dir / 'agent/prompts' / name).read_bytes(), expected)
                    self.assertEqual((path / 'run/prompts' / name).read_bytes(), expected)

    def test_scientific_packages_match_codex_and_freehand_venv_does_not_replace_python(self):
        baseline = (ROOT / 'src/agents' / self.reference_agent_name / 'Dockerfile').read_text()
        dockerfile = (self.agent_dir / 'Dockerfile').read_text()
        def scientific_block(text):
            return text.split('RUN apt-get update && apt-get install -y --no-install-recommends')[1].split('ARG ')[0]
        self.assertEqual(scientific_block(dockerfile), scientific_block(baseline))
        self.assertIn('ARG FREEHAND_VERSION=0.1.5', dockerfile)
        self.assertIn('/opt/freehand/bin/pip install --no-cache-dir "freehand-ai==${FREEHAND_VERSION}"', dockerfile)
        self.assertNotIn('git+https://', dockerfile)
        self.assertIn('ln -s /opt/freehand/bin/freehand /usr/local/bin/freehand', dockerfile)
        self.assertNotIn('ENV PATH', dockerfile)


class FreeHandBaselinePreparationTest(FreeHandPreparationTest):
    agent_name = 'freehand_agent_v1'
    reference_agent_name = 'agent_v1'


class FreeHandLifecycleTest(unittest.TestCase):
    agent_name = 'freehand_agent_v1_08_wstop3'
    reference_agent_name = 'agent_v1_08_wstop3'
    reminder_limit = 5
    reminder_includes_continuation = False

    @classmethod
    def setUpClass(cls):
        cls.agent, cls.supervisor = load_modules(cls.agent_name)

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = self.directory / 'workspace'
        self.workspace.mkdir()
        self.description = self.directory / 'description.md'
        self.description.write_text('Complete the test environment.')
        self.enterContext(patch.multiple(self.agent, LOG_FILE=self.directory / 'agent.log',
                                        ENVIRONMENT_DESCRIPTION_PATH=self.description,
                                        SESSION_ID_FILE=self.directory / '.freehand_session_id',
                                        SESSION_ID_TEMP_FILE=self.directory / '.freehand_session_id.tmp'))
        self.enterContext(patch.object(self.agent, 'setup_logger', return_value=Mock()))
        self.runner = Mock()
        self.runner_factory = self.enterContext(patch.object(self.agent, 'FreeHandRunner', return_value=self.runner))
        self.subject = self.agent.SimpleAgent(self.workspace, game_name='test-game', **CONFIG)
        self.enterContext(patch.object(self.subject, 'run_client', return_value='current observation'))
        self.inspection = self.enterContext(patch.object(self.agent, 'inspect_sessions'))
        self.inspection.return_value = self.agent.SessionInspection(step_index=0, terminal=False)
        self.git = self.enterContext(patch.object(self.subject, 'run_git'))
        self.enterContext(patch.object(self.agent.time, 'sleep'))

    def expected_prompts(self):
        directory = ROOT / 'src/agents' / self.reference_agent_name / 'agent/prompts'
        def read(name):
            return (directory / name).read_text().strip()
        continuation = read('continuation.txt') + '\n' + read('continuation_string.txt')
        reminder = read('stuck_reminder_prompt.txt')
        if self.reminder_includes_continuation:
            reminder = continuation + '\n' + reminder
        return (read('main_prompt.md') + '\n\n' + read('continuation_string.txt')
                + '\n\nThe initial output of the game client:\ncurrent observation',
                continuation, reminder)

    def test_exact_reference_prompts_and_stop_after_ineffective_reminder_budget(self):
        initial, continuation, reminder = self.expected_prompts()
        self.inspection.side_effect = [self.agent.SessionInspection(step_index=7, terminal=False)] * (self.reminder_limit + 2)
        self.assertEqual(self.subject.run(), 0)
        self.assertEqual(self.runner.send.call_args_list,
                         [call(initial), call(continuation)] + [call(reminder)] * self.reminder_limit)
        self.assertEqual(self.inspection.call_count, self.reminder_limit + 2)
        self.git.assert_not_called()

    def test_successful_native_turn_does_not_stop_nonterminal_environment(self):
        initial, continuation, reminder = self.expected_prompts()
        self.runner.send.return_value = None
        self.runner.last_result = {'status': 'done'}
        self.inspection.side_effect = [self.agent.SessionInspection(step_index=1, terminal=False),
                                      self.agent.SessionInspection(step_index=2, terminal=True)]
        self.assertEqual(self.subject.run(), 0)
        self.assertEqual(self.runner.send.call_args_list, [call(initial), call(continuation)])

    def test_progress_resets_reminders_then_terminal_stops(self):
        initial, continuation, reminder = self.expected_prompts()
        steps = [1] * (self.reminder_limit + 1) + [2] * (self.reminder_limit + 1)
        self.inspection.side_effect = [self.agent.SessionInspection(step_index=step, terminal=False)
                                       for step in steps] + [self.agent.SessionInspection(step_index=3, terminal=True)]
        self.assertEqual(self.subject.run(), 0)
        self.assertEqual(self.runner.send.call_args_list,
                         [call(initial)] + ([call(continuation)] + [call(reminder)] * self.reminder_limit) * 2)

    def test_terminal_after_initial_turn_needs_no_continuation_or_git_snapshot(self):
        initial, _, _ = self.expected_prompts()
        self.inspection.return_value = self.agent.SessionInspection(step_index=1, terminal=True)
        self.assertEqual(self.subject.run(), 0)
        self.runner.send.assert_called_once_with(initial)
        self.git.assert_not_called()

    def test_additional_prompt_is_present_in_initial_and_all_continuations(self):
        self.subject.additional_prompt_text = 'Extra instructions'
        self.inspection.side_effect = [self.agent.SessionInspection(step_index=1, terminal=False),
                                      self.agent.SessionInspection(step_index=1, terminal=False),
                                      self.agent.SessionInspection(step_index=2, terminal=True)]
        self.assertEqual(self.subject.run(), 0)
        self.assertEqual(self.runner.send.call_count, 3)
        for sent in self.runner.send.call_args_list[:2]:
            self.assertIn('\n\nExtra instructions\n\n', sent.args[0])
        if self.reminder_includes_continuation:
            self.assertIn('\n\nExtra instructions\n\n', self.runner.send.call_args.args[0])
        else:
            self.assertEqual(self.runner.send.call_args.args[0], self.subject.stuck_reminder_prompt)

    def test_step_zero_new_session_then_progress_resumes_exact_saved_id(self):
        self.runner.send.side_effect = lambda prompt: self.runner_factory.call_args.kwargs['on_session_started']('saved-session')
        self.subject.init_recovery()
        self.runner.new_session.assert_called_once_with()
        self.runner.resume_session.assert_not_called()
        self.assertEqual(self.agent.load_session_id(), 'saved-session')
        self.assertFalse(self.agent.SESSION_ID_TEMP_FILE.exists())
        self.inspection.return_value = self.agent.SessionInspection(step_index=1, terminal=False)
        self.subject.init_recovery()
        self.runner.resume_session.assert_called_once_with('saved-session')
        self.assertEqual(self.runner.send.call_args.args, (self.subject.continuation_prompt(),))

    def test_missing_id_after_progress_fails_and_terminal_never_calls_model(self):
        self.inspection.return_value = self.agent.SessionInspection(step_index=1, terminal=False)
        with self.assertRaises(FileNotFoundError):
            self.subject.init_recovery()
        self.runner.send.assert_not_called()
        self.inspection.return_value = self.agent.SessionInspection(step_index=1, terminal=True)
        self.subject.init_recovery()
        self.runner.send.assert_not_called()

    def test_supervisor_only_stops_for_terminal_and_forwards_native_options(self):
        for recovery in (False, True):
            args = self.supervisor.build_agent_command(game_name='game', recovery=recovery, **CONFIG)
            self.assertEqual(args[args.index('--model') + 1], CONFIG['model'])
            self.assertEqual(args[args.index('--reasoning-effort') + 1], CONFIG['reasoning_effort'])
            self.assertIn('--recovery' if recovery else '--master', args)
        self.assertFalse(self.supervisor.stop_conditions_met(self.agent.SessionInspection(False, 1)))
        self.assertTrue(self.supervisor.stop_conditions_met(self.agent.SessionInspection(True, 1)))

    def test_supervisor_cleans_adopted_detached_jobs_even_after_agent_exits(self):
        process = Mock()
        process.poll.return_value = 0
        scope = Mock()
        with patch.object(self.supervisor, 'PROCESS_SCOPE', scope), patch.object(self.supervisor, 'log'):
            self.assertEqual(self.supervisor.wait_for_agent(process, 'master'), 'exited')
        scope.cleanup.assert_called_once_with()


    def test_normal_exit_keeps_final_stop_log_and_cleans_detached_jobs(self):
        process = Mock(pid=12345)
        process.poll.return_value = 0
        process.returncode = 0
        client_state = self.directory / 'client-state.json'
        client_state.write_text('{"step_index":3,"terminal":true}')
        runner_log = self.directory / 'agent_runner.log'
        scope = self.supervisor.ProcessScope()
        with (patch.object(self.supervisor, 'PROCESS_SCOPE', scope),
              patch.object(scope, 'cleanup') as cleanup,
              patch.object(self.supervisor, 'CLIENT_STATE_PATH', client_state),
              patch.object(self.supervisor, 'RUNNER_LOG_FILE', runner_log),
              patch.object(self.supervisor, 'start_agent', return_value=process),
              patch.object(self.supervisor, 'wait_for_agent', return_value='exited'),
              patch.object(self.supervisor, 'inspect_and_should_stop', return_value=True),
              patch('builtins.print')):
            result = self.supervisor._main(['game', '--model', CONFIG['model'],
                                            '--reasoning-effort', CONFIG['reasoning_effort']])
        self.assertEqual(result, 0)
        cleanup.assert_called_once_with()
        process.terminate.assert_not_called()
        lines = runner_log.read_text().splitlines()
        self.assertTrue(lines[-1].endswith('agent_runner.py: stop condition met; stopping supervisor'))
        self.assertNotIn('terminating agent', '\n'.join(lines))


class FreeHandBaselineLifecycleTest(FreeHandLifecycleTest):
    agent_name = 'freehand_agent_v1'
    reference_agent_name = 'agent_v1'
    reminder_limit = 1
    reminder_includes_continuation = True


@unittest.skipUnless(sys.platform == 'linux', 'Linux process scopes and subreaper supervision')
class FreeHandNativeExitIntegrationTest(unittest.TestCase):
    """Exercise CLI exit -> agent result -> real supervisor recovery offline."""

    def scenario(self, name):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='freehand-native-exit-')))
        fixture = ROOT / 'tests/fixtures/freehand_agent_recovery.py'
        # A timeout kills the supervisor itself; the host scope also adopts and
        # reaps any separate-session agent/CLI descendants it leaves behind.
        with ProcessScope():
            result = subprocess.run(
                [sys.executable, str(fixture), 'supervise', str(ROOT), str(directory), name],
                cwd=directory, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, timeout=15,
            )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('recovery attempt limit reached', result.stdout)
        self.assertTrue(result.stdout.splitlines()[-1].endswith(
            'agent_runner.py: stop condition met; stopping supervisor'), result.stdout)
        calls = [json.loads(line) for line in (directory / 'native-invocations.jsonl').read_text().splitlines()]
        attempts = [json.loads(line) for line in (directory / 'agent-results.jsonl').read_text().splitlines()]
        events = [json.loads(line) for line in (directory / 'freehand_events.jsonl').read_text().splitlines()]
        exits = [event['return_code'] for event in events if event['type'] == 'freehand_process_exit']
        self.assertEqual((directory / '.freehand_session_id').read_text().strip(), 'offline-session')
        self.assertNotIn('--resume', calls[0]['argv'])
        for invocation in calls[1:]:
            args = invocation['argv']
            self.assertEqual(args[args.index('--resume') + 1], 'offline-session')
            self.assertEqual(invocation['persisted_id_before_turn'], 'offline-session')
        return result.stdout, calls, attempts, exits

    def test_first_native_failure_exits_agent_and_recovers_persisted_session(self):
        output, calls, attempts, exits = self.scenario('initial-failure')
        self.assertEqual(exits, [1, 0])
        self.assertEqual([(attempt['recovery'], attempt['returncode']) for attempt in attempts],
                         [(False, 1), (True, 0)])
        self.assertEqual([invocation['agent_pid'] for invocation in calls],
                         [attempt['pid'] for attempt in attempts])
        self.assertIn('master stopped with exit code 1', output)
        self.assertIn('recovery attempt 1/1', output)

    def test_failed_continuation_stops_attempt_before_supervisor_recovers(self):
        output, calls, attempts, exits = self.scenario('continuation-failure')
        self.assertEqual(exits, [0, 1, 0])
        self.assertEqual([(attempt['recovery'], attempt['returncode']) for attempt in attempts],
                         [(False, 1), (True, 0)])
        self.assertEqual([invocation['agent_pid'] for invocation in calls],
                         [attempts[0]['pid'], attempts[0]['pid'], attempts[1]['pid']])
        self.assertEqual(calls[1]['prompt'], calls[2]['prompt'])
        self.assertIn('master stopped with exit code 1', output)

    def test_zero_exit_with_error_status_continues_same_agent_environment_loop(self):
        output, calls, attempts, exits = self.scenario('zero-error-status')
        self.assertEqual(exits, [0, 0])
        self.assertEqual([(attempt['recovery'], attempt['returncode']) for attempt in attempts], [(False, 0)])
        self.assertEqual([invocation['agent_pid'] for invocation in calls], [attempts[0]['pid']] * 2)
        self.assertNotIn('recovery attempt', output)

    def test_terminal_environment_after_native_failure_prevents_restart(self):
        output, calls, attempts, exits = self.scenario('terminal-failure')
        self.assertEqual(exits, [1])
        self.assertEqual(len(calls), 1)
        self.assertEqual([(attempt['recovery'], attempt['returncode']) for attempt in attempts], [(False, 1)])
        self.assertIn('master stopped with exit code 1', output)
        self.assertNotIn('recovery attempt', output)


if __name__ == '__main__':
    unittest.main()
