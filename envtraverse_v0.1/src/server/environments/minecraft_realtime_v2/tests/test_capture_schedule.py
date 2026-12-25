"""Exercise capture timing and publication without an X server or client dependencies."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from minecraft_realtime_v2.game.bridge import capture


@pytest.fixture
def x11(monkeypatch):
    display = Mock()
    display.screen.return_value.root.damage_create.return_value = 42
    display.extension_event.DamageNotify = 99
    queue = []
    display.pending_events.side_effect = lambda: len(queue)
    display.next_event.side_effect = lambda: queue.pop(0)
    connect = Mock(return_value=display)
    damage = SimpleNamespace(extname="DAMAGE", DamageReportNonEmpty=3)
    monkeypatch.setitem(sys.modules, "Xlib", SimpleNamespace(display=SimpleNamespace(Display=connect)))
    monkeypatch.setitem(sys.modules, "Xlib.ext", SimpleNamespace(damage=damage))

    # Advance the same clock for minimum spacing, idle timeouts and simulated work.
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(capture, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def advance(seconds):
        clock.now += seconds

    def idle(readers, writers, errors, timeout):
        assert readers == [display] and 0 < timeout <= 0.201
        advance(timeout)
        return [], [], []

    stop = threading.Event()
    monkeypatch.setattr(stop, "wait", advance)
    select = Mock(side_effect=idle)
    monkeypatch.setattr(capture, "select", SimpleNamespace(select=select))
    return SimpleNamespace(display=display, connect=connect, queue=queue, select=select,
                           clock=clock, advance=advance, stop=stop)


@pytest.mark.parametrize(("render_fps", "idle"), [(10, .2), (20, .1), (60, .1), (260, .1)])
def test_capture_on_damage_with_spacing_and_idle_deadline(x11, render_fps, idle):
    with closing(capture.capture_schedule(x11.stop, render_fps)) as frames:
        assert next(frames) == "xdamage"
        assert x11.clock.now == 100.0
        x11.display.damage_query_version.assert_called_once()
        x11.display.screen().root.damage_create.assert_called_once_with(3)
        # Multiple updates during a grab trigger exactly one subsequent grab.
        x11.advance(.005)
        x11.queue.extend([SimpleNamespace(type=99, damage=42)] * 3)
        assert next(frames) == "xdamage"
        assert x11.clock.now == pytest.approx(100 + 1 / 60)
        assert not x11.queue
        x11.select.assert_not_called()
        assert x11.display.method_calls[-2:] == [call.damage_subtract(42), call.flush()]

        # Count grab/encode time against the deadline and ignore unrelated X events.
        x11.advance(.04)
        x11.queue.extend([SimpleNamespace(type=98), SimpleNamespace(type=99, damage=43)])
        assert next(frames) == "xdamage"
        assert x11.clock.now == pytest.approx(100 + 1 / 60 + idle)
        x11.select.assert_called_once()
    x11.display.close.assert_called_once()


def test_damage_during_wait_starts_grab_early(x11):
    def wake(readers, *_):
        x11.advance(.01)
        x11.queue.append(SimpleNamespace(type=99, damage=42))
        return readers, [], []

    x11.select.side_effect = wake
    with closing(capture.capture_schedule(x11.stop, 20)) as frames:
        next(frames)
        next(frames)
        assert x11.clock.now == pytest.approx(100 + 1 / 60 + .01)
        x11.stop.set()
        assert list(frames) == []


@pytest.mark.parametrize("failure", ["unavailable", "connection", "protocol"])
def test_unusable_damage_switches_to_periodic_once(x11, failure):
    frames = capture.capture_schedule(x11.stop, 10)
    if failure == "unavailable":
        x11.display.has_extension.return_value = False
    else:
        assert next(frames) == "xdamage"
        x11.advance(.003)
        if failure == "connection":
            x11.select.side_effect = OSError("display disconnected")
        else:
            on_error = x11.display.set_error_handler.call_args.args[0]
            on_error(RuntimeError("bad damage"), None)

    assert next(frames) == "periodic"
    assert x11.clock.now == pytest.approx(100 if failure == "unavailable" else 100.2)
    x11.display.close.assert_called_once()
    before = x11.clock.now
    x11.advance(.03)
    assert next(frames) == "periodic"
    assert x11.clock.now == pytest.approx(before + .2)
    x11.connect.assert_called_once()
    x11.stop.set()
    assert list(frames) == []


def test_readers_get_the_latest_complete_frame_after_publication(monkeypatch):
    frames = capture.Capture(960, 540, 20)
    frames.publish(b"old")
    old = frames.latest()
    writer = Mock()
    writer.write.side_effect = OSError("full")
    with pytest.raises(OSError):
        frames.publish(b"lost", writer)
    assert frames.latest() == old
    monkeypatch.setattr(capture, "FRAME_WAIT_SECONDS", 2)
    waiting = threading.Event()

    def reader():
        with frames.changed:
            waiting.set()
            return frames.latest(after=1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(reader)
        assert waiting.wait(timeout=1)
        frames.publish(b"new")
        assert reply.result(timeout=1)[:2] == (b"new", 2)
    frames.publish(b"newest")
    assert frames.latest(after=1)[:2] == (b"newest", 3)


def test_timeout_and_shutdown_return_current_frame(monkeypatch):
    frames = capture.Capture(960, 540, 20)
    frames.publish(b"current")
    monkeypatch.setattr(capture, "FRAME_WAIT_SECONDS", .01)
    assert frames.latest(after=100) == frames.latest()
    frames.shutdown()
    # Once stopped, do not enter a timed wait on an unchanged frame.
    monkeypatch.setattr(frames.changed, "wait", Mock(side_effect=AssertionError("wait after stop")))
    assert frames.latest(after=1) == frames.latest()


def test_capture_recovers_after_temporary_live_file_write_error(monkeypatch):
    frames = capture.Capture(960, 540, 20)
    frames.frame_path = "/unused/latest_frame.jpg"
    writer = Mock()
    writer.write.side_effect = [None, OSError("disk busy"), None]
    monkeypatch.setattr(capture, "AtomicFrameFile", lambda _: writer)
    monkeypatch.setattr(capture, "capture_schedule", lambda *_: ("xdamage" for _ in range(3)))
    screen = Mock(with_cursor=True)
    shot = screen.grab.return_value
    shot.size, shot.rgb = (1, 1), b"rgb"
    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(mss=lambda **kw: closing(screen)))
    image = Mock()
    image.frombytes.return_value.save.side_effect = lambda out, *a, **kw: out.write(b"jpeg")
    monkeypatch.setitem(sys.modules, "PIL", SimpleNamespace(Image=image))
    frames.run()
    assert frames.latest()[:2] == (b"jpeg", 2)
    assert frames.error is None
    writer.close.assert_called_once()
