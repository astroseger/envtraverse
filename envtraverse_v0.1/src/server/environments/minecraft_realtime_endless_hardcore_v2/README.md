# Real-Time Minecraft with unlimited one-life attempts

Use `minecraft_realtime_endless_hardcore_v2` to let one agent learn across
fresh worlds. It uses the [v2 game images and task catalog](../minecraft_realtime_v2/README.md).
The agent keeps its conversation, workspace, HTTP session and frame path.

## Run

Copy the [example config](../../../../run_config_examples/run_config_minecraft_realtime_endless_hardcore_v2.yaml)
to a fresh run root as `run_config.yaml`. Choose the tasks and accounts, keep
the socket mount, and follow the [Minecraft launch instructions](../../../../docs/running/README.md#real-time-minecraft).
The example runs at 20 FPS on normal difficulty.

- `difficulty` accepts `easy`, `normal` (default), `hard` and, for compatible
  tasks, `peaceful`. Omit `hardcore`. The environment enforces one life at every difficulty.
- `seed_mode: fixed` (default) regenerates the configured seed on every attempt.
  `seed_mode: sequence` starts at `seed` and increments it by one per retry,
  wrapping at the signed 64-bit boundary.
- `minecraft_task_timeout_seconds` starts when the first world is ready.
  Waiting after death and restarting both count toward this single deadline.

## Retry

Once the runtime detects death, it rejects every action except `{"id":"retry"}`.
Send the following body to `POST /game/action` using the same session token.

```json
{"action":{"id":"retry"}}
```

Stop any background input scripts before retrying. The request waits while the
runtime removes the old containers and volumes and starts a fresh server and
client. The new attempt has no inventory, builds or task progress from previous
attempts. A premature retry or an ordinary action after death returns HTTP 400
and leaves the session open.

Complete the task in a single life. If death and task completion first appear in
the same telemetry check, death takes precedence. A disconnect or infrastructure
failure can still end the run.

The overall verdict is in `run_mc/sessions/<session_id>/result.json`.
Each `attempts/000001/`, `attempts/000002/`, etc. under that session has its own
settings, recordings, actions, telemetry and result.

## Live test

From the repository root, start a disposable runtime in one terminal. The
launcher requires Docker and acceptance of the [Minecraft EULA](https://www.minecraft.net/eula).

```bash
bash src/server/environments/minecraft_realtime_endless_hardcore_v2/host_runtime/run.sh \
  --run-root /tmp/endless-test --spectator-port 0 --accept-eula
```

In another terminal, run the fixture. It gives the player items, kills the
player, checks input rejection, verifies fresh volumes and completes the task
in the second world. It needs no agent account. Stop the runtime with Ctrl-C
after both tests.

```bash
for mode in fixed sequence; do
  PYTHONPATH=src/server:. python3 -m environments.minecraft_realtime_endless_hardcore_v2.tests.live_retry \
    --run-root /tmp/endless-test --seed-mode "$mode"
done
```
