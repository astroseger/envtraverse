"""Validated public environment parameters, shared by adapter and host."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import math
from typing import Any

from .game.bridge.capture import MAX_CAPTURE_FPS
from .game.client.options import validate_render_fps

# Runtime outages are independent of the experiment's task deadline.
UNAVAILABLE_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class Settings:
    minecraft_task_timeout_seconds: float = 1800.0
    difficulty: str = "normal"
    hardcore: bool = False
    seed: int = 123456
    record_fps: float = 1.0
    width: int = 960
    height: int = 540
    startup_timeout_seconds: float = 600.0
    render_fps: int = 60

    def __post_init__(self) -> None:
        timeout = self.minecraft_task_timeout_seconds
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("minecraft_task_timeout_seconds must be positive and finite")
        startup = self.startup_timeout_seconds
        if type(startup) not in (int, float) or not 0 < startup <= 3600:
            raise ValueError("startup_timeout_seconds must be a finite number in (0, 3600]")
        if type(self.record_fps) not in (int, float) or not 0 <= self.record_fps <= MAX_CAPTURE_FPS:
            raise ValueError(f"record_fps must be between zero and {MAX_CAPTURE_FPS}")
        validate_render_fps(self.render_fps)
        for name, minimum, maximum in (("width", 320, 3840), ("height", 240, 2160)):
            value = getattr(self, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
        if self.difficulty not in ("peaceful", "easy", "normal", "hard"):
            raise ValueError("difficulty must be peaceful, easy, normal or hard")
        if type(self.hardcore) is not bool:
            raise ValueError("hardcore must be boolean")
        if self.hardcore and self.difficulty != "hard":
            raise ValueError("hardcore requires difficulty: hard")
        if type(self.seed) is not int or not -(2**63) <= self.seed < 2**63:
            raise ValueError("seed must be a signed 64-bit integer")

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None = None) -> "Settings":
        value = {} if value is None else value
        if not isinstance(value, dict):
            raise ValueError("Expected a dictionary of minecraft_realtime_v2 settings")
        # Older experiment files specified a polling frequency. Capture now follows display updates.
        value = value.copy()
        value.pop("capture_fps", None)
        if set(value) - {field.name for field in fields(cls)}:
            raise ValueError("Unknown minecraft_realtime_v2 settings")
        return cls(**value)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
