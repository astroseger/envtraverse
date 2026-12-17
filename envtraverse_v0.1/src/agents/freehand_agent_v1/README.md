# FreeHand baseline agent v1

This agent uses the `agent_v1` prompts and baseline stopping policy: send the
normal continuation plus a stuck reminder, then stop if the environment step
still has not advanced. It retains the FreeHand runtime, bounded recovery
supervisor, and optional `additional_prompt_text` from `freehand_agent_v1_08_wstop3`.

From the repository root, prepare a native FreeHand ChatGPT account using the
[account tools](../../../freehand_chatgpt_accounts/README.md), edit the supplied
[configuration](../../../run_config_examples/run_config_freehand.yaml) to select
`agent: freehand_agent_v1`, and run:

```bash
python3 run_controller.py --run-config run_config_examples/run_config_freehand.yaml
```

The backend and agent settings are:

```yaml
backend: freehand_chatgpt_accounts
agent: freehand_agent_v1
accounts: [account01]
agent_parameters:
  model: gpt-6.1-sol
  reasoning_effort: high
  # additional_prompt_text: ""
  # supervisor_inactivity_timeout_seconds: 7200
  # recovery_delay_seconds: 0
  # max_recovery_attempts: 10
```

Model and reasoning effort are required. Use a plain model ID without an
`openai/` prefix or `#effort` suffix. The pinned FreeHand CLI accepts efforts
`none`, `low`, `medium`, `high`, `xhigh`, and `max`; availability also depends on
the selected model.

The original account directory is mounted read/write at `/home/user/.freehand`.
Credentials are used and refreshed in place. Each game's native sessions and
traces are separate writable mounts from `run/<alias>/run/freehand_sessions/`
and `run/<alias>/run/freehand_trace/`, so account cleanup cannot remove them.
The workspace saves its exact native session ID atomically in
`.freehand_session_id`. Run `python3 analysis_scripts/extract_raw_cost_tokens.py run`
from the repository root to recalculate token totals directly from these sessions.
The same command works during execution and after shutdown, writing
`run/raw_cost_tokens.json`. It reads cumulative metadata and completed journal
records, deduplicates request IDs, and counts each session once across resumptions
and recovery. Cached input and reasoning output are already included in their
respective totals. Live totals exclude requests whose usage has not been recorded
yet; an unfinished trailing journal record is deferred until a later read.
Preserve `freehand_sessions/` when archiving runs. No intermediate FreeHand usage
snapshot is generated or read, and extraction needs no account credentials.

The runner sends prompts through stdin using `freehand --json -p -`. Every
stdout line, including retry events, and every stderr diagnostic updates
`agent.log`; a retrying harness remains active. Native events and process exit
records are retained in `freehand_events.jsonl`, with stderr also saved in
`freehand_stderr.log`.

Native results and exit codes are logged. Like Codex, a nonzero FreeHand exit
ends the agent attempt and enters supervisor recovery if the environment is
nonterminal and recovery attempts remain. A zero exit with valid session history
returns to environment inspection and continuation; native result status does
not decide whether the environment is terminal.
Missing or invalid sessions, inconsistent session IDs, process launch failures,
and local persistence failures enter the supervisor's bounded recovery path.
At environment step zero, recovery starts a fresh native session; after progress,
it must resume the exact saved session. Recoverable native transcript edits can
use FreeHand's last-good transcript. The supervisor stops permanently for a
terminal environment or after exhausting its configured recovery attempts; its
inherited zero exit code on recovery exhaustion does not imply task success.
The single stuck reminder applies per agent attempt and resets during recovery,
as in the Codex baseline. Persistent errors can exhaust recovery attempts; set
`recovery_delay_seconds` to space retries when needed.

FreeHand has no internal sandbox or approval gate, and the pinned runtime has no
built-in web-search tool. Commands run directly inside the existing experiment
container. Docker resources and networking remain controlled by the controller.
Linux child subreaping tracks native shells even when they create separate process
sessions: background jobs can survive successful model turns, but all owned
processes are stopped and reaped when the agent attempt ends, is interrupted,
or is replaced during recovery.

The supervisor checks activity every five seconds, with a default two-hour
inactivity timeout. On shutdown it sends SIGTERM to the agent; an active
FreeHand turn receives SIGINT so native interrupted state can be saved. The
supervisor allows up to 30 seconds for the agent to exit, then forces it to stop
and reclaims remaining descendants before starting recovery. SIGTERM and Ctrl-C
to the supervisor also follow this cleanup path. Commands started with `sudo`
are included: cleanup uses a privileged signal helper only when ordinary
signalling is denied, after verifying process identity and ancestry.

The Dockerfile preserves the Codex baseline's scientific Python apt packages and
installs the pinned PyPI package `freehand-ai==0.1.5` through
`FREEHAND_VERSION`. FreeHand's dependencies live in `/opt/freehand`; only its executable
is exposed on `PATH`, so task commands using system `python3` retain the installed
scientific packages. Keep the agent and account-tool FreeHand versions aligned.

## Verification

Run the ordinary tests without credentials or Docker:

```bash
python3 -m pytest -q tests/test_freehand_*.py
```

These include real Linux subprocess tests for stale-agent recovery, abrupt agent
exit, terminal stopping, SIGTERM/Ctrl-C, and detached jobs that ignore SIGTERM.
They also verify cleanup leaves pre-existing unrelated children alive.

With a built FreeHand agent image, exercise its real CLI, resume, usage counters,
and detached shell cleanup offline, including root-owned jobs created by `sudo`:

```bash
FREEHAND_NATIVE_DOCKER_TESTS=1 FREEHAND_NATIVE_TEST_IMAGE=YOUR_IMAGE \
  python3 -m unittest tests.test_freehand_native
```

This optional test uses synthetic model responses, disables container networking,
and never reads real accounts. Live ChatGPT login and inference are verified by
the account preparation/check commands instead.
