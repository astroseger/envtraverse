"""Prepare a fresh native Iter run on the host."""

from pathlib import Path
import shutil

from iter_chatgpt_accounts.account_tools import validate_model_settings
from src.agent_api import AgentMount, LaunchPreparation
from .agent.client.client_storage import (
    DEFAULT_HTTP_READ_TIMEOUT_SECONDS, initialize_client_storage, positive_timeout_seconds,
)


SOURCE = Path(__file__).resolve().parent / "agent"


def prepare_run(
    run_dir: Path,
    server_url: str,
    game_alias: str,
    parsed_run_config: dict[str, object],
    initial_files_dir: Path | None = None,
) -> LaunchPreparation:
    model = parsed_run_config.get("model")
    effort = parsed_run_config.get("reasoning_effort")
    extra = parsed_run_config.get("additional_prompt_text", "")
    if not isinstance(extra, str):
        raise RuntimeError("agent_parameters.additional_prompt_text must be a string")
    try:
        validate_model_settings(model, effort)
        dynamic_timeout = positive_timeout_seconds(
            parsed_run_config.get("dynamic_timeout", 300), "dynamic_timeout",
        )
        read_timeout = positive_timeout_seconds(
            parsed_run_config.get("http_read_timeout_seconds", DEFAULT_HTTP_READ_TIMEOUT_SECONDS),
            "http_read_timeout_seconds",
        )
    except ValueError as exc:
        raise RuntimeError(f"Invalid Iter agent parameters: {exc}") from None

    client = run_dir / "client"
    observations = run_dir / "observations"
    runtime = run_dir / "run"
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(SOURCE / "client", client, ignore=ignore)
    observations.mkdir()
    initialize_client_storage(client, observations, server_url=server_url,
                              observations_path="/observations", http_read_timeout_seconds=read_timeout)
    # The client has its own mount and only the assembled instructions go into the run.
    shutil.copytree(SOURCE, runtime, ignore=shutil.ignore_patterns("__pycache__", "client", "prompts"))
    if initial_files_dir is not None:
        shutil.copytree(initial_files_dir, runtime / "workspace_init", ignore=ignore)

    prompts = SOURCE / "prompts"
    main = (prompts / "main_prompt.md").read_text(encoding="utf-8").strip()
    stop = (prompts / "continuation_string.txt").read_text(encoding="utf-8").strip()
    instructions = "\n\n".join(part for part in (main, extra, stop) if part)
    (runtime / "instructions.md").write_text(instructions, encoding="utf-8")

    return LaunchPreparation(
        command=["python3", "start.py", game_alias],
        mounts=[
            AgentMount(client, "/client"),
            AgentMount(observations, "/observations"),
            AgentMount(runtime, "/home/user/run"),
        ],
        environment={
            "LLM_PROVIDER": "chatgpt", "LLM_MODEL": model, "REASONING_EFFORT": effort,
            "TOOL_CHOICE": "required",
            "DYNAMIC_TIMEOUT": str(dynamic_timeout), "INIT_WAIT": "0",
        },
    )
