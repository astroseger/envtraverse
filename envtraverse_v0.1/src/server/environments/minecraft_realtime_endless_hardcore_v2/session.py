"""Keep one public session while replacing a complete v2 game after each death."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
import time
from uuid import uuid4

from ..minecraft_realtime_v2.docker_backend import DockerBackend
from ..minecraft_realtime_v2.protocol import RuntimeFault, observation
from ..minecraft_realtime_v2.recording import JsonlLog, atomic_json
from ..minecraft_realtime_v2.session import Session as Attempt
from .actions import validate_action
from .description import environment_description
from .evaluator import AttemptEvaluator

LOGGER = logging.getLogger(__name__)


def confirmation(**data):
    return {"observation": observation({"action.json": json.dumps(data) + "\n"},
                                       terminal=data.get("terminal", False))}


class Session:
    def __init__(self, *, session_id: str, owner_token: str, task: dict, settings,
                 run_root: Path, directory: Path, accept_eula: bool = False,
                 backend_factory=DockerBackend, clock=time.monotonic, viewer_url=None, resources=None):
        self.session_id, self.owner_token = session_id, owner_token
        self.task, self.settings, self.directory = task, settings, directory
        self.clock = clock
        self._backend_factory = backend_factory
        self._options = dict(session_id=session_id, owner_token=owner_token, task=task, run_root=run_root,
                             accept_eula=accept_eula, clock=clock, viewer_url=viewer_url, resources=resources)
        self.closed = self.close_requested = self.cleanup_failed = False
        self._stopping = threading.Event()
        self._operation = threading.Lock()
        self._state = threading.Condition()
        self._watcher = threading.Thread(target=self._watch, name=f"attempts-{session_id[:8]}", daemon=True)
        self.events = JsonlLog(directory / "events.jsonl")
        (directory / "attempts").mkdir()
        self.attempt: Attempt | None = None
        self.number = 0
        self.started_at = self.deadline = None
        self.result = None
        self.metadata = {"session_id": session_id, "task_id": task["id"], "task": task,
                         "viewer_url": viewer_url, "settings": settings.to_dict(),
                         "created_at": time.time(), "status": "starting"}
        atomic_json(directory / "session.json", self.metadata)

    def _backend(self, session_id, directory, settings, **kwargs):
        # The workspace and optional external frame mount belong to the public
        # session. Each Compose project, world, client volume and input log is new.
        return self._backend_factory(uuid4().hex, directory, settings, **kwargs)

    def _evaluator(self, task, baseline, timeout, *, clock):
        evaluator = AttemptEvaluator(task, baseline, timeout, clock=clock)
        with self._state:
            if self.deadline is None:
                self.started_at, self.deadline = evaluator.started, evaluator.deadline
            else:
                evaluator.deadline = self.deadline
        return evaluator

    def _finish(self, status, reason):
        """Called under _state. Only the first overall verdict can win."""
        if self.result is None:
            elapsed = 0 if self.started_at is None else max(0, self.clock() - self.started_at)
            self.result = {"session_id": self.session_id, "task_id": self.task["id"],
                           "status": status, "reason": reason, "success": status == "succeeded",
                           "attempts": self.number, "elapsed_seconds": elapsed, "finished_at": time.time()}

    def _check(self):
        # The v2 attempt publishes an immutable verdict. Death ends only that
        # attempt. The outer clock also runs while dead and during teardown.
        outcome = self.attempt.result if self.attempt else None
        if outcome and outcome["reason"] not in {"death", "startup_failed"}:
            self._finish(outcome["status"], outcome["reason"])
        elif self.deadline is not None and self.clock() >= self.deadline:
            self._finish("failed", "minecraft_task_timeout")
            self._cancel_startup()
        return outcome

    def _cancel_startup(self):
        if self.attempt and not self.attempt.startup_done.is_set():
            self.attempt.close_requested = True
            cancelled = getattr(self.attempt.backend, "cancelled", None)
            if cancelled is not None:
                cancelled.set()

    def _watch(self):
        while not self._stopping.wait(.1):
            with self._state:
                self._check()
            if self.result:
                try:
                    atomic_json(self.directory / "result.json", self.result)
                    return
                except OSError:
                    LOGGER.warning("Cannot write overall verdict for %s, retrying", self.session_id)
                    self._stopping.wait(1)

    def _start_attempt(self):
        number = self.number + 1
        directory = self.directory / "attempts" / f"{number:06d}"
        directory.mkdir()
        settings = self.settings.for_attempt(number)
        attempt = Attempt(**self._options, settings=settings, directory=directory,
                          backend_factory=self._backend, evaluator_factory=self._evaluator)
        with self._state:
            self.attempt, self.number = attempt, number
            if self.close_requested or self.result:
                self._cancel_startup()
            self._state.notify_all()
        response = attempt.start()
        self.metadata.update(status="running", attempt=number, latest_frame_path=attempt.latest_frame_path,
                             minecraft_session_id=attempt.metadata["minecraft_session_id"])
        self.metadata.setdefault("ready_at", attempt.metadata["ready_at"])
        atomic_json(self.directory / "session.json", self.metadata)
        self.events.append({"type": "attempt_started", "attempt": number, "seed": settings.seed,
                            "time": time.time(), "minecraft_session_id": attempt.metadata["minecraft_session_id"]})
        return response

    def start(self):
        with self._operation:
            if self.close_requested:
                raise RuntimeError("Session closed before startup")
            self._watcher.start()
            try:
                response = self._start_attempt()
                response["environment_description"] = environment_description(
                    self.task, self.settings, latest_frame_path=self.attempt.latest_frame_path)
                return response
            except Exception:
                with self._state:
                    if self.close_requested:
                        self._finish("cancelled", "cancelled")
                    else:
                        self._finish("error", "startup_failed")
                raise

    def _close_attempt(self):
        if self.attempt and not self.attempt.closed:
            self.attempt.close()
            self.cleanup_failed |= self.attempt.cleanup_failed

    def _retry(self):
        self.events.append({"type": "retry", "attempt": self.number, "time": time.time()})
        try:
            self._close_attempt()
            if self.cleanup_failed:
                raise RuntimeError("Failed to clean up previous world")
            with self._state:
                self._check()
                if self.result:
                    return self._terminal()
                if self.close_requested:
                    raise RuntimeFault("cancelled", "Session closed during retry")
            self._start_attempt()
        except Exception as error:
            with self._state:
                self._check()
                if self.close_requested:
                    self._finish("cancelled", "cancelled")
                else:
                    self._finish("error", "retry_failed")
            # Even a cancelled Compose startup can leave live containers.
            self._close_attempt()
            if self.result["reason"] == "minecraft_task_timeout":
                return self._terminal()
            if self.close_requested:
                raise RuntimeFault("cancelled", "Session closed during retry") from error
            LOGGER.exception("Failed to restart Minecraft for %s", self.session_id)
            raise RuntimeFault("unavailable", "Minecraft restart failed. Inspect the host logs.") from error
        with self._state:
            self._check()
        if self.result:
            self._close_attempt()
            return self._terminal()
        return confirmation(accepted=True, attempt=self.number)

    def _terminal(self):
        return confirmation(accepted=False, terminal=True, status=self.result["status"],
                            reason=self.result["reason"], success=self.result["success"])

    def action(self, action):
        # Never queue an old world's commands behind a long restart.
        if not self._operation.acquire(blocking=False):
            raise RuntimeFault("invalid_action", "Another action or restart is in progress.")
        try:
            if self.close_requested or not self.attempt:
                raise RuntimeFault("not_ready", "Minecraft session is not running")
            retry = isinstance(action, dict) and action.get("id") == "retry"
            if retry:
                validate_action(action)
                # Catch a death event written since the last monitor poll.
                if self.attempt.result is None:
                    self.attempt.poll()
            with self._state:
                outcome = self._check()
                if self.result:
                    return self._terminal()
            if retry:
                if not outcome or outcome["reason"] != "death":
                    raise RuntimeFault("invalid_action", "You can retry only after death.")
                return self._retry()
            if not outcome:
                response = self.attempt.action(action)
                if not response["observation"]["terminal"]:
                    return response
                # Death may have been observed between checking and dispatch.
                with self._state:
                    self._check()
                    if self.result:
                        return self._terminal()
            raise RuntimeFault("invalid_action", 'You died. Send {"id":"retry"} to start from scratch.')
        finally:
            self._operation.release()

    def close(self):
        with self._state:
            self.close_requested = True
            self._stopping.set()
            self._cancel_startup()
        with self._operation:
            if self.closed:
                return
            if self._watcher.ident is not None:
                self._watcher.join()
            self._close_attempt()
            with self._state:
                self._check()
                self._finish("cancelled", "cancelled")
                self.closed = True
                self._state.notify_all()
            self.metadata.update(status="closed", closed_at=time.time(), cleanup_failed=self.cleanup_failed)
            try:
                atomic_json(self.directory / "result.json", self.result)
                atomic_json(self.directory / "session.json", self.metadata)
            except OSError:
                LOGGER.exception("Cannot save final state for %s", self.session_id)
                self.cleanup_failed = True

    # Keep one spectator stream across publisher changes. Frame sequence
    # numbers and archive filenames start over inside each attempt directory.
    @property
    def publisher(self):
        return self

    def frame(self):
        with self._state:
            attempt = self.attempt
        return attempt.publisher.frame() if attempt else None

    def wait_for_frame(self, after):
        previous = None
        while True:
            with self._state:
                self._state.wait_for(lambda: self.closed or self.attempt is not previous)
                if self.closed:
                    return None
                previous = self.attempt
            frame = previous.publisher.wait_for_frame(after)
            if frame is not None:
                return frame
            after = None
