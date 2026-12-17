"""Real Linux subprocess coverage for FreeHand supervisor stop/recovery paths."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/freehand_supervisor_processes.py"


def current_identity(pid: int):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[19], fields[0]
    except (OSError, ValueError, IndexError):
        return None


@unittest.skipUnless(sys.platform == "linux", "Linux subreaper and /proc supervision")
class FreeHandSupervisorProcessTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="freehand-supervisor-")))
        self.process = None
        self.output = None
        self.addCleanup(self.cleanup_processes)

    def cleanup_processes(self):
        # Failure cleanup is identity checked and restricted to this fixture's
        # recorded processes. Successful assertions run before this fallback.
        for path in self.directory.glob("*.pid.json"):
            record = json.loads(path.read_text())
            current = current_identity(record["pid"])
            if current and current[0] == record["started"]:
                try:
                    os.kill(record["pid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=3)
        if self.output is not None:
            self.output.close()

    def start(self, scenario: str):
        self.output = (self.directory / "supervisor-output.log").open("w+")
        self.process = subprocess.Popen(
            [sys.executable, str(FIXTURE), "supervise", str(ROOT), str(self.directory), scenario],
            cwd=self.directory,
            env=dict(os.environ, FREEHAND_SUPERVISOR_TEST_ROOT=str(self.directory), PYTHONDONTWRITEBYTECODE="1"),
            stdin=subprocess.DEVNULL, stdout=self.output, stderr=subprocess.STDOUT, start_new_session=True)
        self.await_file("master.ready")

    def await_file(self, name: str, timeout: float = 5):
        deadline = time.monotonic() + timeout
        while not (self.directory / name).exists():
            if self.process.poll() is not None:
                self.fail(f"supervisor exited before {name}: {self.read_output()}")
            if time.monotonic() >= deadline:
                self.fail(f"supervisor timed out waiting for {name}: {self.read_output()}")
            time.sleep(0.01)

    def read_output(self) -> str:
        return (self.directory / "supervisor-output.log").read_text()

    def finish(self, expected_code: int):
        code = self.process.wait(timeout=12)
        self.assertEqual(code, expected_code, self.read_output())
        result = json.loads((self.directory / "supervisor-result.json").read_text())
        self.assertEqual(result["returncode"], expected_code)
        self.assertTrue(result["unrelated_alive_after_supervision"], self.read_output())
        for name in ("master", "normal-job", "stubborn-job"):
            record = json.loads((self.directory / f"{name}.pid.json").read_text())
            current = current_identity(record["pid"])
            self.assertTrue(current is None or current[0] != record["started"],
                            f"{name} survived or was not reaped: {current}; {self.read_output()}")
            if name != "master":
                self.assertEqual(record["session"], record["pid"], "fixture job did not detach with setsid")
        self.assertTrue((self.directory / "stubborn-job.term-received").exists(),
                        "fixture must exercise TERM before forced cleanup")
        return self.read_output()

    def assert_recovery_started_after_previous_processes_were_reaped(self):
        report = json.loads((self.directory / "recovery.json").read_text())
        self.assertEqual(report["remaining_previous_processes"], [])

    def test_stale_agent_and_detached_jobs_are_reaped_before_recovery(self):
        self.start("stale")
        output = self.finish(0)
        self.assertIn("agent.log is stale", output)
        self.assertIn("recovery attempt 1/1", output)
        self.assertTrue((self.directory / "master.term-received").exists())
        self.assert_recovery_started_after_previous_processes_were_reaped()

    def test_terminal_stale_agent_stops_without_starting_recovery(self):
        self.start("terminal-stale")
        output = self.finish(0)
        self.assertIn("stop condition met during stale-log check", output)
        self.assertNotIn("recovery attempt 1/1", output)
        self.assertFalse((self.directory / "recovery.json").exists())

    def test_abrupt_agent_exit_cleans_adopted_detached_jobs_before_recovery(self):
        self.start("abrupt")
        output = self.finish(0)
        self.assertIn("master stopped with exit code 17", output)
        self.assertIn("recovery attempt 1/1", output)
        self.assert_recovery_started_after_previous_processes_were_reaped()

    def test_supervisor_sigterm_cleans_agent_and_detached_jobs(self):
        self.start("signal")
        self.process.send_signal(signal.SIGTERM)
        output = self.finish(130)
        self.assertIn("agent_runner.py: interrupted", output)
        self.assertFalse((self.directory / "recovery.json").exists())

    def test_supervisor_sigint_cleans_agent_and_detached_jobs(self):
        self.start("signal")
        self.process.send_signal(signal.SIGINT)
        output = self.finish(130)
        self.assertIn("agent_runner.py: interrupted", output)
        self.assertFalse((self.directory / "recovery.json").exists())


if __name__ == "__main__":
    unittest.main()
