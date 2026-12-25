"""Start the environment once and read its authoritative progress between turns."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests


ROOT = Path(__file__).resolve().parent
SERVER_CONFIG_PATH = ROOT / "server.json"
SESSION_HEADER_PATH = ROOT / "session_header"
TOKEN_HEADER = "X-Session-Token"
MAX_INSPECTION_READ_SECONDS = 900


@dataclass(frozen=True)
class SessionInspection:
    terminal: bool
    step_index: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_response(cls, response: dict) -> SessionInspection:
        terminal = response["session"]["terminal"]
        index = response["step"]["step_index"]
        if type(terminal) is not bool or type(index) is not int or index < 0:
            raise ValueError("Invalid session status or step index")
        return cls(terminal, index)


def _request(path: str, *, start: dict | None = None) -> dict:
    config = json.loads(SERVER_CONFIG_PATH.read_text(encoding="utf-8"))
    url = config["server_url"] + path
    timeout = config["http_read_timeout_seconds"]
    with requests.Session() as http:
        http.trust_env = False
        if start is not None:
            response = http.post(url, json=start, timeout=(10, timeout), allow_redirects=False)
        else:
            name, _, token = SESSION_HEADER_PATH.read_text(encoding="ascii").strip().partition(": ")
            if name != TOKEN_HEADER or not token or any(c.isspace() for c in token):
                raise ValueError("Invalid saved session header")
            # The single-threaded server may still be handling an action during recovery.
            response = http.get(url, headers={TOKEN_HEADER: token},
                                timeout=(10, min(MAX_INSPECTION_READ_SECONDS, timeout)), allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f"{path} returned HTTP {response.status_code}")
        return response.json()


def start_session(game_alias: str) -> tuple[SessionInspection, str]:
    response = _request("/game/start", start={"game_id": game_alias})
    inspection = SessionInspection.from_response(response)
    token = response["session"]["token"]
    if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("Invalid session token")
    # Only a complete, owner-readable header signals that recovery is possible.
    with NamedTemporaryFile(mode="w", encoding="ascii", dir=ROOT, delete=False) as header:
        header.write(f"{TOKEN_HEADER}: {token}\n")
    Path(header.name).replace(SESSION_HEADER_PATH)
    return inspection, response["environment_description"]


def inspect_sessions() -> SessionInspection:
    return SessionInspection.from_response(_request("/game/last-step"))


def environment_description() -> str:
    return _request("/game/environment-description")["environment_description"]
