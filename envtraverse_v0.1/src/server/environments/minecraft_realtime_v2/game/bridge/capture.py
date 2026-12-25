"""Pace X11 screen grabs with root-window damage notifications."""

from contextlib import closing, suppress
import io
import logging
import os
import select
import threading
import time

from .frames import AtomicFrameFile

MAX_CAPTURE_FPS = 60
FRAME_WAIT_SECONDS = 0.5


def idle_interval(render_fps: int) -> float:
    return max(0.1, 2 / render_fps)


class DamageMonitor:
    """Use a private X connection, separate from both MSS and input delivery."""

    def __init__(self):
        from Xlib import display
        from Xlib.ext import damage

        self.display = display.Display()
        self.error = None
        try:
            self.display.set_error_handler(self._on_error)
            if not self.display.has_extension(damage.extname):
                raise RuntimeError("XDamage extension missing")
            self.display.damage_query_version()
            self.damage = self.display.screen().root.damage_create(damage.DamageReportNonEmpty)
            self.display.sync()
            if self.error is not None:
                raise self.error
        except Exception:
            self.close()
            raise

    def _on_error(self, error, request):
        # Create and Subtract report X protocol errors asynchronously.
        self.error = error

    def wait_and_clear(self, deadline):
        """Coalesce queued updates. Never block in next_event on an empty queue."""
        display = self.display
        while True:
            changed = False
            for _ in range(display.pending_events()):
                event = display.next_event()
                if event.type == display.extension_event.DamageNotify and event.damage == self.damage:
                    changed = True
            if self.error is not None:
                raise self.error
            remaining = deadline - time.monotonic()
            if changed or remaining <= 0 or not select.select([display], [], [], remaining)[0]:
                break
        # Rearm NonEmpty before grabbing. Damage during grab/encode remains pending.
        display.damage_subtract(self.damage)
        display.flush()

    def close(self):
        # Closing this connection frees its damage resource even on setup failure.
        with suppress(Exception):
            self.display.close()


def capture_schedule(stop, render_fps):
    """Yield each capture mode immediately before the grab starts."""
    timeout = idle_interval(render_fps)
    started = None
    try:
        with closing(DamageMonitor()) as monitor:
            while not stop.is_set():
                if started is not None:
                    earliest = started + 1 / MAX_CAPTURE_FPS
                    if stop.wait(max(0, earliest - time.monotonic())):
                        return
                # First grab is immediate. At supported render rates the longest
                # possible select, including during shutdown, is 200 ms.
                monitor.wait_and_clear(0 if started is None else started + timeout)
                if stop.is_set():
                    return
                started = time.monotonic()
                yield "xdamage"
    except Exception as exc:
        logging.warning("XDamage unavailable (%s), using periodic capture every %.3f s", exc, timeout)

    while not stop.is_set():
        if started is not None and stop.wait(max(0, started + timeout - time.monotonic())):
            return
        started = time.monotonic()
        yield "periodic"


class Capture:
    def __init__(self, width, height, render_fps):
        self.region = {"left": 0, "top": 0, "width": width, "height": height}
        self.render_fps = render_fps
        self.mode = None
        self.changed = threading.Condition()
        self.stop = threading.Event()
        self.frame = None
        self.sequence = 0
        self.time = 0.0
        self.error = None
        self.frame_path = os.getenv("LATEST_FRAME_PATH") or None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        writer = None
        try:
            import mss
            from PIL import Image

            if self.frame_path is not None:
                writer = AtomicFrameFile(self.frame_path)
            retrying = False
            # Composite the real X11 pointer. GLFW supplies a transparent cursor
            # while the camera is grabbed.
            with mss.mss(with_cursor=True) as screen:
                if not screen.with_cursor:
                    raise RuntimeError("Cursor capture requires the XFixes library")
                with closing(capture_schedule(self.stop, self.render_fps)) as schedule:
                    for self.mode in schedule:
                        shot = screen.grab(self.region)
                        buffer = io.BytesIO()
                        Image.frombytes("RGB", shot.size, shot.rgb).save(buffer, format="JPEG", quality=85)
                        try:
                            self.publish(buffer.getvalue(), writer)
                            retrying = False
                        except OSError:
                            if not self.sequence:
                                raise  # Surface a broken mount during startup.
                            if not retrying:
                                logging.warning("Live frame write failed, retrying on next capture", exc_info=True)
                                retrying = True
                            self.stop.wait(0.1)
        except Exception as error:
            with self.changed:
                self.error = str(error)
                self.changed.notify_all()
            logging.exception("Capture stopped")
        finally:
            if writer is not None:
                writer.close()

    def shutdown(self):
        with self.changed:
            self.stop.set()
            self.changed.notify_all()

    def publish(self, jpeg, writer=None):
        # Publish on the shared mount before health or HTTP expose this frame.
        if writer is not None:
            writer.write(jpeg)
        with self.changed:
            self.frame = jpeg
            self.sequence += 1
            self.time = time.time()
            self.changed.notify_all()

    def latest(self, after=None):
        """Wait briefly for a newer frame, then return the latest even on timeout."""
        with self.changed:
            if after is not None:
                self.changed.wait_for(
                    lambda: self.sequence > after or self.error is not None or self.stop.is_set(),
                    timeout=FRAME_WAIT_SECONDS,
                )
            return self.frame, self.sequence, self.time
