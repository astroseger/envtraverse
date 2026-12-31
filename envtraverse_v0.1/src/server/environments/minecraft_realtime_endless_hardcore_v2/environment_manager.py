"""Keep one public session and workspace while the host replaces the game."""
from __future__ import annotations

from typing import Any

from ..minecraft_realtime_v2.environment_manager import EnvironmentManager as MinecraftManager
from ..minecraft_realtime_v2.protocol import RuntimeClient
from .actions import validate_action
from .settings import Settings


class EnvironmentManager(MinecraftManager):
    settings_type = Settings
    validate_action = staticmethod(validate_action)

    def __init__(self, parameters: dict[str, Any] | None = None):
        super().__init__(parameters)
        # A retry includes log collection, Compose teardown and a full startup.
        timeout = max(self.client.timeout, self.settings.startup_timeout_seconds + 180)
        self.retry_client = RuntimeClient(self.client.socket_path, timeout=timeout)

    def _call(self, method: str, **parameters: Any) -> dict[str, Any]:
        if method == "action" and parameters["action"]["id"] == "retry":
            return self.retry_client.call(method, session_id=self.session_id, owner_token=self._owner_token,
                                          **parameters)
        return super()._call(method, **parameters)
