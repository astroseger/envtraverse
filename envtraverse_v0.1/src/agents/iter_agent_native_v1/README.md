# Native Iter v1

`iter_agent_native_v1` runs Iter's [`chatgpt-subscription-pr` branch](https://github.com/astroseger/iter/tree/chatgpt-subscription-pr).
The agent and account images both pin [commit f1f208c](https://github.com/astroseger/iter/commit/f1f208c4a0cc791c90ba274a47407faaa301243d).
The agent image accepts a full Git commit hash in `agent_docker_build_args.ITER_COMMIT`.

## Run the counter example

From `envtraverse_v0.1/`, use a fresh run root so previous results stay intact.

```bash
./iter_chatgpt_accounts/prepare_account.sh iter_chatgpt_accounts/account01
run_root=$(mktemp -d)
echo "$run_root"
python3 run_controller.py --run-config run_config_examples/run_config_iter.yaml \
    --run-root "$run_root" --accounts-dir "$PWD/iter_chatgpt_accounts"
```

To reuse an existing login in `~/.config/iter/default.json`, set `accounts: [iter]`
in a copy of [the example](../../../run_config_examples/run_config_iter.yaml)
and pass `--accounts-dir "$HOME/.config"`. This mounts only `~/.config/iter`.
It must contain only the default profile, host ID and Iter's lock files.
The [account guide](../../../iter_chatgpt_accounts/README.md) covers profiles,
remote login and checks. The controller checks the requested model with a live
request before running games. Both checks and games consume ChatGPT plan usage.

## Execution

1. The host prepares the bundled [client](agent/client/) and combines
   [main_prompt.md](agent/prompts/main_prompt.md) with
   [continuation_string.txt](agent/prompts/continuation_string.txt) for the initial task.
2. The launcher prepares a fresh writable workspace at `/home/user/run/agent_run/`.
   It places Iter's core Python modules in `iter/`, installs the environment's
   public helper files in the workspace and starts the client. A terminal
   initial response ends the run immediately.
3. The launcher replaces itself with Iter. The `user` channel delivers
   one multiline user message containing the instructions and initial client
   output. Iter's own `prompt.txt`, tool loop, context management, memory and
   self-programming behavior remain active. The channel logs outbound messages.
   The controller selects the ChatGPT plan with `LLM_BACKEND=chatgpt` and sets
   `TOOL_CHOICE=required`, so Iter requests at least one tool call per turn.
   A `send` or `nop` call also counts.
4. The server and shared controller stop the container. There is no agent
   supervisor, recovery loop, continuation prompt or stuck reminder.
   Iter can choose new work after `nop` and spend tokens until shutdown.

### Settings

| Inside `agent_parameters` | Default | Purpose |
| --- | --- | --- |
| `model` | Required | Plain ChatGPT model ID |
| `reasoning_effort` | Required | Effort supported by the chosen model |
| `additional_prompt_text` | Empty | Optional text between the baseline task and stop instructions |
| `dynamic_timeout` | 300 seconds | Iter worker timeout for tools, channels and transformations |
| `http_read_timeout_seconds` | 3900 seconds | Client HTTP read timeout |

The initial client startup runs outside Iter. For later moves invoked through a
tool, allow enough time in **both** timeout settings. A tool timeout can interrupt
a move whose action the server has already accepted. Check the saved session
before repeating an action.

Iter's system prompt asks for explicit permission to add features. To encourage
self-programming, uncomment `additional_prompt_text` in the example.

The top-level `server_terminal_grace_seconds` defaults to 10 and
`server_inactivity_timeout_seconds` defaults to 7200 for this agent.
The latter measures time since server readiness or successful initialization
or action. Neither timer imposes a total runtime limit. Explicit `null` disables
the corresponding timer. Disabling both can leave Iter running indefinitely.

### Python and output files

Iter, its native Python tool, and shell commands using `python` or `python3`
share `/opt/iter-venv`. This environment includes Iter's dependencies and
has access to Ubuntu's scientific libraries through `--system-site-packages`.
Use `/usr/bin/python3` explicitly to run with only the system environment.

Iter runs `python -u iter/iter.py` from `agent_run/`. Its tools share that
working directory, alongside `tools/`, `channels/`, `transformations/`, `memory/`
and `prompt.txt`. A task file named `agent_run/inspect.py` no longer shadows
Python's `inspect` module in Iter's workers. The `iter/` directory remains
writable, so a file named `iter/inspect.py` can still break tool discovery.

Workspace modules are outside the native Python tool's default import path.
Run a local script with `python3 script.py` in the shell, or use
`sys.path.append(os.getcwd())` in a native Python snippet before importing a
workspace helper.

Within `run/<alias>/run/`, keep `agent.log` for native output and token analysis,
`initial_prompt.md` for the full task, `messages.jsonl` for channel messages, and
`agent_run/` for Iter's working files. Iter trims `agent_run/experience.json`
during long runs. Its `transcript.txt` keeps the last 10 textual channel messages
and successful sends in the model's context. The initial task can drop out of
this transcript as newer messages arrive. Each game starts with fresh history,
loop state and transcript. Only the account directory persists across games.

## Offline smoke test

With a locally built agent image, run the native workers, client and SDK against
synthetic responses with Docker networking disabled.

```bash
docker build --build-arg USER_ID="$(id -u)" --build-arg GROUP_ID="$(id -g)" \
    -f src/agents/iter_agent_native_v1/Dockerfile -t iter-agent:test src
ITER_NATIVE_DOCKER_TESTS=1 ITER_NATIVE_TEST_IMAGE=iter-agent:test \
    .venv-tests/bin/python -m pytest -q tests/test_iter_native.py
```
