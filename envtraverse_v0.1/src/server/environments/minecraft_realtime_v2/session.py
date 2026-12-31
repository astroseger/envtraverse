"""One continuously running game, independent of EnvTraverse action cadence."""
from __future__ import annotations

import logging
import hashlib
import json
from pathlib import Path
import threading
import time

from .actions import validate_action
from .catalog import CATALOG_SCHEMA_VERSION
from .description import environment_description
from .docker_backend import DockerBackend
from .evaluator import TaskEvaluator
from .game.bridge.capture import MAX_CAPTURE_FPS
from .protocol import RuntimeFault, observation
from .recording import FramePublisher, JsonlLog, atomic_json
from .resources import MEMORY_FRAME_PATH, WORKSPACE_FRAME_PATH, frame_volume, parse_resource_context
from .settings import UNAVAILABLE_TIMEOUT_SECONDS

LOGGER = logging.getLogger(__name__)


class Session:
    def __init__(self, *, session_id: str, owner_token: str, task: dict, settings,
                 run_root: Path, directory: Path, accept_eula: bool = False,
                 backend_factory=DockerBackend, clock=time.monotonic, viewer_url: str | None = None,
                 resources: dict | None = None, evaluator_factory=TaskEvaluator):
        self.session_id, self.owner_token = session_id, owner_token
        self.task, self.settings, self.directory = task, settings, directory
        self.clock, self.viewer_url = clock, viewer_url
        self.resources = parse_resource_context(resources, session_id=session_id)
        volume = frame_volume(self.resources)
        self.latest_frame_path = MEMORY_FRAME_PATH if volume is not None else WORKSPACE_FRAME_PATH
        # Only guard the shared game state with lock. File reads and input
        # delivery have independent serialization and may block for seconds.
        self.lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._action_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.startup_done = threading.Event()
        self.closed_event = threading.Event()
        self.closing = self.closed = self.started = False
        self.close_requested = False
        self.cleanup_failed = False
        self.evaluator_factory = evaluator_factory
        self.evaluator = None
        self.last_state = None
        self.result = None
        self._pending_verdict = {}
        self._pending_result_event = None
        self._telemetry_failed = self._input_log_failed = False
        self.action_sequence = 0
        self.threads = []
        self.events = JsonlLog(directory / "events.jsonl")
        self.actions = JsonlLog(directory / "actions.jsonl")
        self.publisher = FramePublisher(run_root, session_id, directory, settings.record_fps,
                                        publish_to_workspace=volume is None)
        try:
            backend_options = {"frame_volume": volume} if volume is not None else {}
            self.backend = backend_factory(session_id, directory, settings, accept_eula=accept_eula, **backend_options)
        except BaseException:
            self.publisher.close()
            raise
        self.metadata = {"session_id": session_id, "task_id": task["id"], "task": task,
                         "catalog_schema_version": CATALOG_SCHEMA_VERSION,
                         "task_sha256": hashlib.sha256(json.dumps(task, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                         "settings": settings.to_dict(), "created_at": time.time(),
                         "viewer_url": viewer_url, "status": "starting",
                         "latest_frame_path": self.latest_frame_path, "resources": self.resources}
        atomic_json(directory / "session.json", self.metadata)

    def event(self, kind: str, **data):
        self.events.append({"type": kind, "time": time.time(), "session_id": self.session_id, "data": data})

    def _latch_result(self, value: dict | None):
        """Called with the state lock held. The monitor or close persists it."""
        if value is not None and self.result is None:
            self.result = {**value, "session_id": self.session_id, "finished_at": time.time()}
            state_time = None if self.last_state is None else self.last_state.get("time_ms", 0) / 1000
            self._pending_verdict["verdict_state.json"] = {
                "recorded_at": time.time(), "state": self.last_state,
                "state_age_seconds": None if state_time is None else max(0, time.time() - state_time)}
            self._pending_verdict["result.json"] = self.result
            reason = value.get("reason")
            kind = ("timeout" if reason == "minecraft_task_timeout" else
                    "goal_achieved" if value.get("success") else "task_finished")
            self._pending_result_event = {"type": kind, "time": self.result["finished_at"],
                                          "session_id": self.session_id, "data": value}
            # Timeout only latches the task result. It deliberately neither
            # pauses Minecraft nor releases keys, nor pushes a server update.

    def _persist_verdict(self):
        with self.lock:
            if not self._pending_verdict:
                return
            files, self._pending_verdict = self._pending_verdict, {}
            event, self._pending_result_event = self._pending_result_event, None
        for name, data in files.items():
            try:
                atomic_json(self.directory / name, data)
            except OSError:
                with self.lock:
                    self._pending_verdict[name] = data
                if event or self.closing:
                    LOGGER.warning("Could not save %s for %s", name, self.session_id, exc_info=True)
        if event:
            self.events.append(event)

    def start(self):
        try:
            if self.close_requested or self.closing:
                raise RuntimeError("Session closed before startup")
            baseline, frame = self.backend.start()
            self.publisher.publish(*frame)
            with self.lock:
                if self.closing:
                    raise RuntimeError("Session closed during startup")
                self.evaluator = self.evaluator_factory(
                    self.task, baseline, self.settings.minecraft_task_timeout_seconds, clock=self.clock)
                self.last_state = baseline
                self.started = True
                self.metadata.update(status="running", ready_at=time.time(),
                                     minecraft_session_id=baseline.get("session_id"))
                atomic_json(self.directory / "session.json", self.metadata)
                atomic_json(self.directory / "initial_state.json", baseline)
                for event in getattr(self.backend, "startup_events", []):
                    self.events.append({"source": "minecraft", **event})
                self.event("task_started", task_id=self.task["id"],
                           minecraft_task_timeout_seconds=self.settings.minecraft_task_timeout_seconds)
            for name, target in (("frames", self._capture), ("evaluation", self._monitor)):
                thread = threading.Thread(target=target, name=f"mc-{name}-{self.session_id[:8]}", daemon=True)
                self.threads.append(thread)
                thread.start()
            return {"session_id": self.session_id,
                    "environment_description": environment_description(self.task, self.settings,
                                                                       latest_frame_path=self.latest_frame_path),
                    "observation": observation({"ready.json": '{"ready":true}\n'})}
        except BaseException:
            with self.lock:
                self._latch_result({"task_id": self.task["id"], "status": "error", "success": False,
                                    "reason": "startup_failed", "elapsed_seconds": 0})
            self._persist_verdict()
            raise
        finally:
            self.startup_done.set()

    def _capture(self):
        sequence = self.publisher.frame()[1]  # Startup already published one frame.
        last_success = self.clock()
        retrying = False
        while not self.stop_event.is_set():
            try:
                frame = self.backend.frame(after=sequence)
                if self.publisher.publish(*frame):
                    sequence = frame[1]
                    last_success = self.clock()
                    retrying = False
                    continue
                # Older custom bridges may ignore "after" and return immediately.
                self.stop_event.wait(1 / MAX_CAPTURE_FPS)
            except Exception:
                if not retrying:
                    LOGGER.warning("Live capture interrupted for %s, retrying", self.session_id, exc_info=True)
                    retrying = True
                self.stop_event.wait(0.1)
            if self.clock() - last_success >= UNAVAILABLE_TIMEOUT_SECONDS:
                with self.lock:
                    if not self.closing:
                        self._latch_result(self.evaluator.invalidate("capture_unavailable"))

    def _monitor(self):
        while not self.stop_event.is_set():
            self.poll()
            self.stop_event.wait(0.1)

    def poll(self):
        """The monitor owns both file cursors. Tests may also poll explicitly."""
        with self._poll_lock:
            with self.lock:
                if not self.started or self.closing:
                    return
                self._latch_result(self.evaluator.tick())
            try:
                state, events = self.backend.read_state()
                snapshot_time = state["time_ms"] / 1000
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                if not self._telemetry_failed:
                    LOGGER.warning("Telemetry interrupted for %s, retrying", self.session_id, exc_info=True)
                self._telemetry_failed = True
                with self.lock:
                    if self.closing:
                        return
                    self._latch_result(self.evaluator.telemetry_unavailable())
            else:
                with self.lock:
                    if self.closing:
                        return
                    fresh = abs(time.time() - snapshot_time) < 5
                    self.last_state = state
                    self._latch_result(self.evaluator.observe(state, events=events, fresh=fresh))
                if not fresh and not self._telemetry_failed:
                    LOGGER.warning("Stale telemetry for %s, waiting for fresh state", self.session_id)
                self._telemetry_failed = not fresh
                for event in events:
                    self.events.append({"source": "minecraft", **event})
            self._persist_verdict()
            # Input history is for replay only and cannot invalidate scoring.
            try:
                for event in self.backend.read_input_events():
                    self.actions.append({"source": "bridge", **event})
                self._input_log_failed = False
            except (OSError, ValueError, RuntimeError):
                if not self._input_log_failed:
                    LOGGER.warning("Could not copy input history for %s", self.session_id, exc_info=True)
                self._input_log_failed = True

    def action(self, action: dict):
        # Validate the complete action before touching input.
        action = validate_action(action, width=self.settings.width, height=self.settings.height)
        with self._action_lock:
            with self.lock:
                if not self.started or self.closing:
                    raise RuntimeFault("not_ready", "Minecraft session is not running")
                # A blocked monitor must never allow input after the task deadline.
                self._latch_result(self.evaluator.tick())
                result = self.result
            if result is not None:
                try:
                    self.backend.release()
                    self.actions.append({"type": "release_all", "source": "runtime", "time": time.time(),
                                         "reason": "terminal_observed"})
                except Exception:
                    LOGGER.exception("Could not release terminal session controls: %s", self.session_id)
                return {"observation": observation({"action.json": json.dumps({
                    "accepted": False, "terminal": True, "status": result["status"],
                    "reason": result["reason"], "success": result["success"]}) + "\n"}, terminal=True)}
            self.action_sequence += 1
            action_id = self.action_sequence
            requested_at = time.time()
            try:
                acknowledgment = self.backend.action(action)
            except Exception as error:
                self.actions.append({"action_id": action_id, "action": action, "requested_at": requested_at,
                                     "accepted": False, "delivery": "unknown"})
                raise RuntimeFault("input_unknown", "Minecraft input delivery is unknown. Do not blindly retry it.") from error
            self.actions.append({"action_id": action_id, "action": action, "requested_at": requested_at,
                                 "accepted_at": time.time(), "accepted": True, "bridge": acknowledgment})
            return {"observation": observation({"action.json": json.dumps({
                "accepted": True, "action_id": action_id}) + "\n"})}

    def close(self):
        with self._action_lock, self.lock:
            if self.closing:
                return
            self.closing = True
            self.stop_event.set()
            cancelled = getattr(self.backend, "cancelled", None)
            if cancelled is not None:
                cancelled.set()
        # Startup may still be inside docker compose up; it must finish before
        # teardown so a late startup cannot recreate containers after down.
        self.startup_done.wait()
        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(timeout=5)
        with self.lock:
            if self.evaluator is not None:
                self._latch_result(self.evaluator.cancel())
        self._persist_verdict()
        cleanup_error = None
        try:
            self.backend.stop()
        except Exception as error:
            LOGGER.exception("Docker cleanup failed for %s", self.session_id)
            cleanup_error = type(error).__name__
        finally:
            self.publisher.close()
            self._persist_verdict()
            with self.lock:
                self.closed = True
                self.metadata.update(status="closed", closed_at=time.time(), cleanup_error=cleanup_error)
            try:
                atomic_json(self.directory / "session.json", self.metadata)
            except OSError as error:
                LOGGER.exception("Could not save session metadata for %s", self.session_id)
                cleanup_error = cleanup_error or type(error).__name__
            self.cleanup_failed = cleanup_error is not None or bool(self._pending_verdict)
            self.event("session_closed", cleanup_error=cleanup_error)
            self.closed_event.set()
