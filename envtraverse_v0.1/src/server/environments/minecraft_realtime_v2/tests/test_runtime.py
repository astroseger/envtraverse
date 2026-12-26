"""Runtime integration tests use real sockets/files and a fake game backend."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

from minecraft_realtime_v2.catalog import list_tasks
from minecraft_realtime_v2.docker_backend import DockerBackend
from minecraft_realtime_v2.protocol import PROTOCOL_VERSION, RuntimeClient, RuntimeFault, decode_observation
from minecraft_realtime_v2.recording import FramePublisher, JsonlTail
from minecraft_realtime_v2.runtime import RuntimeServer, RuntimeService, SpectatorServer
from minecraft_realtime_v2.session import Session
from minecraft_realtime_v2.settings import Settings


def test_failed_client_is_detected_without_a_running_bridge(tmp_path, monkeypatch):
    from types import SimpleNamespace
    backend = DockerBackend(uuid4().hex, tmp_path, Settings(), accept_eula=True)
    calls = []
    def inspect(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout='{"Status":"running","ExitCode":0}\n'
                               '{"Status":"exited","ExitCode":1}\n')
    monkeypatch.setattr(subprocess, "run", inspect)
    with pytest.raises(RuntimeError, match="client failed.*exit code 1") as failure:
        backend.check_startup_containers([
            {"service": "server", "container_id": "server-id"},
            {"service": "client", "container_id": "client-id"}])
    assert str(tmp_path / "client-logs/launcher.log") in str(failure.value)
    assert calls == [["docker", "inspect", "--format", "{{json .State}}", "server-id", "client-id"]]


def test_running_containers_are_not_mistaken_for_startup_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace
    backend = DockerBackend(uuid4().hex, tmp_path, Settings(), accept_eula=True)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
        SimpleNamespace(stdout='{"Status":"running","ExitCode":0}\n'))
    backend.check_startup_containers([{"service": "client", "container_id": "client-id"}])

JPEG = b"\xff\xd8fake-complete-test-jpeg\xff\xd9"


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value


class FakeBackend:
    def __init__(self, session_id, directory, settings, *, accept_eula=False, network_name=None):
        self.session_id, self.settings = session_id, settings
        self.network_name = network_name
        self.actions, self.releases, self.stopped, self.sequence = [], 0, False, 0
        self.cancelled = threading.Event()
        self.state = {"session_id": session_id, "connected": True, "server_running": True,
                      "last_event_seq": 0, "counters": {"crafted": {}, "kills": {}, "disconnects": 0},
                      "player": {"inventory": [], "dimension": "minecraft:overworld"}}

    def start(self):
        return self.read_state()[0], self.frame()

    def frame(self, after=None):
        if after is not None:
            assert self.sequence == after
            self.cancelled.wait(0.02)
        self.sequence += 1
        return JPEG, self.sequence, time.time()

    def read_state(self):
        state = deepcopy(self.state)
        state["time_ms"] = time.time() * 1000
        return state, []

    def read_input_events(self):
        return []

    def action(self, action):
        self.actions.append(action)
        return {"accepted": True, "action_id": len(self.actions)}

    def release(self):
        self.releases += 1

    def stop(self):
        self.stopped = True


class FakeNetwork:
    def __init__(self, directory):
        self.name = "test-runtime-network-" + uuid4().hex
        self.created = self.closed = False
        self.creations = 0

    def create(self):
        if not self.created:
            self.creations += 1
            self.created = True
        return self.name

    def close(self):
        self.closed = True

    def metadata(self):
        return {"name": self.name, "created": self.created, "closed": self.closed}


def request(method, session_id, token, **kwargs):
    return {"version": PROTOCOL_VERSION, "method": method, "session_id": session_id,
            "owner_token": token, **kwargs}


def prepare_workspace(root, session_id):
    path = root / "run" / session_id / "run" / "agent_run"
    path.mkdir(parents=True)
    return path


def start(service, *, timeout=10):
    session_id, token = uuid4().hex, uuid4().hex
    workspace = prepare_workspace(service.run_root, session_id)
    response = service.dispatch(request("start", session_id, token, game_id=list_tasks()[0]["id"],
                                        settings={"minecraft_task_timeout_seconds": timeout}))
    return session_id, token, workspace, response


@pytest.fixture
def service(tmp_path):
    value = RuntimeService(tmp_path, backend_factory=FakeBackend, clock=Clock(),
                           network_factory=FakeNetwork)
    yield value
    value.shutdown()


def test_legacy_adapter_cannot_start_a_v2_session(service):
    legacy = request("start", uuid4().hex, uuid4().hex, game_id=list_tasks()[0]["id"], settings={})
    legacy["version"] = 1
    with pytest.raises(RuntimeFault, match="Unsupported protocol version"):
        service.dispatch(legacy)
    assert not service.sessions


def test_timeout_is_recorded_while_idle_and_next_action_is_terminal(service):
    sid, token, workspace, response = start(service)
    session = service.sessions[sid]
    assert decode_observation(response["observation"])[1] is False
    action = {"id": "key_down", "key": "w"}
    acknowledgment = service.dispatch(request("action", sid, token, action=action))
    assert json.loads(decode_observation(acknowledgment["observation"])[0]["action.json"])["accepted"]
    before = session.publisher.frame()[1]
    service.clock.value += 11
    session.poll()
    assert session.result["reason"] == "minecraft_task_timeout"
    assert session.result["status"] == "failed"
    assert session.backend.releases == 0
    assert session.backend.stopped is False
    # Capture continues after the latched deadline, without another action.
    deadline = time.monotonic() + 2
    while session.publisher.frame()[1] <= before and time.monotonic() < deadline:
        time.sleep(0.01)
    assert session.publisher.frame()[1] > before
    assert (workspace / "latest_frame.jpg").read_bytes() == JPEG
    session.backend.state["counters"]["crafted"]["minecraft:wooden_pickaxe"] = 1
    session.poll()
    assert session.result["status"] == "failed"
    terminal = service.dispatch(request("action", sid, token, action={"id": "key_up", "key": "w"}))
    files, ended = decode_observation(terminal["observation"])
    assert ended and json.loads(files["action.json"])["accepted"] is False
    assert session.backend.actions == [action]
    assert session.backend.releases == 1
    events = [json.loads(line) for line in (session.directory / "events.jsonl").read_text().splitlines()]
    assert sum(event["type"] == "timeout" for event in events) == 1
    saved = (session.directory / "result.json").read_bytes()
    service.dispatch(request("close", sid, token))
    assert session.closed_event.wait(3)
    assert (session.directory / "result.json").read_bytes() == saved


def test_goal_success_is_latched_and_independent_sessions_do_not_share_state(service):
    first, token, *_ = start(service)
    second, second_token, *_ = start(service)
    one, two = service.sessions[first], service.sessions[second]
    one.backend.state["counters"]["crafted"]["minecraft:wooden_pickaxe"] = 1
    one.poll()
    assert one.result["success"] is True
    verdict = json.loads((one.directory / "verdict_state.json").read_text())
    assert verdict["state"]["counters"]["crafted"]["minecraft:wooden_pickaxe"] == 1
    assert verdict["state_age_seconds"] < 1
    assert two.result is None
    response = service.dispatch(request("action", second, second_token, action={"id": "key_down", "key": "w"}))
    assert not decode_observation(response["observation"])[1]
    assert len(two.backend.actions) == 1 and not one.backend.actions
    service.clock.value += 99
    one.poll()
    assert one.result["success"] is True
    with pytest.raises(RuntimeFault, match="another manager"):
        service.dispatch(request("close", second, uuid4().hex))
    assert not two.closed
    with pytest.raises(RuntimeFault, match="already been started"):
        service.dispatch(request("start", second, second_token, game_id=list_tasks()[0]["id"], settings={}))


def test_multiple_sessions_start_concurrently_by_default(service):
    barrier = threading.Barrier(4)

    class ConcurrentBackend(FakeBackend):
        def start(self):
            # Every backend must enter startup before any can finish it.
            barrier.wait(timeout=3)
            return super().start()

    service.backend_factory = ConcurrentBackend
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: start(service), range(4)))
    assert len({result[0] for result in results}) == 4
    assert all(session.started and not session.closed for session in service.sessions.values())
    assert service.network.creations == 1


def test_next_session_starts_while_acknowledged_cleanup_continues(service):
    sid, token, *_ = start(service)
    session = service.sessions[sid]
    entered, finish = threading.Event(), threading.Event()
    stop = session.backend.stop

    def slow_stop():
        entered.set()
        finish.wait(5)
        stop()

    session.backend.stop = slow_stop
    service.dispatch(request("close", sid, token))
    assert entered.wait(1)
    results, errors = [], []

    def next_start():
        try:
            results.append(start(service))
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=next_start)
    thread.start()
    try:
        thread.join(1)
        assert not thread.is_alive()
        assert not errors
        assert len(results) == 1
        assert not session.closed
        assert not service.sessions[results[0][0]].closed
    finally:
        finish.set()
        thread.join(3)
    assert session.closed_event.wait(3)
    assert session.backend.stopped


def test_failed_cleanup_is_recorded_without_blocking_other_sessions(service):
    sid, token, *_ = start(service)
    session = service.sessions[sid]

    def fail_stop():
        raise RuntimeError("Docker daemon unavailable")

    session.backend.stop = fail_stop
    service.dispatch(request("close", sid, token))
    assert session.closed_event.wait(3)
    assert session.cleanup_failed
    next_sid, *_ = start(service)
    assert service.sessions[next_sid].started
    assert not service.sessions[next_sid].cleanup_failed
    assert session.cleanup_failed
    metadata = json.loads((session.directory / "session.json").read_text())
    assert metadata["cleanup_error"] == "RuntimeError"
    events = [json.loads(line) for line in (session.directory / "events.jsonl").read_text().splitlines()]
    assert any(event["type"] == "session_closed" and event["data"]["cleanup_error"] == "RuntimeError"
               for event in events)


def test_close_during_backend_startup_cancels_and_cleans_session(service):
    entered = threading.Event()

    class SlowBackend(FakeBackend):
        def start(self):
            entered.set()
            if not self.cancelled.wait(3):
                raise RuntimeError("Test startup cancellation timed out")
            raise RuntimeError("Minecraft startup was cancelled")

    service.backend_factory = SlowBackend
    sid, token = uuid4().hex, uuid4().hex
    prepare_workspace(service.run_root, sid)
    errors = []

    def slow_start():
        try:
            service.dispatch(request("start", sid, token, game_id=list_tasks()[0]["id"], settings={}))
        except RuntimeFault as error:
            errors.append(error.code)

    thread = threading.Thread(target=slow_start)
    thread.start()
    try:
        assert entered.wait(1)
        with pytest.raises(RuntimeFault) as wrong_owner:
            service.dispatch(request("close", sid, uuid4().hex))
        assert wrong_owner.value.code == "not_owner"
        session = service.sessions[sid]
        assert not session.backend.cancelled.is_set()
        assert service.dispatch(request("close", sid, token)) == {"closed": True}
        thread.join(3)
        assert not thread.is_alive()
        assert errors == ["start_failed"]
        assert session.closed_event.wait(3)
        assert session.backend.cancelled.is_set()
        assert session.backend.stopped
        assert not session.cleanup_failed
        assert json.loads((session.directory / "result.json").read_text())["reason"] == "startup_failed"
        assert service.dispatch(request("close", sid, token)) == {"closed": True}
    finally:
        if sid in service.sessions:
            service.close_session(service.sessions[sid])
        thread.join(3)


def test_unknown_close_is_a_tombstone_for_only_that_owner(service):
    sid, token, other_owner = uuid4().hex, uuid4().hex, uuid4().hex
    prepare_workspace(service.run_root, sid)
    service.dispatch(request("close", sid, token))
    with pytest.raises(RuntimeFault) as cancelled:
        service.dispatch(request("start", sid, token, game_id=list_tasks()[0]["id"], settings={}))
    assert cancelled.value.code == "cancelled"
    # Unknown close has no authority to cancel another owner's later start.
    response = service.dispatch(request("start", sid, other_owner, game_id=list_tasks()[0]["id"], settings={}))
    assert response["session_id"] == sid
    with pytest.raises(RuntimeFault) as refused:
        service.dispatch(request("close", sid, token))
    assert refused.value.code == "not_owner"


def test_startup_failure_records_error_and_releases_owned_backend(service):
    class BrokenBackend(FakeBackend):
        def start(self):
            raise RuntimeError("private Docker details")
    service.backend_factory = BrokenBackend
    sid, token = uuid4().hex, uuid4().hex
    prepare_workspace(service.run_root, sid)
    with pytest.raises(RuntimeFault, match="inspect host run_mc logs") as error:
        service.dispatch(request("start", sid, token, game_id=list_tasks()[0]["id"], settings={}))
    assert "private Docker details" not in str(error.value)
    session = service.sessions[sid]
    assert session.closed_event.wait(3)
    assert session.backend.stopped
    assert json.loads((session.directory / "result.json").read_text())["reason"] == "startup_failed"


def test_frame_publication_replaces_symlink_without_following_and_anchors_workspace(tmp_path):
    sid = uuid4().hex
    workspace = prepare_workspace(tmp_path, sid)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("do not change")
    (workspace / "latest_frame.jpg").symlink_to(outside)
    publisher = FramePublisher(tmp_path, sid, artifacts, 1)
    previous_umask = os.umask(0o077)
    try:
        assert publisher.publish(JPEG, 1, 123, now=0)
        assert outside.read_text() == "do not change"
        assert not (workspace / "latest_frame.jpg").is_symlink()
        assert (workspace / "latest_frame.jpg").stat().st_mode & 0o777 == 0o644
        assert not publisher.publish(JPEG, 1, 123, now=0.1)
        publisher.publish(JPEG, 2, 124, now=0.1)
        publisher.publish(JPEG, 3, 125, now=1.1)
        assert len(list((artifacts / "frames").glob("*.jpg"))) == 2
        moved = workspace.with_name("old_workspace")
        workspace.rename(moved)
        workspace.symlink_to(tmp_path, target_is_directory=True)
        publisher.publish(JPEG, 4, 126, now=2.1)
        assert (moved / "latest_frame.jpg").read_bytes() == JPEG
        assert not (tmp_path / "latest_frame.jpg").exists()
    finally:
        os.umask(previous_umask)
        publisher.close()


def test_frame_publication_rejects_symlink_workspace(tmp_path):
    sid = uuid4().hex
    workspace = prepare_workspace(tmp_path, sid)
    workspace.rmdir()
    workspace.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        FramePublisher(tmp_path, sid, tmp_path, 1)


def test_jsonl_tail_waits_for_complete_lines(tmp_path):
    path = tmp_path / "events.jsonl"
    reader = JsonlTail(path)
    assert reader.read() == []
    path.write_text('{"seq":1}\n{"seq":')
    assert reader.read() == [{"seq": 1}]
    with path.open("a") as out:
        out.write('2}\n')
    assert reader.read() == [{"seq": 2}]
    assert reader.read() == []


def test_jsonl_tail_retries_a_failed_batch_without_skipping_events(tmp_path):
    path = tmp_path / "events.jsonl"
    reader = JsonlTail(path)
    path.write_text('{"seq":1}\nbroken\n')
    with pytest.raises(ValueError):
        reader.read()
    path.write_text('{"seq":1}\n{"seq":2}\n')
    assert reader.read() == [{"seq": 1}, {"seq": 2}]


def test_bridge_wait_is_long_only_for_actions(tmp_path, monkeypatch):
    backend = DockerBackend(uuid4().hex, tmp_path, Settings(), accept_eula=True)
    calls = []

    def record(path, data=None, *, timeout=2):
        calls.append((path, timeout))
        return b"{}", {}

    backend.url = "http://localhost"
    monkeypatch.setattr(backend, "request", record)
    backend.action({"id": "release_all"})
    backend.release()
    assert calls == [("/action", 300), ("/release", 2)]


def test_temporary_telemetry_errors_do_not_end_play_and_fresh_state_resets_grace(service, monkeypatch):
    monkeypatch.setattr(Session, "_monitor", lambda self: None)
    sid, *_ = start(service, timeout=3600)
    session = service.sessions[sid]
    read = session.backend.read_state

    def failed():
        raise OSError("disk offline")

    session.backend.read_state = failed
    service.clock.value += 599
    session.poll()
    assert not session.action({"id": "release_all"})["observation"]["terminal"]
    session.backend.read_state = read
    session.poll()
    stale, _ = read()
    stale["time_ms"] -= 10_000
    session.backend.read_state = lambda: (stale, [])
    service.clock.value += 599
    session.poll()
    assert session.result is None
    session.backend.read_state = failed
    service.clock.value += 1
    session.poll()
    assert session.result["reason"] == "telemetry_unavailable"
    session.backend.read_state = read
    assert session.action({"id": "release_all"})["observation"]["terminal"]
    assert len(session.backend.actions) == 1


@pytest.mark.parametrize("blocked", ["read_state", "read_input_events", "mirror_event"])
def test_blocked_monitor_does_not_delay_input_or_extend_deadline(service, monkeypatch, blocked):
    monkeypatch.setattr(Session, "_monitor", lambda self: None)
    sid, *_ = start(service)
    session = service.sessions[sid]
    entered, resume = threading.Event(), threading.Event()
    state, _ = session.backend.read_state()

    def wait(value):
        entered.set()
        assert resume.wait(5)
        return value

    if blocked == "mirror_event":
        event = {"seq": 1, "session_id": sid, "type": "join"}
        session.backend.read_state = lambda: (state, [event])
        session.events.append = lambda event: wait(None)
    elif blocked == "read_state":
        state["counters"]["crafted"]["minecraft:wooden_pickaxe"] = 1
        session.backend.read_state = lambda: wait((state, []))
    else:
        session.backend.read_input_events = lambda: wait([])

    action = {"id": "key_down", "key": "w"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        poll = pool.submit(session.poll)
        try:
            assert entered.wait(1)
            assert not pool.submit(session.action, action).result(timeout=1)["observation"]["terminal"]
            service.clock.value += 10
            assert pool.submit(session.action, action).result(timeout=1)["observation"]["terminal"]
        finally:
            resume.set()
        poll.result(timeout=1)
    assert session.backend.actions == [action]
    assert session.result["reason"] == "minecraft_task_timeout"


def test_only_monitor_observes_goals_and_preserves_terminal_result(service, monkeypatch):
    monkeypatch.setattr(Session, "_monitor", lambda self: None)
    sid, *_ = start(service)
    session = service.sessions[sid]
    session.backend.state["counters"]["crafted"]["minecraft:wooden_pickaxe"] = 1
    action = {"id": "release_all"}
    assert not session.action(action)["observation"]["terminal"]
    session.poll()
    assert session.result["success"]
    assert session.action(action)["observation"]["terminal"]
    assert session.backend.actions == [action]


def test_close_ignores_late_snapshot_after_a_blocked_read(service, monkeypatch):
    monkeypatch.setattr(Session, "_monitor", lambda self: None)
    sid, *_ = start(service)
    session = service.sessions[sid]
    entered, resume = threading.Event(), threading.Event()
    state, _ = session.backend.read_state()
    state["counters"]["crafted"]["minecraft:wooden_pickaxe"] = 1

    def read():
        entered.set()
        assert resume.wait(5)
        return state, []

    session.backend.read_state = read
    with ThreadPoolExecutor(max_workers=1) as pool:
        poll = pool.submit(session.poll)
        try:
            assert entered.wait(1)
            service.close_session(session)
            assert session.closed_event.wait(2)
        finally:
            resume.set()
        poll.result(timeout=1)
    assert session.result["status"] == "cancelled"
    assert session.last_state["counters"]["crafted"] == {}


def test_input_timeout_does_not_end_game_or_replay_input(service):
    sid, *_ = start(service)
    session = service.sessions[sid]
    apply = session.backend.action

    def delayed_ack(action):
        apply(action)
        raise TimeoutError()

    session.backend.action = delayed_ack
    action = {"id": "key_down", "key": "w"}
    with pytest.raises(RuntimeFault) as fault:
        session.action(action)
    assert fault.value.code == "input_unknown"
    assert json.loads((session.directory / "actions.jsonl").read_text())["delivery"] == "unknown"
    session.backend.action = apply
    assert not session.action({"id": "release_all"})["observation"]["terminal"]
    assert session.backend.actions == [action, {"id": "release_all"}]


def test_recording_errors_do_not_reject_applied_input_or_lose_verdict(service, monkeypatch):
    monkeypatch.setattr(Session, "_monitor", lambda self: None)
    sid, *_ = start(service)
    session = service.sessions[sid]

    def failed():
        raise OSError("disk offline")

    session.backend.read_input_events = failed
    session.actions.path = session.directory  # Opening a directory for append fails.
    session.events.path = session.directory
    session.poll()
    assert not session.action({"id": "release_all"})["observation"]["terminal"]
    assert len(session.backend.actions) == 1
    output = session.directory / "result.json"
    output.mkdir()
    session.backend.state["counters"]["crafted"]["minecraft:wooden_pickaxe"] = 1
    session.poll()
    assert session.result["success"]
    output.rmdir()
    session.poll()
    assert json.loads(output.read_text()) == session.result


def test_archival_failure_does_not_interrupt_live_frames(tmp_path):
    publisher = FramePublisher(tmp_path, uuid4().hex, tmp_path, 1, publish_to_workspace=False)
    publisher.frames.rmdir()
    assert publisher.publish(JPEG, 1, 123, now=0)
    assert publisher.frame() == (JPEG, 1, 123)
    publisher.frames.mkdir()
    assert publisher.publish(JPEG, 2, 124, now=1)
    assert (publisher.frames / "000000000002.jpg").read_bytes() == JPEG


def test_capture_needs_a_new_frame_to_reset_grace(service, monkeypatch):
    # Drive the capture loop on this thread, advancing the same clock as the evaluator.
    capture = Session._capture
    monkeypatch.setattr(Session, "_capture", lambda self: None)
    monkeypatch.setattr(Session, "_monitor", lambda self: None)
    sid, *_ = start(service, timeout=3600)
    session = service.sessions[sid]
    frames = iter([(599, None), (0, 2), (599, 2), (1, None)])
    checks = []

    def fetch(after):
        checks.append(session.result)
        step = next(frames, None)
        if step is None:
            session.stop_event.set()
            return JPEG, 3, time.time()
        elapsed, sequence = step
        service.clock.value += elapsed
        if sequence is None:
            raise OSError("frame unavailable")
        return JPEG, sequence, time.time()

    session.backend.frame = fetch
    capture(session)
    assert checks[:-1] == [None] * 4
    assert checks[-1]["reason"] == "capture_unavailable"


def test_spectator_waits_for_new_frames_and_wakes_on_close(tmp_path):
    publisher = FramePublisher(tmp_path, uuid4().hex, tmp_path, 0, publish_to_workspace=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            publisher.publish(JPEG, 1, 10)
            assert publisher.wait_for_frame(None) == (JPEG, 1, 10)
            pending = pool.submit(publisher.wait_for_frame, 1)
            assert not publisher.publish(JPEG, 1, 11)
            assert not pending.done()
            publisher.publish(JPEG, 3, 12)
            assert pending.result(timeout=1) == (JPEG, 3, 12)
            pending = pool.submit(publisher.wait_for_frame, 3)
        finally:
            publisher.close()
        assert pending.result(timeout=1) is None


def test_unix_protocol_and_spectator_are_independent(service, tmp_path):
    socket_path = tmp_path / "runtime.sock"
    unix = RuntimeServer(socket_path, service)
    viewer = SpectatorServer(("127.0.0.1", 0), service)
    for server in (unix, viewer):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        sid, token = uuid4().hex, uuid4().hex
        prepare_workspace(service.run_root, sid)
        client = RuntimeClient(socket_path, timeout=3)
        client.call("start", session_id=sid, owner_token=token, game_id=list_tasks()[0]["id"], settings={})
        base = f"http://127.0.0.1:{viewer.server_port}"
        with urlopen(base + "/") as response:
            assert f"/sessions/{sid}/view".encode() in response.read()
        with urlopen(base + "/sessions.json") as response:
            assert json.loads(response.read())["sessions"][0]["session_id"] == sid
        with urlopen(base + f"/sessions/{sid}/frame.jpg") as response:
            assert response.read() == JPEG
        with urlopen(base + f"/sessions/{sid}/stream.mjpg", timeout=2) as response:
            sequences = []
            for _ in range(2):
                assert response.readline() == b"--frame\r\n"
                headers = dict(line.decode().strip().split(": ", 1)
                               for line in iter(response.readline, b"\r\n"))
                sequences.append(int(headers["X-Frame-Sequence"]))
                assert response.read(int(headers["Content-Length"]) + 2) == JPEG + b"\r\n"
            assert sequences[1] > sequences[0]
        with urlopen(base + f"/sessions/{sid}/view") as response:
            assert b"Read-only" in response.read()
        with pytest.raises(HTTPError) as error:
            urlopen(Request(base + f"/sessions/{sid}/input", data=b"{}"))
        assert error.value.code == 405
        assert not service.sessions[sid].backend.actions
        client.call("close", session_id=sid, owner_token=token)
        assert service.sessions[sid].closed_event.wait(3)
    finally:
        for server in (unix, viewer):
            server.shutdown()
            server.server_close()


def test_startup_cancellation_reaps_compose_process_before_cleanup(tmp_path, monkeypatch):
    backend = DockerBackend(uuid4().hex, tmp_path, Settings(), accept_eula=True)
    real_popen = subprocess.Popen
    children, errors = [], []
    launched = threading.Event()
    def start_long_command(*args, **kwargs):
        child = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
        children.append(child)
        launched.set()
        return child
    monkeypatch.setattr(subprocess, "Popen", start_long_command)
    def startup():
        try:
            backend.command("up", cancellable=True, timeout=30)
        except RuntimeError as error:
            errors.append(str(error))
    thread = threading.Thread(target=startup)
    thread.start()
    assert launched.wait(2)
    backend.cancelled.set()
    thread.join(3)
    assert not thread.is_alive()
    assert errors == ["Minecraft startup was cancelled"]
    assert children[0].poll() is not None
