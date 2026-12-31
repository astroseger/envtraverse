"""Instructions for the agent across all attempts."""
from __future__ import annotations

from typing import Any

from ..minecraft_realtime_v2.actions import KEYS
from ..minecraft_realtime_v2.game.bridge.capture import MAX_CAPTURE_FPS
from ..minecraft_realtime_v2.resources import WORKSPACE_FRAME_PATH
from .settings import Settings


def environment_description(task: dict[str, Any], settings: Settings, *,
                            latest_frame_path: str = WORKSPACE_FRAME_PATH) -> str:
    fps = min(settings.render_fps, MAX_CAPTURE_FPS)
    seed = "the same seed" if settings.seed_mode == "fixed" else "a new seed"
    return f'''You are playing Minecraft Java Edition in real time on {settings.difficulty} difficulty.

{task["instruction"]}

Complete the task in one life. You have unlimited attempts within
{settings.minecraft_task_timeout_seconds:g} seconds total, including restarts.
After death, the only accepted action is {{"id":"retry"}}. It is unavailable while alive.
Each retry starts the game from scratch in a fresh world with {seed}.

Reopen {latest_frame_path} for the latest view. It updates as the display changes,
typically around {fps} times per second. The image is {settings.width} by {settings.height} with (0,0) at the top left.

Send one JSON action at a time. Supported keys are {", ".join(sorted(KEYS))}.
Mouse buttons are left, middle and right.

- {{"id":"key_down","key":"w"}} holds W until released, even while you think.
- {{"id":"key_up","key":"w"}} releases W.
- {{"id":"key_press","key":"w","duration_ms":250}} presses W for 1..10000 ms
  (default 250). A new press or hold replaces the previous one for that key.
- {{"id":"mouse_move","dx":12,"dy":-5}} moves relatively for looking around.
  Each delta is -4096..4096. An omitted delta defaults to zero.
- {{"id":"mouse_move","x":400,"y":250}} moves to an image coordinate for menus.
- {{"id":"mouse_down","button":"left"}} holds the left mouse button.
- {{"id":"mouse_up","button":"left"}} releases it.
- {{"id":"mouse_click","button":"left","x":400,"y":250}} clicks and releases,
  replacing any hold on that button. Omit both coordinates to click in place.
- {{"id":"mouse_scroll","amount":1}} scrolls up. Use -10..10, negative for down.
- {{"id":"release_all"}} releases all held keys and mouse buttons.
'''
