"""One experiment shares a deadline across individually seeded survival worlds."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

from ..minecraft_realtime_v2.settings import Settings as WorldSettings


@dataclass(frozen=True)
class Settings(WorldSettings):
    # The runtime enforces one life per attempt at any difficulty.
    hardcore: bool = field(default=False, init=False, repr=False)
    seed_mode: str = "fixed"

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.seed_mode not in ("fixed", "sequence"):
            raise ValueError("seed_mode must be fixed or sequence")

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None = None) -> "Settings":
        if isinstance(value, dict) and "hardcore" in value:
            raise ValueError("This environment always allows one life per world. Omit hardcore.")
        return super().from_dict(value)

    def to_dict(self) -> dict[str, Any]:
        settings = super().to_dict()
        del settings["hardcore"]
        return settings

    def for_attempt(self, number: int) -> WorldSettings:
        if type(number) is not int or number < 1:
            raise ValueError("Attempt number must be a positive integer")
        values = {f.name: getattr(self, f.name) for f in fields(WorldSettings)}
        if self.seed_mode == "sequence":
            # Start with the configured seed and wrap in the signed 64-bit range.
            values["seed"] = (self.seed + number - 1 + 2**63) % 2**64 - 2**63
        return WorldSettings(**values)
