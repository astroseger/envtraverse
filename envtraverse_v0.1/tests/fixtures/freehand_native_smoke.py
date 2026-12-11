#!/usr/bin/env python3
"""Offline smoke against installed pinned FreeHand; never reads real accounts.

Example (inside built agent image, with repo mounted read-only at /workspace):
  /opt/freehand/bin/python /workspace/tests/fixtures/freehand_native_smoke.py --repo /workspace
Run the container with --network none. No production source is patched.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import tempfile


BOOTSTRAP = r'''
import json, os, shlex, socket, sys, time
from pathlib import Path
from freehand import cli, session
from freehand.runtime.agent import Agent

def no_network(*args, **kwargs):
    raise AssertionError('offline smoke attempted network access')
socket.socket.connect = no_network
socket.create_connection = no_network
socket.getaddrinfo = no_network
session.credentials_problem = lambda cfg: None

def fake_model(self):
    ready = Path(os.environ['FREEHAND_SMOKE_READY_FILE'])
    deadline = time.monotonic() + 10
    while not ready.exists():
        if time.monotonic() >= deadline:
            raise AssertionError('runner did not persist the early session ID')
        time.sleep(0.01)
    assert self.cfg['auth'] == 'chatgpt'
    assert self.cfg['provider'] == 'openai-responses'
    if os.environ.get('FREEHAND_SMOKE_FAIL_MODEL') == '1':
        raise RuntimeError('offline smoke requested model failure')
    self.meta['auth'] = 'chatgpt'
    self._req = self.trace.request({'model': self.cfg['model'], 'input': self.items}, 'input', self.meta['turn'])
    response = {'id': 'offline-response', 'status': 'completed', 'model': self.cfg['model'],
                'output': [{'type': 'message', 'role': 'assistant', 'content': [
                    {'type': 'output_text', 'text': 'OFFLINE'}]}],
                'usage': {'input_tokens': 10, 'output_tokens': 2,
                          'input_tokens_details': {'cached_tokens': 3},
                          'output_tokens_details': {'reasoning_tokens': 1}}}
    if self.meta['turn'] == 2:
        # A real native tool reads usage while its model call is journaled but
        # metadata still describes the previous call. This is the live-analysis
        # case that cannot be exercised by reading only after the CLI exits.
        script = (
            'import json,sys\nfrom pathlib import Path\n'
            + 'sys.path.insert(0, ' + repr(os.environ['FREEHAND_SMOKE_REPO']) + ')\n'
            + 'from analysis_scripts.freehand_usage import read_game_usage\n'
            + 'sessions = Path(' + repr(str(self.h.parent)) + ')\n'
            + 'meta = json.loads((sessions / ' + repr(self.h.name) + ' / ".state/meta.json").read_text())\n'
            + 'assert meta["model_calls"] == 1, meta["model_calls"]\n'
            + 'totals = read_game_usage(sessions)\n'
            + 'assert totals == {"input_tokens":20,"cached_input_tokens":6,"output_tokens":4}, totals\n'
            + 'Path(' + repr(os.environ['FREEHAND_SMOKE_LIVE_USAGE']) + ').write_text(json.dumps(totals))\n'
        )
        response['output'] = [{'type': 'function_call', 'call_id': 'offline-live-usage',
                               'name': 'bash', 'arguments': json.dumps({
                                   'command': shlex.join([sys.executable, '-c', script]), 'timeout_s': 10})}]
    self.trace.response(self._req, True, output=response['output'], usage=response['usage'])
    self.observe('stream', event='response.output_text.delta', data={'delta': 'OFFLINE'})
    return response

Agent.call_model = fake_model
raise SystemExit(cli.main())
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.repo.resolve()))
    from src.agents.freehand_agent_v1_08_wstop3.agent.freehand_runner import FreeHandRunner
    from src.agents.freehand_agent_v1_08_wstop3.agent.process_scope import ProcessScope
    from analysis_scripts.freehand_usage import read_game_usage
    from freehand.runtime.agent import Agent

    def no_network(*_args, **_kwargs):
        raise AssertionError('offline smoke attempted network access')

    socket.socket.connect = no_network
    socket.create_connection = no_network
    socket.getaddrinfo = no_network
    signal.alarm(45)
    with tempfile.TemporaryDirectory(prefix='freehand-native-smoke-') as temporary:
        root = Path(temporary)
        native = root / 'native'
        workspace = root / 'workspace with spaces'
        binaries = root / 'bin'
        for directory in (native, workspace, binaries):
            directory.mkdir()
        settings = {'provider': 'openai-responses', 'auth': 'chatgpt',
                    'api_base': 'https://api.openai.com/v1', 'model_catalog_url': None,
                    'hooks': {}, 'mcp_servers': {}}
        (native / 'config.json').write_text(json.dumps(settings))
        wrapper = binaries / 'freehand'
        wrapper.write_text('#!' + sys.executable + '\n' + BOOTSTRAP)
        wrapper.chmod(0o700)
        ready = root / 'early-session-id'
        live_usage = root / 'usage-read-during-tool.json'
        os.environ.update(FREEHAND_HOME=str(native), FREEHAND_SMOKE_READY_FILE=str(ready),
                          FREEHAND_SMOKE_REPO=str(args.repo.resolve()), FREEHAND_SMOKE_LIVE_USAGE=str(live_usage),
                          PATH=str(binaries) + os.pathsep + os.environ['PATH'])
        ids = []

        def started(sid):
            ids.append(sid)
            ready.write_text(sid)

        runner = FreeHandRunner(workspace, root / 'agent.log', 'gpt-6.1-sol', 'high', started)
        with ProcessScope():
            runner.send('First offline native turn')
            sid = runner.current_session_id
            assert ids == [sid]
            assert runner.last_result['status'] == 'done'
            assert runner.last_result['usage']['input_tokens'] == 10
            assert read_game_usage(native / 'sessions') == {
                'input_tokens': 10, 'cached_input_tokens': 3, 'output_tokens': 2}
            # A distinct runner instance exercises persisted recovery, not just an in-memory continuation.
            recovered = FreeHandRunner(workspace, root / 'agent.log', 'gpt-6.1-sol', 'high', started)
            recovered.resume_session(ready.read_text())
            recovered.send('Second offline native turn')
            assert recovered.current_session_id == sid
            assert ids == [sid]
            assert recovered.last_result['status'] == 'replied'
            assert recovered.last_result['usage']['input_tokens'] == 30
            assert json.loads(live_usage.read_text()) == {
                'input_tokens': 20, 'cached_input_tokens': 6, 'output_tokens': 4}
        events = [json.loads(line) for line in (root / 'freehand_events.jsonl').read_text().splitlines()]
        session_events = [event for event in events if event.get('type') == 'session']
        assert [event['resumed'] for event in session_events] == [False, True]
        assert all(event['schema'] == 1 and event['id'] == sid for event in session_events)
        transcript = json.loads((native / 'sessions' / sid / 'transcript.json').read_text())
        assert len([item for item in transcript['items'] if item.get('role') == 'user']) >= 2
        before = {path: (path.stat().st_size, path.stat().st_mtime_ns)
                  for path in native.rglob('*') if path.is_file()}
        assert read_game_usage(native / 'sessions') == {
            'input_tokens': 30, 'cached_input_tokens': 9, 'output_tokens': 6}
        after = {path: (path.stat().st_size, path.stat().st_mtime_ns)
                 for path in native.rglob('*') if path.is_file()}
        assert before == after, 'usage reader changed native artifacts'
        meta = json.loads((native / 'sessions' / sid / '.state/meta.json').read_text())
        assert meta['model_calls'] == 3
        assert not (native / 'auth.json').exists()

        # A native CLI failure must escape to supervisor recovery, while keeping
        # this exact session resumable. Only the model transport is synthetic;
        # native error handling, state persistence, JSON and exit status are real.
        failed = FreeHandRunner(workspace, root / 'agent.log', 'gpt-6.1-sol', 'high', started)
        failed.resume_session(ready.read_text())
        os.environ['FREEHAND_SMOKE_FAIL_MODEL'] = '1'
        try:
            with ProcessScope():
                failed.send('Exercise an offline native model failure')
        except subprocess.CalledProcessError as exc:
            assert exc.returncode != 0 and exc.returncode == failed.last_return_code
            assert exc.cmd[exc.cmd.index('--resume') + 1] == sid
        else:
            raise AssertionError('nonzero native CLI exit did not trigger recovery')
        finally:
            os.environ.pop('FREEHAND_SMOKE_FAIL_MODEL', None)
        assert failed.current_session_id == sid
        assert ready.read_text() == sid and ids == [sid]
        assert [path.name for path in (native / 'sessions').iterdir() if path.is_dir()] == [sid]
        events = [json.loads(line) for line in (root / 'freehand_events.jsonl').read_text().splitlines()]
        exit_events = [event for event in events if event.get('type') == 'freehand_process_exit']
        assert exit_events[-1]['return_code'] == failed.last_return_code
        assert exit_events[-1]['session_id'] == sid
        assert read_game_usage(native / 'sessions') == {
            'input_tokens': 30, 'cached_input_tokens': 9, 'output_tokens': 6}

        after_failure = FreeHandRunner(workspace, root / 'agent.log', 'gpt-6.1-sol', 'high', started)
        after_failure.resume_session(ready.read_text())
        with ProcessScope():
            after_failure.send('Continue the same native session after the offline failure')
        assert after_failure.current_session_id == sid
        assert after_failure.last_return_code == 0
        assert after_failure.last_result['status'] == 'replied'
        assert after_failure.last_result['usage']['input_tokens'] == 40
        assert ready.read_text() == sid and ids == [sid]
        assert read_game_usage(native / 'sessions') == {
            'input_tokens': 40, 'cached_input_tokens': 12, 'output_tokens': 8}
        events = [json.loads(line) for line in (root / 'freehand_events.jsonl').read_text().splitlines()]
        session_events = [event for event in events if event.get('type') == 'session']
        assert [event['resumed'] for event in session_events] == [False, True, True, True]
        assert all(event['id'] == sid for event in session_events)
        transcript = json.loads((native / 'sessions' / sid / 'transcript.json').read_text())
        assert len([item for item in transcript['items'] if item.get('role') == 'user']) >= 4

        # Exercise real pinned tool_bash: its shell creates a new process session;
        # a detached job must survive normal CLI turns and die at attempt cleanup.
        agent = Agent(root / 'tool-session')
        agent.cfg['workdir'] = str(workspace)
        code = 'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)'
        command = shlex.join([sys.executable, '-c', code])
        with ProcessScope():
            with ProcessScope(cleanup_on_success=False):
                output = agent.tool_bash({'command': 'nohup ' + command + ' >/dev/null 2>&1 & echo $!',
                                          'timeout_s': 3}, 0)
                pid = int(output.splitlines()[0])
            os.kill(pid, 0)
            assert 'exit 0' in agent.tool_bash({'command': 'kill -0 ' + str(pid), 'timeout_s': 3}, 1)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            pass
        else:
            raise AssertionError('native detached child survived attempt cleanup')
        print('PASS: real CLI new/resume JSON, early persisted ID, native history, direct live usage during a native tool, nonzero native exit and exact-session recovery, and detached cleanup; no credentials or network.')


if __name__ == '__main__':
    main()
