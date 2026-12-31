"""Use the v2 launcher, socket, ownership checks and spectator across attempts."""
from ..minecraft_realtime_v2 import runtime as v2
from .session import Session
from .settings import Settings


class RuntimeService(v2.RuntimeService):
    settings_type = Settings
    session_type = Session


def main(argv=None):
    return v2.main(argv, service_factory=RuntimeService)


if __name__ == "__main__":
    raise SystemExit(main())
