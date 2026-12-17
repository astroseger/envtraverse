"""Run FreeHand JSON turns against one persistent ChatGPT-backed session."""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from threading import Lock, Thread, current_thread, main_thread

try:
    from .process_scope import ProcessScope
except ImportError:  # The copied agent is run as a standalone script.
    from process_scope import ProcessScope


EFFORTS = {'none', 'low', 'medium', 'high', 'xhigh', 'max'}
SESSION_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*\Z')


def validate_model_settings(model: str, reasoning_effort: str) -> None:
    if (not isinstance(model, str) or not model or model.startswith('-')
            or any(c.isspace() for c in model) or '/' in model or '#' in model):
        raise ValueError('model must be a plain nonempty FreeHand model ID without whitespace, / or #')
    if not isinstance(reasoning_effort, str) or reasoning_effort not in EFFORTS:
        raise ValueError('reasoning_effort must be one of none, low, medium, high, xhigh, max')


class FreeHandRunner:
    def __init__(self, work_dir: str | Path, log_file: str | Path,
                 model: str, reasoning_effort: str,
                 on_session_started: Callable[[str], None] | None = None):
        validate_model_settings(model, reasoning_effort)
        self.work_dir = Path(work_dir).resolve()
        self.log_file = Path(log_file)
        self.stderr_log_file = self.log_file.with_name('freehand_stderr.log')
        self.events_log_file = self.log_file.with_name('freehand_events.jsonl')
        self.home = Path(os.environ.get('FREEHAND_HOME', str(Path.home() / '.freehand'))).resolve()
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.on_session_started = on_session_started
        self.current_session_id: str | None = None
        self.last_result: dict | None = None
        self.last_return_code: int | None = None

    def new_session(self) -> None:
        self.current_session_id = None

    def resume_session(self, session_id: str) -> None:
        session_id = session_id.strip()
        if SESSION_ID.fullmatch(session_id) is None:
            raise ValueError('FreeHand session ID must be a nonempty ID, not a prefix or path')
        self._validate_session(session_id, require_history=True)
        self.current_session_id = session_id

    def _validate_session(self, session_id: str, *, require_history: bool) -> Path:
        if SESSION_ID.fullmatch(session_id) is None:
            raise RuntimeError('Invalid FreeHand session ID')
        sessions = (self.home / 'sessions').resolve()
        path = (sessions / session_id).resolve()
        if path.parent != sessions or path.name != session_id:
            raise RuntimeError('FreeHand session path escaped its sessions directory')
        try:
            info = json.loads((path / 'session.json').read_text(encoding='utf-8'))
            config = json.loads((path / 'config.json').read_text(encoding='utf-8'))
            if (not isinstance(info, dict) or info.get('id') != session_id
                    or Path(info.get('cwd', '')).resolve() != self.work_dir):
                raise ValueError('session identity or workspace does not match')
            if (not isinstance(config, dict) or config.get('provider') != 'openai-responses'
                    or config.get('auth') != 'chatgpt'
                    or Path(config.get('workdir', '')).resolve() != self.work_dir):
                raise ValueError('session must use ChatGPT, OpenAI Responses and the selected workspace')
            if not (path / 'prompt.md').is_file():
                raise ValueError('missing native prompt')
            if require_history:
                meta = json.loads((path / '.state/meta.json').read_text(encoding='utf-8'))
                if not isinstance(meta, dict) or not meta:
                    raise ValueError('invalid native session metadata')
                # Preserve FreeHand's recovery from an interrupted context edit.
                # A missing current file cannot use this fallback in native code.
                current = path / 'transcript.json'
                if not current.is_file():
                    raise ValueError('missing native transcript')
                def read_items(file):
                    document = json.loads(file.read_text(encoding='utf-8'))
                    if not isinstance(document, dict) or not isinstance(document.get('items'), list):
                        raise ValueError('invalid native transcript')
                    return document['items']
                try:
                    read_items(current)
                except (ValueError, OSError):
                    read_items(path / '.state/transcript.last_good.json')
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError(f'FreeHand session {session_id!r} is missing or invalid: {exc}') from exc
        return path

    def send(self, prompt: str) -> None:
        command = ['freehand', '--json', '-p', '-', '--model', self.model, '--effort', self.reasoning_effort]
        resumed = self.current_session_id is not None
        if resumed:
            self._validate_session(self.current_session_id, require_history=True)
            command += ['--resume', self.current_session_id]
        else:
            command += ['--provider', 'openai-responses']
        self._run_command_once(command, prompt, resumed=resumed)

    def _run_command_once(self, command: list[str], prompt: str, *, resumed: bool = False) -> None:
        with ProcessScope(cleanup_on_success=False) as scope:
            self._run_in_scope(command, prompt, resumed=resumed, scope=scope)

    def _run_in_scope(self, command, prompt, *, resumed, scope):
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.last_result = None
        self.last_return_code = None
        with (self.log_file.open('a', encoding='utf-8') as log,
              self.events_log_file.open('a', encoding='utf-8') as events,
              self.stderr_log_file.open('a', encoding='utf-8') as errors):
            # The agent/supervisor owns a ProcessScope for the entire attempt.
            # Keep normal detached jobs alive between CLI turns; stop the complete
            # process tree on an interrupted/invalid turn through that scope.
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, cwd=self.work_dir,
                                       env=dict(os.environ, FREEHAND_HOME=str(self.home), PWD=str(self.work_dir)),
                                       start_new_session=True, text=True, encoding='utf-8', errors='replace')
            assert process.stdin is not None and process.stdout is not None and process.stderr is not None
            lock = Lock()
            failures = []

            def record(value: dict) -> None:
                line = json.dumps(value, ensure_ascii=False) + '\n'
                with lock:
                    log.write(line)
                    log.flush()
                    events.write(line)
                    events.flush()

            def stderr() -> None:
                try:
                    for line in process.stderr:
                        errors.write(line)
                        errors.flush()
                        # Retry diagnostics count as activity, just as JSON retry
                        # events do. They cannot create/change a session ID.
                        record({'type': 'freehand_stderr', 'text': line})
                        sys.stderr.write(line)
                        sys.stderr.flush()
                except BaseException as exc:
                    failures.append(exc)
                    process.send_signal(signal.SIGINT)

            def write_prompt() -> None:
                try:
                    process.stdin.write(prompt)
                    process.stdin.close()
                except BrokenPipeError:
                    pass  # Native early errors are classified after reading events.
                except BaseException as exc:
                    failures.append(exc)
                    process.send_signal(signal.SIGINT)

            threads = [Thread(target=stderr, daemon=True), Thread(target=write_prompt, daemon=True)]
            for thread in threads:
                thread.start()
            previous_handler = None
            if current_thread() is main_thread():
                previous_handler = signal.getsignal(signal.SIGTERM)
                signal.signal(signal.SIGTERM, self._interrupt)
            try:
                for line in process.stdout:
                    with lock:
                        log.write(line)
                        log.flush()
                        events.write(line)
                        events.flush()
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get('type') == 'session':
                        sid = event.get('id')
                        if not isinstance(sid, str) or event.get('schema') != 1 or event.get('resumed') is not resumed:
                            raise RuntimeError('FreeHand emitted an invalid session event')
                        path = self._validate_session(sid, require_history=resumed)
                        if event.get('path') != str(path):
                            raise RuntimeError('FreeHand emitted an unexpected session path')
                        if self.current_session_id is None:
                            self.current_session_id = sid
                            if self.on_session_started is not None:
                                self.on_session_started(sid)
                        elif sid != self.current_session_id:
                            raise RuntimeError('FreeHand emitted an event for a different session')
                    elif event.get('type') == 'result':
                        if event.get('session') is not None and self.current_session_id is not None:
                            expected = self.home / 'sessions' / self.current_session_id
                            if event['session'] != str(expected):
                                raise RuntimeError('FreeHand result belongs to a different session')
                        self.last_result = event
                self.last_return_code = process.wait()
            except BaseException as exc:
                # Preserve FreeHand's interrupted metadata first. The enclosing
                # agent ProcessScope then reclaims all detached descendants.
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                self.last_return_code = process.returncode
                try:
                    record({'type': 'freehand_process_exit', 'return_code': self.last_return_code,
                            'status': 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'runner_error',
                            'session_id': self.current_session_id})
                except OSError:
                    pass  # A logging failure must not prevent descendant cleanup.
                finally:
                    scope.cleanup()
                raise
            finally:
                if previous_handler is not None:
                    signal.signal(signal.SIGTERM, previous_handler)
                for thread in threads:
                    thread.join(timeout=5)
                process.stdout.close()
                process.stderr.close()
                if not process.stdin.closed:
                    try:
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
            if failures:
                raise failures[0]
            record({'type': 'freehand_process_exit', 'return_code': self.last_return_code,
                    'status': self.last_result.get('status') if self.last_result else None,
                    'session_id': self.current_session_id})
        # Raising inside the turn's ProcessScope cleans detached jobs before the
        # agent exits and the supervisor checks whether recovery is needed.
        if self.last_return_code != 0:
            raise subprocess.CalledProcessError(self.last_return_code, command)
        if self.current_session_id is None:
            raise RuntimeError('FreeHand did not report a session ID for the new session')
        self._validate_session(self.current_session_id, require_history=True)
        # A zero exit returns to environment inspection. Native result status
        # does not decide whether the environment is terminal.

    @staticmethod
    def _interrupt(_signum, _frame):
        raise KeyboardInterrupt
