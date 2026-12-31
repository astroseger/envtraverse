"""The host handles retry. The Minecraft bridge receives ordinary inputs only."""
from __future__ import annotations

from typing import Any

from ..minecraft_realtime_v2.actions import validate_action as validate_input
from ..minecraft_realtime_v2.protocol import RuntimeFault


def validate_action(action: Any, *, width: int = 960, height: int = 540) -> dict[str, Any]:
    if isinstance(action, dict) and action.get("id") == "retry":
        if set(action) != {"id"}:
            raise RuntimeFault("invalid_action", "retry takes no additional fields")
        return {"id": "retry"}
    return validate_input(action, width=width, height=height)
