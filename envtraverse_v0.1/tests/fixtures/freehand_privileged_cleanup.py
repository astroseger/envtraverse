"""Offline full-image regression for detached jobs created through sudo."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo', required=True)
    args = parser.parse_args()
    sys.path.insert(0, args.repo)
    from src.agents.freehand_agent_v1_08_wstop3.agent import process_scope

    assert os.geteuid() != 0, 'Run the fixture as the ordinary agent user'
    child = (
        "import os,pathlib,signal,sys,time; "
        "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
    )
    launcher = (
        "import pathlib,subprocess,sys,time; "
        "subprocess.Popen([sys.executable,'-I','-c',sys.argv[1],sys.argv[2]],"
        "start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
        "ready=pathlib.Path(sys.argv[2]); "
        "exec('while not ready.exists():\\n time.sleep(.01)')"
    )

    def root_job(pid_file: Path) -> int:
        result = subprocess.run(['sudo', '-n', '--', '/usr/bin/python3', '-I', '-c', launcher,
                                 child, str(pid_file)], capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        pid = int(pid_file.read_text())
        assert Path('/proc', str(pid)).stat().st_uid == 0
        assert os.getpgid(pid) == pid
        return pid

    def assert_gone(pid: int) -> None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        raise AssertionError(f'Detached root process {pid} survived cleanup')

    with tempfile.TemporaryDirectory() as directory, process_scope.ProcessScope() as outer:
        baseline = root_job(Path(directory) / 'baseline.pid')
        with process_scope.ProcessScope() as inner:
            owned = root_job(Path(directory) / 'owned.pid')
            inner.cleanup(grace_seconds=.15)
            assert_gone(owned)
            # A protected baseline job is root-owned as well. Inspection avoids
            # kill(pid, 0), which legitimately returns EPERM for that process.
            assert Path('/proc', str(baseline)).exists()
        outer.cleanup(grace_seconds=.15)
        assert_gone(baseline)
        assert not process_scope._descendants(process_scope._processes(), os.getpid()), \
            'Cleanup left a child or privileged signalling helper behind'
    print('PASS: sudo detached TERM-ignoring jobs killed and reaped; baseline preserved; helpers reaped')


if __name__ == '__main__':
    main()
