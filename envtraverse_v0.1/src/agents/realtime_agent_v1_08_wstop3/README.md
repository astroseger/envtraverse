# Realtime Codex agent

Use this variant of `agent_v1_08_wstop3` when the environment publishes live
observations separately from HTTP action responses. For Minecraft, change the
`agent` field in a copy of the [original example](../../../run_config_examples/run_config_minecraft_realtime.yaml)
or the [v2 example](../../../run_config_examples/run_config_minecraft_realtime_v2.yaml).

```yaml
agent: realtime_agent_v1_08_wstop3
```

Keep the existing Codex settings, environment parameters and mounts. The agent
supports the same [prompt, recovery and supervisor settings](../../../docs/running/README.md)
as `agent_v1_08_wstop3`. Environments that deliver essential observations only
through response files need an agent that processes those files.

## Interaction

The launcher prepares a per-task copy of the [main prompt](agent/prompts/main_prompt.md)
with the assigned server URL. The agent creates the workspace before starting
the game, writes `environment_description.md` there, and saves the authentication
header in `/home/user/run/session_header` with mode `0600`. Keep this file private.
Each game has a separate server and token. Parallel games share a Docker network.

The prompt shows how to use `curl` for individual actions and reuse a Python
`requests.Session` for faster sequences. Both use the standard
[HTTP protocol](../../server/README.md). The environment supplies the observation
path in its description. For Minecraft the agent can reopen the latest JPEG
as often as needed. An acknowledgement can arrive before the action is visible.

There are no `/client` or `/observations` mounts. The agent skips per-action
files. Minecraft's private recordings and action logs still use `run_mc/`.

## Progress and recovery

Between Codex turns and during recovery the agent reads `GET /game/last-step`
to check progress and terminal status. A turn can advance many steps. Recovery
at step zero starts a new Codex thread. Later steps resume the saved thread.
The game starts only once. A timeout or lost action response requires checking
the last step before deciding what to do next.

Game startup uses `http_read_timeout_seconds` (default 3,900 seconds).
Status and description reads use the same setting capped at 900 seconds
because the server may still be processing an action during recovery.
These requests have a 10-second connection timeout.

## Rotate Codex accounts on recovery

For a trusted experiment with one game, use these top-level settings in a
copy of the Minecraft example. Rotation is off by default.

```yaml
backend: codex_chatgpt_accounts
agent: realtime_agent_v1_08_wstop3
games: [craft_wooden_pickaxe]
accounts: [codex01, codex02]
rotate_codex_accounts_on_recovery: true
```

The controller reserves and checks every listed account before cleaning
their local histories and generating fresh configurations. The agent can read
and write the **entire accounts directory**, including unlisted accounts.
Use a dedicated directory with `--accounts-dir` and only accounts allowed
to share the task and conversation.

The supervisor starts with `codex01`, uses `codex02` on the first recovery,
then cycles through the list in order. Ordinary turns stay on the same
account. The existing `max_recovery_attempts` limit applies to the whole game.
The supervisor creates a fresh `/codex_accounts/.active` home at game startup
and copies the first account's generated `config.toml` once. Recovery keeps
the home and uses the thread rules above. Cross-account thread resumption
depends on the installed Codex CLI.

During each attempt, `active_account` in the accounts directory identifies
the owner of `.active/auth.json`. The supervisor moves the current credential
back after stopping the agent, including on a normal Docker stop.

If a forced shutdown leaves either file behind, rotation stops before
cleaning anything. First make sure the old container has stopped. If
`active_account` identifies the owner and that account has no `auth.json`,
move `.active/auth.json` back to that account. Remove the marker only after
verifying the credential is back in its original location. If both copies
exist or ownership is unclear, preserve the files and resolve the discrepancy
before restarting.
