"""Own Linux descendants, including shells that create their own sessions.

FreeHand's bash tool uses setsid, so a process-group kill cannot reclaim all
work. Subreaping keeps orphaned jobs attached to the agent/supervisor until its
attempt ends. Jobs remain alive between successful model turns.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


# The image permits sudo for package installation. Such commands can leave
# root-owned jobs that the ordinary agent user cannot signal. Elevate only this
# fixed operation, with a fresh identity/ownership check and a pidfd so PID reuse
# cannot redirect the signal to another process.
_PRIVILEGED_SIGNAL = r'''
import os
from pathlib import Path
import signal
import sys

pid, started, owner, signum = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
if signum not in (signal.SIGTERM, signal.SIGKILL):
    raise ValueError('Unsupported cleanup signal')

def identity(pid):
    fields = Path('/proc', str(pid), 'stat').read_text().rsplit(')', 1)[1].split()
    return int(fields[1]), fields[19]

fd = None
try:
    fd = os.pidfd_open(pid)
    if identity(pid)[1] == started:
        parent = pid
        seen = set()
        while parent != owner and parent > 1 and parent not in seen:
            seen.add(parent)
            parent = identity(parent)[0]
        if parent == owner:
            signal.pidfd_send_signal(fd, signum)
except (FileNotFoundError, ProcessLookupError):
    pass
finally:
    if fd is not None:
        os.close(fd)
'''


def _signal_owned(pid: int, started: str, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        pass
    except PermissionError:
        result = subprocess.run(
            ['sudo', '-n', '--', '/usr/bin/python3', '-I', '-c', _PRIVILEGED_SIGNAL,
             str(pid), started, str(os.getpid()), str(int(signum))],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=5, check=False,
        )
        if result.returncode:
            raise RuntimeError(f'Cannot stop privileged FreeHand descendant pid={pid} '
                               f'(sudo exit {result.returncode})')


def _processes() -> dict[int, tuple[int, str, str]]:
    found = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            # comm may contain spaces and closing parentheses.
            fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
            found[int(entry.name)] = (int(fields[1]), fields[19], fields[0])
        except (OSError, ValueError, IndexError):
            continue
    return found


def _descendants(table: dict[int, tuple[int, str, str]], root: int) -> set[tuple[int, str]]:
    parents = {root}
    result = set()
    while True:
        added = {pid for pid, (parent, _, _) in table.items() if parent in parents and pid not in parents}
        if not added:
            return result
        result.update((pid, table[pid][1]) for pid in added)
        parents.update(added)


class ProcessScope:
    """A process-local lifetime for newly spawned descendants, safe when nested."""

    def __init__(self, *, cleanup_on_success: bool = True):
        self.cleanup_on_success = cleanup_on_success

    def __enter__(self):
        if sys.platform != 'linux':
            raise RuntimeError('FreeHand agent process supervision requires Linux')
        self.libc = ctypes.CDLL(None, use_errno=True)
        previous = ctypes.c_int()
        if self.libc.prctl(37, ctypes.byref(previous), 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot read child subreaper state')
        self.previous = previous.value
        if self.libc.prctl(36, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot become a child subreaper')
        self.baseline = _descendants(_processes(), os.getpid())
        return self

    def _owned(self) -> tuple[dict[int, tuple[int, str, str]], set[tuple[int, str]]]:
        table = _processes()
        excluded = set(self.baseline)
        for pid, started in self.baseline:
            if pid in table and table[pid][1] == started:
                excluded.update(_descendants(table, pid))
        return table, _descendants(table, os.getpid()) - excluded

    def cleanup(self, grace_seconds: float = 2.0) -> None:
        deadline = time.monotonic() + grace_seconds
        kill_deadline = deadline + 3.0
        while True:
            table, owned = self._owned()
            if not owned:
                return
            signum = signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL
            for pid, started in owned:
                # Check identity immediately before signalling to avoid PID reuse.
                latest = _processes().get(pid)
                if latest is None or latest[1] != started:
                    continue
                if latest[2] != 'Z':
                    _signal_owned(pid, started, signum)
                if table[pid][0] == os.getpid():
                    try:
                        os.waitpid(pid, os.WNOHANG)
                    except ChildProcessError:
                        pass
            if time.monotonic() >= kill_deadline:
                raise RuntimeError('FreeHand descendants did not exit after SIGKILL')
            time.sleep(0.025)

    def stop(self, process: subprocess.Popen, *, first_signal=signal.SIGINT, grace_seconds=10.0) -> None:
        if process.poll() is None:
            try:
                process.send_signal(first_signal)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=grace_seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.cleanup()

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.cleanup_on_success or exc_type is not None:
                self.cleanup()
        finally:
            self.libc.prctl(36, self.previous, 0, 0, 0)
