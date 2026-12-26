# Agents

An EnvTraverse agent reads an environment description, chooses actions, and
interprets observations through the common
[HTTP protocol](../server/README.md). Its strategy, tools, memory, and use of a
model belong to the agent implementation. The interaction contract does not
require an LLM or an environment-specific strategy.

For running the supplied agents, see
[Running experiments](../../docs/running/README.md). This guide describes how an
agent connects to the framework.

## Bundled agents

The bundled agents use Codex, OpenCode, FreeHand, or Iter.

| Agent | Scope |
| --- | --- |
| [agent_v1](agent_v1/) | Environment-agnostic |
| [agent_v1_01_wstop](agent_v1_01_wstop/) | Environment-agnostic; changes the instruction for returning control |
| [agent_v1_08_wstop3](agent_v1_08_wstop3/) | Environment-agnostic; stops when repeated reminders yield no new actions |
| [realtime_agent_v1_08_wstop3](realtime_agent_v1_08_wstop3/) | Direct HTTP actions for environments with live observations, including Minecraft |
| [opencode_agent_v1_08_wstop3](opencode_agent_v1_08_wstop3/) | The same stop/recovery loop using OpenCode |
| [freehand_agent_v1](freehand_agent_v1/) | The `agent_v1` baseline using FreeHand; stops after one ineffective reminder |
| [freehand_agent_v1_08_wstop3](freehand_agent_v1_08_wstop3/) | The same stop/recovery loop using FreeHand and native ChatGPT login |
| [iter_agent_native_v1](iter_agent_native_v1/) | One initial task, native Iter loop, server-controlled shutdown |
| [test_arc3_agent_v1_02_wstop_wreset](test_arc3_agent_v1_02_wstop_wreset/) | ARC-AGI-3-specific reset management |

The controller starts the selected harness. Supervised agents can resume it as needed.
Most agents supply a client that saves the description, actions and observations.
The realtime agent saves the description in its workspace and skips per-action files.

The [native Iter agent](iter_agent_native_v1/README.md#settings) uses its own
worker timeout and runs without a supervisor. The other bundled agents accept
the following settings inside `agent_parameters`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `model` | Required | Model name |
| `reasoning_effort` | Required | Reasoning effort |
| `recovery_delay_seconds` | `0` | Delay before each recovery attempt |
| `max_recovery_attempts` | `10` | Recovery attempt limit; `0` disables recovery |
| `http_read_timeout_seconds` | `3900` | HTTP response read timeout for every client command |
| `supervisor_inactivity_timeout_seconds` | `7200` | Time without `agent.log` updates before stopping the agent |

Both timeout settings require finite, positive numbers of seconds. The supervisor
uses the same inactivity limit for the initial agent and every recovery attempt.
It measures log inactivity, not total task duration. The HTTP connection timeout
is 10 seconds. For long initialization, give the supervisor more time than the
HTTP read timeout.

For agents with the bundled client, the preparation hook stores `http_read_timeout_seconds` in the per-task
`/client/client_config.json`, alongside `server_url` and `observations_path`.
Older client configurations without that field use the 3900-second default.
These settings apply to both subscription and API-key launches.

## Integrate an agent

Create `src/agents/<name>/` with two entry points:

- **`Dockerfile`** defines the agent's software and working directory. The build
  context is `src/`; the runner supplies the host user's `USER_ID` and `GROUP_ID`
  as build arguments. Declare additional `ARG` settings, with defaults where
  appropriate, to expose them through the run configuration's
  `agent_docker_build_args` mapping. The runner validates and passes these settings
  during the image build, before calling `prepare_run.py`. Names are case-sensitive,
  values must be strings, and `USER_ID` and `GROUP_ID` are reserved.
- **`prepare_run.py`** prepares the files for one task and returns the command,
  mounts, and environment variables needed to launch the agent container.

Use [agent_v1/prepare_run.py](agent_v1/prepare_run.py) as a working example. The
framework calls the hook on the host after the server is ready:

```python
from src.agent_api import AgentMount, LaunchPreparation


def prepare_run(
    run_dir,
    server_url,
    game_alias,
    parsed_run_config,
    initial_files_dir=None,
) -> LaunchPreparation:
    ...
```

`run_dir` is this task's output directory, with `server/` already present.
`server_url` is reachable from the agent container. `game_alias` is the public
identifier used to start the session. `initial_files_dir` contains optional
public files supplied by the environment; make them available in the agent's
workspace.

Return a [LaunchPreparation](../agent_api.py) with an argv `command`, any
`AgentMount` entries, and an `environment` mapping. The hook decides how to pass
the server URL and alias to its agent: a configuration file, command arguments,
or environment variables are all possible.

The `parsed_run_config` argument normally contains only the normalized
`agent_parameters` mapping. Hooks can read keys such as `model` directly
from it. When [realtime account rotation](realtime_agent_v1_08_wstop3/README.md#rotate-codex-accounts-on-recovery)
is enabled, the realtime hook also receives the ordered `accounts` list and
`rotate_codex_accounts_on_recovery: true`. Private task IDs and environment
settings remain outside this dictionary. Custom parameters belong inside
`agent_parameters`, and each hook decides how to validate and use them. Use fresh
per-task files and copy only the settings intended for the agent into its container.

Select the package with `agent: <name>` in the run configuration. The supplied
runners handle task scheduling, servers, networking, and cleanup. The agent
process should exit when its session is over.

## Communicate with the environment

Most bundled agents use [client.py](agent_v1/agent/client/client.py), documented
in the [client README](agent_v1/agent/client/README.md). Their preparation hooks
write the server URL to `client_config.json` and mount that directory at
`/client/`. The client saves observations under `/observations/`; the writable
working directory is `/home/user/run/agent_run/`.

The client is optional. An agent can issue HTTP requests directly or provide a
different client, following the [server protocol](../server/README.md). It must
start the session with its alias, retain the returned session token, submit
actions, and handle observation files and terminal status.

The server can return the last successful response after an interrupted request.
Use that to check what happened before repeating an action; actions are not
automatically safe to replay.

For Terminal-Bench file uploads, the host runtime currently expects the writable
workspace at `run/<alias>/run/agent_run/`. An agent with a different layout needs
to provide that location or adapt the integration; see
[files from the agent workspace](../server/environments/terminal_bench/README.md#files-from-the-agent-workspace).

## Runners and deliberate isolation

The supplied runners authenticate Codex, OpenCode, FreeHand, and Iter through ChatGPT
accounts, or Codex through an OpenAI API key. An agent using another provider or local inference needs an
adapted runner, for example to change authentication or expose a GPU or inference
service. Shared scheduling and container helpers are in
[src/controller/run_funs.py](../controller/run_funs.py).

Agent internet access is deliberately restricted to an allowlisted model-service
proxy to reduce unintended information channels during evaluation. The runners
set the standard proxy environment variables and exempt the environment server
from proxying. The current allowlist is in
[Dockerfile.proxy](../Dockerfile.proxy). Adapt a runner and its proxy settings
when the study requires different access, and treat that access policy as part
of the experimental setup.

Environments can expose additional capabilities through their actions. Keep
environment implementations, private results, and unrelated run state outside
the agent's accessible files.
