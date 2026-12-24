"""Prepare a realtime agent with direct access to its environment server."""

import json
import math
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from src.agent_api import AgentMount, LaunchPreparation


AGENT_SOURCE_DIR = Path(__file__).resolve().parent / "agent"
DEFAULT_HTTP_READ_TIMEOUT_SECONDS = 65 * 60.0


def positive_timeout_seconds(value: object, name: str) -> float:
    message = f"{name} must be a finite, positive number of seconds"
    if type(value) not in (int, float):
        raise ValueError(message)
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError(message) from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(message)
    return seconds


def validate_server_url(url: str) -> str:
    # The same URL goes into single-quoted curl and Python examples.
    if not isinstance(url, str) or not url.isprintable() or any(c in url for c in (" ", "'", "\\")):
        raise ValueError("Expected an HTTP(S) server URL without whitespace, quotes or backslashes")
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.port == 0
            or parsed.username is not None or parsed.query or parsed.fragment):
        raise ValueError("Expected an HTTP(S) server URL without credentials, query or fragment")
    return url.rstrip("/")


def prepare_run(
    run_dir: Path,
    server_url: str,
    game_alias: str,
    parsed_run_config: dict[str, object],
    initial_files_dir: Path | None = None,
) -> LaunchPreparation:
    """Create this game's agent workspace without exposing the full run config."""
    model = parsed_run_config.get("model")
    reasoning_effort = parsed_run_config.get("reasoning_effort")
    for name, value in (("model", model), ("reasoning_effort", reasoning_effort)):
        if not isinstance(value, str) or not value:
            raise RuntimeError(f"{name} is required in run config and must be a non-empty string")

    additional_prompt_text = parsed_run_config.get("additional_prompt_text", "")
    if not isinstance(additional_prompt_text, str):
        raise RuntimeError("agent_parameters.additional_prompt_text must be a string")

    recovery_delay_seconds = parsed_run_config.get("recovery_delay_seconds", 0)
    delay_error = "recovery_delay_seconds in run config must be a finite, non-negative number of seconds"
    if isinstance(recovery_delay_seconds, bool) or not isinstance(recovery_delay_seconds, (int, float)):
        raise RuntimeError(delay_error)
    try:
        recovery_delay_seconds = float(recovery_delay_seconds)
    except OverflowError as exc:
        raise RuntimeError(delay_error) from exc
    if not math.isfinite(recovery_delay_seconds) or recovery_delay_seconds < 0:
        raise RuntimeError(delay_error)

    max_recovery_attempts = parsed_run_config.get("max_recovery_attempts", 10)
    if (
        isinstance(max_recovery_attempts, bool)
        or not isinstance(max_recovery_attempts, int)
        or max_recovery_attempts < 0
    ):
        raise RuntimeError("max_recovery_attempts in run config must be a non-negative integer")

    timeouts = {}
    for name in ("http_read_timeout_seconds", "supervisor_inactivity_timeout_seconds"):
        if name in parsed_run_config:
            try:
                timeouts[name] = positive_timeout_seconds(parsed_run_config[name], name)
            except ValueError as exc:
                raise RuntimeError(f"{exc} in run config") from None

    command = [
        "python3", "agent_runner.py", game_alias,
        "--model", model, "--reasoning-effort", reasoning_effort,
    ]
    if parsed_run_config.get("rotate_codex_accounts_on_recovery"):
        accounts = parsed_run_config.get("accounts")
        if not isinstance(accounts, list) or not accounts or not all(isinstance(a, str) for a in accounts):
            raise ValueError("Codex rotation requires an ordered list of accounts")
        command.extend(["--accounts", *accounts])
    if recovery_delay_seconds > 0:
        command.extend(["--recovery-delay-seconds", str(recovery_delay_seconds)])
    if max_recovery_attempts != 10:
        command.extend(["--max-recovery-attempts", str(max_recovery_attempts)])
    if "supervisor_inactivity_timeout_seconds" in timeouts:
        command.extend(["--supervisor-inactivity-timeout-seconds",
                        str(timeouts["supervisor_inactivity_timeout_seconds"])])

    server_url = validate_server_url(server_url)
    agent_run_dir = run_dir / "run"
    shutil.copytree(AGENT_SOURCE_DIR, agent_run_dir, ignore=shutil.ignore_patterns("__pycache__", "client"))
    config = {
        "server_url": server_url,
        "http_read_timeout_seconds": timeouts.get("http_read_timeout_seconds", DEFAULT_HTTP_READ_TIMEOUT_SECONDS),
    }
    (agent_run_dir / "server.json").write_text(json.dumps(config) + "\n", encoding="utf-8")
    main_prompt = agent_run_dir / "prompts" / "main_prompt.md"
    template = main_prompt.read_text(encoding="utf-8")
    main_prompt.write_text(template.replace("{{SERVER_URL}}", server_url), encoding="utf-8")
    if additional_prompt_text:
        prompt_path = agent_run_dir / "prompts" / "additional_prompt_text.txt"
        prompt_path.write_bytes(additional_prompt_text.encode("utf-8"))
    if initial_files_dir is not None:
        shutil.copytree(initial_files_dir, agent_run_dir / "workspace_init", dirs_exist_ok=True)
    return LaunchPreparation(
        command=command,
        mounts=[AgentMount(agent_run_dir, "/home/user/run")],
    )
