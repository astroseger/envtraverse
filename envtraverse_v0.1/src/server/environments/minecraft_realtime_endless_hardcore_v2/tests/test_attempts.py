"""Exercise repeated attempts with real session threads, files and a fake world."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
import time
from uuid import uuid4

import pytest

from environments.minecraft_realtime_v2.protocol import RuntimeFault, decode_observation
from environments.minecraft_realtime_endless_hardcore_v2.runtime import RuntimeService


class Network:
    def __init__(self, directory):
        self.name = "test-minecraft"

    def create(self):
        pass

    def close(self):
        pass


class World:
    def __init__(self, key, directory, settings, *, frame_volume=None, **options):
        self.key, self.seed, self.volume = key, settings.seed, frame_volume
        self.state = {"session_id": key, "connected": True, "player": {"alive": True, "inventory": []},
                      "counters": {"deaths": 0, "kills": {}, "disconnects": 0}}
        self.cancelled = threading.Event()
        self.stopped = False
        self.actions = []
        self.events = []

    def start(self):
        return self.read_state()[0], self.frame()

    def frame(self, after=None):
        if after:
            self.cancelled.wait(.02)
        return b"\xff\xd8" + self.key.encode() + b"\xff\xd9", (after or 0) + 1, time.time()

    def read_state(self):
        events, self.events = self.events, []
        return dict(deepcopy(self.state), time_ms=time.time() * 1000), events

    def read_input_events(self):
        return []

    def action(self, action):
        self.actions.append(action)
        return {"accepted": True}

    def release(self):
        pass

    def stop(self):
        self.stopped = True


@pytest.fixture
def runtime(tmp_path):
    now = [100.]
    service = RuntimeService(tmp_path, backend_factory=World, network_factory=Network, clock=lambda: now[0])
    service.now = now
    yield service
    service.shutdown()


def start(service, *, seed_mode="fixed", ram=False):
    key = uuid4().hex
    resources = None
    if ram:
        resources = {"session_id": key, "mem_disk_mounts": [
            {"volume": f"envtraverse-mem-{key}-0", "mount": "/latest_frame", "size_bytes": 10_000_000}]}
    else:
        (service.run_root / "run" / key / "run/agent_run").mkdir(parents=True)
    service.start(key, uuid4().hex, "kill_three_spiders",
                  {"minecraft_task_timeout_seconds": 10, "seed": 52, "seed_mode": seed_mode}, resources)
    return service.sessions[key]


def die(session):
    attempt = session.attempt
    attempt.backend.state["counters"]["deaths"] = 1
    attempt.poll()
    assert attempt.result["reason"] == "death"
    assert not (session.directory / "result.json").exists()


def response(session, action):
    files, terminal = decode_observation(session.action(action)["observation"])
    return json.loads(files["action.json"]), terminal


RETRY = {"id": "retry"}
MOVE = {"id": "key_down", "key": "w"}


@pytest.mark.parametrize("mode,ram", [("fixed", False), ("sequence", True)])
def test_many_attempts_one_deadline_and_no_accumulated_credit(runtime, mode, ram):
    session = start(runtime, seed_mode=mode, ram=ram)
    with pytest.raises(RuntimeFault, match="only after death"):
        session.action(RETRY)
    first = session.attempt.backend
    for number in range(1, 4):
        previous = session.attempt
        old = previous.backend
        assert old.seed == (52 if mode == "fixed" else 51 + number)
        old.state["counters"]["kills"]["minecraft:spider"] = 2
        previous.poll()
        assert previous.result is None
        die(session)
        for action in [MOVE, {"id": "release_all"}, {"id": "mouse_click", "button": "left"}, {"id": "retry", "x": 1}]:
            with pytest.raises(RuntimeFault) as exc:
                session.action(action)
            assert exc.value.code == "invalid_action"
        assert old.actions == []
        runtime.now[0] += 2
        assert response(session, RETRY) == ({"accepted": True, "attempt": number + 1}, False)
        assert old.stopped and previous.closed
        assert session.attempt.backend.key != old.key
        assert session.attempt.backend.volume == first.volume
        assert session.attempt.evaluator.deadline == 110
        assert session.attempt.backend.key.encode() in session.publisher.frame()[0]
        assert (previous.directory / "result.json").is_file()
        assert (previous.directory / "frames/000000000001.jpg").is_file()
    session.attempt.backend.state["counters"]["kills"]["minecraft:spider"] = 3
    session.attempt.poll()
    result, terminal = response(session, MOVE)
    assert terminal and result["success"] and not result["accepted"]
    assert session.result["elapsed_seconds"] == 6 and session.result["attempts"] == 4
    assert response(session, RETRY)[1] and session.number == 4


def test_death_event_beats_goal_even_with_lagging_snapshot(runtime):
    session = start(runtime)
    world = session.attempt.backend
    world.events = [{"session_id": world.key, "seq": 1, "type": "death"},
                    {"session_id": world.key, "seq": 2, "type": "kill",
                     "data": {"credited_to_player": True, "entity_type": "minecraft:spider"}}]
    world.state["counters"]["kills"] = {"minecraft:spider": 3}
    session.attempt.poll()
    assert session.attempt.result["reason"] == "death"
    with pytest.raises(RuntimeFault, match="retry"):
        session.action(MOVE)


def test_deadline_keeps_running_while_waiting_for_retry(runtime):
    session = start(runtime)
    die(session)
    runtime.now[0] = 110
    path = session.directory / "result.json"
    deadline = time.monotonic() + 3
    while not path.exists():
        assert time.monotonic() < deadline
        time.sleep(.02)
    assert json.loads(path.read_text())["reason"] == "minecraft_task_timeout"
    assert response(session, RETRY)[1] and session.number == 1


def test_disconnect_is_terminal_and_cannot_be_retried(runtime):
    session = start(runtime)
    session.attempt.backend.state["connected"] = False
    session.attempt.poll()
    result, terminal = response(session, RETRY)
    assert terminal and result["reason"] == "player_disconnected"
    assert session.result["status"] == "invalid" and session.number == 1


@pytest.mark.parametrize("stop", ["timeout", "close", "continue"])
def test_no_queued_input_or_orphans_during_restart(runtime, stop):
    starting, proceed = threading.Event(), threading.Event()

    class SlowWorld(World):
        def start(self):
            if self.seed == 53:
                starting.set()
                while not proceed.wait(.02):
                    if self.cancelled.is_set():
                        raise RuntimeError("cancelled")
            return super().start()

    runtime.backend_factory = SlowWorld
    session = start(runtime, seed_mode="sequence")
    die(session)
    with ThreadPoolExecutor(2) as pool:
        retry = pool.submit(response, session, RETRY)
        try:
            assert starting.wait(3)
            second = session.attempt.backend
            for action in (MOVE, RETRY):
                with pytest.raises(RuntimeFault, match="in progress"):
                    session.action(action)
            if stop == "timeout":
                runtime.now[0] = 110
                result, terminal = retry.result(3)
                assert terminal and result["reason"] == "minecraft_task_timeout"
                assert second.stopped
            elif stop == "close":
                runtime.close_session(session)
                with pytest.raises(RuntimeFault):
                    retry.result(3)
            else:
                proceed.set()
                assert not retry.result(3)[1]
            assert second.actions == []
        finally:
            proceed.set()
    runtime.shutdown()
    assert second.stopped and session.closed and not session.cleanup_failed
    if stop == "close":
        assert session.result["status"] == "cancelled"


@pytest.mark.parametrize("fail", ["cleanup", "startup"])
def test_broken_restart_is_an_error_not_a_free_attempt(runtime, fail):
    class BrokenWorld(World):
        def stop(self):
            super().stop()
            if fail == "cleanup":
                raise RuntimeError("cleanup failure")

        def start(self):
            if fail == "startup" and self.seed == 53:
                raise RuntimeError("startup failure")
            return super().start()

    runtime.backend_factory = BrokenWorld
    session = start(runtime, seed_mode="sequence")
    die(session)
    with pytest.raises(RuntimeFault) as exc:
        session.action(RETRY)
    assert exc.value.code == "unavailable"
    assert session.result["status"] == "error"
    assert session.attempt.backend.stopped
    assert session.number == (1 if fail == "cleanup" else 2)


def test_retry_checks_for_death_before_the_next_monitor_tick(runtime):
    session = start(runtime)
    world = session.attempt.backend
    world.events = [{"session_id": world.key, "seq": 1, "type": "death"}]
    assert response(session, RETRY) == ({"accepted": True, "attempt": 2}, False)
    assert world.stopped and not world.actions


def test_spectator_can_wait_across_world_change_and_shutdown(runtime, monkeypatch):
    class StillWorld(World):
        def frame(self, after=None):
            # No display updates between attempts. Each starts at sequence 1.
            return b"\xff\xd8" + self.key.encode() + b"\xff\xd9", 1, time.time()

    runtime.backend_factory = StillWorld
    session = start(runtime)
    die(session)
    watching = threading.Event()
    wait_on_first_world = session.attempt.publisher.wait_for_frame

    def wait_for_frame(after):
        watching.set()
        return wait_on_first_world(after)

    monkeypatch.setattr(session.attempt.publisher, "wait_for_frame", wait_for_frame)
    with ThreadPoolExecutor(1) as pool:
        try:
            waiting = pool.submit(session.publisher.wait_for_frame, 1)
            assert watching.wait(3)
            response(session, RETRY)
            assert session.attempt.backend.key.encode() in waiting.result(timeout=3)[0]
            waiting = pool.submit(session.publisher.wait_for_frame, 1)
        finally:
            runtime.shutdown()
        assert waiting.result(timeout=3) is None
