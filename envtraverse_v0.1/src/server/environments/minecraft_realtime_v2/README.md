# Real-Time Minecraft v2

Select `environment: minecraft_realtime_v2` to capture display changes and write
telemetry asynchronously. The [original environment](../minecraft_realtime/README.md)
remains available as `minecraft_realtime` for comparisons with periodic capture.
Both versions use the same tasks and action format. The launcher selects the
matching host runtime and Docker images. When starting the runtime manually,
use the scripts in this directory. Mixing the two versions fails at startup.

Real-time Minecraft Java 1.21.1 survival for EnvTraverse. Each `games` entry selects
one task from a declarative, versioned task catalog. Each attempt gets a fresh
world, its own graphical client and server, and a private evaluator. The world
continues running between actions and while the agent thinks.

The agent receives pixels and controls. Inventory, kill/crafting counters, task
evaluation, Docker access, and recordings remain outside the agent workspace.

## Run an experiment

Requirements: Linux, Python 3.10+, Docker with Compose, and enough CPU/RAM for
graphical Minecraft. The existing client uses software rendering. The Python
host runtime uses the standard library. The ordinary EnvTraverse launcher also
requires its normal dependencies and configured model account/backend.

From the EnvTraverse source directory:

```bash
cp run_config_examples/run_config_minecraft_realtime_v2.yaml /path/to/experiment/run_config.yaml
# Edit the model, account, tasks, and environment parameters.
python3 run_controller_mc.py --run-root /path/to/experiment --accept-eula
```

Use `--accept-eula` only after accepting the [Minecraft EULA](https://www.minecraft.net/eula).
`EULA=true` is also accepted. Each launch runs `docker build` once per default
Minecraft image before starting any tasks. Docker reuses cached layers and picks
up changes to the server, client, or input bridge automatically. A failed build
stops the launch. The wrapper starts the external runtime, runs the ordinary
controller, and cleans up its own Minecraft sessions.

The server and client use separate Dockerfiles. Editing the Java observer rebuilds
the server mod. Editing client or bridge code updates the client image. Client
tests, host code and experiment configuration are outside the images' inputs.
Set `MC_SERVER_IMAGE` or `MC_CLIENT_IMAGE` to a custom local tag or image ID to
manage that image yourself. The other default image still builds automatically.

Both images pin their bases by digest and use Minecraft 1.21.1 with Fabric
Loader 0.16.10. The server runs the observer. The client loads only the
[menu guard](game/client/menu_guard) and needs no Fabric API. The client image
includes the Fabric launch profile and locks its Python dependencies, including
PortableMC 5.0.6. Ubuntu packages use the versions available when the system
package layer is built.

The client verifies both menu modifications before reporting readiness for
each launch. Older custom client images must be rebuilt. The host checks
`menu_guard_version` in client health before starting a session.

The client builds [GLFW 3.4](https://github.com/glfw/glfw/releases/tag/3.4) from
checksum-verified source with a [small X11 patch](game/client/glfw-x11-rollover.patch).
This keeps previously used keys working when the X11 millisecond counter wraps
every 49.7 days of host uptime. The game loads the patched library from
`/opt/envtraverse/libglfw.so`. See the [keyboard regression test](../../../../docs/testing.md#minecraft-keyboard-rollover).

Docker caches Minecraft assets and server libraries before copying runtime code.
Ordinary code edits reuse those downloads. A cold or cleared cache, or a change
to an installation step or its inputs, can require downloading artifacts again.
Each session copies the prepared files locally into fresh volumes. Worlds, player
state, options, and authentication are separate.
The client checks a versioned asset marker and skips its installation phase.
A custom/incomplete client image can still use three bounded installation retries
before the single game launch; gameplay is never automatically restarted.

The host runtime manages the `minecraft-realtime-v2-server` and `minecraft-realtime-v2-client`
images separately from EnvTraverse's agent/server/proxy images. Minecraft asset
preparation and reuse require no changes to `src/build_dockers.sh`; the ordinary
EnvTraverse image build and cleanup behavior stays unchanged.

Each default build gets a unique `:run-<uuid>` tag alongside `:latest`.
The runtime resolves the unique tag to an image ID and records both in
`run_mc/runtime.json`. All sessions use those IDs even if another experiment
rebuilds the shared tags. The launcher removes its own tags after shutdown.
See [image cleanup](../../../../docs/running/README.md#real-time-minecraft)
if a launch is interrupted. Start a new runtime to pick up edits.
Existing `run/` or `run_mc/` outputs are never overwritten; choose a new run root.
The runtime uses a private offline-mode server, with no published Minecraft port.
Microsoft account authentication is not configured by this first integration.

List task IDs and instructions:

```bash
bash src/server/environments/minecraft_realtime_v2/host_runtime/list_tasks.sh
```

The standalone host service also builds automatically. To prepare the images in
advance, run `bash src/server/environments/minecraft_realtime_v2/host_runtime/setup.sh`.
Start the service with the following command.

```bash
bash src/server/environments/minecraft_realtime_v2/host_runtime/run.sh \
  --run-root /path/to/experiment --accept-eula --spectator-port 8766
# In another terminal, after runtime readiness:
python3 run_controller.py --run-root /path/to/experiment
```

The environment server mounts `run_mc/socket` at `/run/minecraft-realtime`, alongside
any configured shared RAM directories.
Its adapter talks to `/run/minecraft-realtime/runtime.sock`; Docker stays on the host.
The controller assigns a private UUID to each attempt. Do not set `session_id`
yourself in experiment configuration.

## Parameters

| Parameter | Default | Meaning |
| --- | --- | --- |
| `minecraft_task_timeout_seconds` | `1800` | Wall-clock seconds after readiness. Accepts any positive, finite duration. |
| `difficulty` | `normal` | `peaceful`, `easy`, `normal`, or `hard` |
| `hardcore` | `false` | Requires hard difficulty; normal death/respawn otherwise allowed |
| `seed` | `123456` | Signed 64-bit world seed; recorded with the attempt |
| `width`, `height` | `960`, `540` | Frame dimensions and mouse-coordinate bounds |
| `render_fps` | `60` | Integer multiples of 10 from `10` through `250` cap client rendering. `260` selects unlimited rendering. |
| `record_fps` | `1` | Target JPEG archive rate from `0` to `60` frames per second. Set `0` to disable archiving. |
| `startup_timeout_seconds` | `600` | Separate budget for Minecraft startup/downloads |

The client captures the display when XDamage reports an update, up to an
internal limit of 60 captures per second. It combines updates that arrive
during capture and JPEG encoding. If no update arrives, the next capture
starts after `max(0.1, 2 / render_fps)` seconds from the previous capture
start. This gives 200 ms at 10 FPS and 100 ms at 20 FPS and above, including
unlimited rendering. If XDamage is unavailable, capture continues periodically
at that interval. The private bridge reports `capture_mode` as `xdamage` or
`periodic` in `/health`.

Cursor motion has no separate capture trigger. If the display stays unchanged,
the inventory cursor's new position may first appear in the fallback capture.

A new JPEG can repeat the previous view or skip intermediate renders. Actual
rates depend on host load. Minecraft normally simulates at 20 ticks per second
independently of rendering. Changing `record_fps` affects only the archive,
which is limited to the available frames. The runtime accepts and ignores
`capture_fps` in older configurations.

Image preparation happens before the runtime starts. Game loading and any
fallback asset installation do not consume `minecraft_task_timeout_seconds`.

**Timeout semantics:** the evaluator records a `timeout` event and permanently
latches failure at the deadline. Minecraft, frame publication, recording, and
existing held controls continue. A goal reached afterwards cannot change that
failed result. The next valid action returns a terminal observation without
applying the requested input; held controls are then released. This does not
interrupt a thinking agent or implement an EnvTraverse/global server timeout.
Success and invalid episodes are also reported through the next action.

Optional [server shutdown timers](../../../../docs/running/README.md#server-shutdown-timers)
are top-level run settings, separate from `minecraft_task_timeout_seconds`.
`server_terminal_grace_seconds` starts after an action reports terminal status to
the server. `server_inactivity_timeout_seconds` can close a session while the
agent is thinking: an existing task result is preserved, otherwise the unfinished
task is cancelled. Closing one session keeps the runtime and other games running.
Both server timers are disabled when omitted.

The client removes **Title Screen** from the death screen and **Disconnect**
from the pause menu and blocks the corresponding exit handlers. This keeps
inventory clicks sent just after death from accidentally quitting the game.
Escape and other menu controls remain available. Respawn keeps its normal
position and 20-tick delay. A script that continues after death can still
click Respawn. Hardcore death still fails the task.

An actual disconnect or restart still invalidates the attempt. There is no
automatic reconnect. Runtime failures are recorded separately from ordinary
task failure.

### Live telemetry and goal detection

The observer captures player state every ten Minecraft ticks (normally twice
per second) and at selected lifecycle changes. One background writer wakes
when a snapshot or gameplay event arrives. It writes events in order to
`telemetry/events.jsonl` and atomically replaces `telemetry/state.json`.
When disk I/O falls behind, the writer retains the newest waiting snapshot.
An item acquired and dropped between observed snapshots can go undetected.
Crafts, kills and dimension changes have separate event records.

The host monitor checks telemetry independently, waiting 100 ms between
polls. Sending an action checks the task deadline and the current verdict
in memory. It never forces a telemetry read. An action can therefore be
accepted between achieving a goal and the monitor detecting it. The task
deadline still wins if the evaluator first sees the goal at or after expiry.

### Temporary outages during play

The runtime allows 600 seconds without fresh telemetry and 600 seconds without
a new live frame. Each recovers independently. The task deadline keeps running.
The five-second snapshot freshness check prevents scoring an old inventory.
The evaluator retains ordered gameplay events while it waits for fresh state.
Confirmed disconnects, a stopped or replaced server and lost scoring events
still invalidate the attempt.

The Java writer retries failed writes after 250 ms and allows up to two seconds
to drain at shutdown. It retains up to 8 MiB of pending event data before
reporting data loss. Failed diagnostic log or archive writes can leave gaps
without ending the game. The runtime
retries writing the final verdict during polling and again at shutdown.
The dedicated server's long-tick watchdog is disabled (`max-tick-time=-1`).
Minecraft network timeouts still apply.

The input bridge allows 300 seconds for an action. The default runtime request
timeout is the larger of 600 seconds and `startup_timeout_seconds`, plus 60 seconds.
An explicit `request_timeout_seconds` overrides it. A stalled write can still
delay an acknowledgement or a timed key release.

## Agent interface

The generated environment description contains the task text, time budget, and
control reference and the current image path. The example config uses:

```yaml
mem_disk_mounts:
  - mount: /latest_frame
    size: 10mb
```

The graphical client atomically replaces `/latest_frame/latest_frame.jpg` directly
in this shared RAM volume. Without that mount, the host publishes to
`/home/user/run/agent_run/latest_frame.jpg`. Reopen the file to read each new image;
concurrent readers see a complete old or new JPEG, including the inventory cursor.
The host waits for a new frame sequence from the bridge and wakes spectators
when it publishes a frame. Spectators and persistent recordings use the same
captured JPEGs in either mode.

An action returns a small `action.json` acknowledgement. The response does
not wait for a key hold to finish or for Minecraft to render the result.
Even the next JPEG may still show the previous view. Reopen the file and
check for the expected change before acting on it. If the HTTP response
was lost, check EnvTraverse's last response. A bridge timeout can return
HTTP 503 even after input was delivered. In that case the last completed
step may predate the input. The session remains usable. Check the game
view before deciding what to send next. The runtime never replays an action.

| Action | Example | Behavior |
| --- | --- | --- |
| `key_down` | `{"id":"key_down","key":"w"}` | Hold until explicitly released |
| `key_up` | `{"id":"key_up","key":"w"}` | Release that key |
| `key_press` | `{"id":"key_press","key":"w","duration_ms":250}` | Press and automatically release after 1–10000 ms; default 250 |
| `mouse_move` | `{"id":"mouse_move","dx":12,"dy":-5}` | Relative camera motion |
| `mouse_move` | `{"id":"mouse_move","x":400,"y":250}` | Absolute GUI motion, origin top-left |
| `mouse_down` | `{"id":"mouse_down","button":"left"}` | Hold a button, e.g. mining |
| `mouse_up` | `{"id":"mouse_up","button":"left"}` | Release that button |
| `mouse_click` | `{"id":"mouse_click","button":"left","x":400,"y":250}` | Move, press, and release; coordinates optional |
| `mouse_scroll` | `{"id":"mouse_scroll","amount":1}` | Scroll the wheel, -10 through 10 |
| `release_all` | `{"id":"release_all"}` | Release all held controls |

Keys: `w a s d e q f 1 2 3 4 5 6 7 8 9 space shift ctrl tab escape`.
Buttons: `left middle right`. Absolute and relative coordinates cannot be mixed.
Actions affect only the specified controls: moving the mouse leaves W held.
Holding W while thinking for ten seconds walks for ten seconds. Timed presses
are useful when that is unwanted. After Minecraft grabs the mouse again, its
first relative movement may be discarded by the vanilla client.

## Observe and review a run

Open the spectator URL printed by the launcher, or read `run_mc/runtime.json`.
The viewer lists sessions and serves the same canonical JPEGs as the agent image file.
It has no control endpoint and does not send key releases. The viewer binds to
loopback by default; use SSH forwarding to view a remote runtime.

```text
run_mc/
  runtime.json
  runtime.log
  socket/runtime.sock
  sessions/<session UUID>/
    session.json
    backend.json
    events.jsonl
    actions.jsonl
    result.json
    verdict_state.json
    telemetry/state.json
    telemetry/events.jsonl
    telemetry/ticks.bin
    frames.jsonl
    frames/*.jpg
    docker.log
    containers.log
```

The formal task definition, settings, seed, task progress/events and final result
are private artifacts. Input records include the applied controls and automatic
release events. The frame manifest records capture sequence/timestamps. The
runtime saves individual JPEGs for later video creation. Sparse frames
miss short events and cannot establish exactly which frame a model read.
Actions plus the seed do not provide deterministic replay of Minecraft.

### Inspect server tick timing

The server observer records completed ticks from server start to shutdown,
including ticks before readiness and after the verdict. The log stays private
and has no effect on the verdict. Look for the binary log in
`run_mc/sessions/<session_id>/telemetry/ticks.bin`.

Run `python3 analysis_scripts/minecraft_realtime/analyze_ticks.py /path/to/experiment`
to [check all sessions for slowdowns](../../../../analysis_scripts/README.md#check-for-minecraft-slowdowns).
The analyzer reads the binary files directly.

After shutdown, export a session's log to CSV with the Python standard library.

```bash
python3 src/server/environments/minecraft_realtime_v2/tick_log.py \
  "/path/to/experiment/run_mc/sessions/<session-id>/telemetry/ticks.bin" > ticks.csv
```

- `tick` matches the Minecraft counter in events and snapshots. Use the tick
  numbers in `initial_state.json` and `verdict_state.json` to locate the evaluated
  part of the run.
- `interval_ms` measures elapsed time between consecutive tick starts. At 20 TPS
  the target is 50 ms. A long interval followed by short ones can reveal a stall
  and recovery. This column is empty for the first tick and after a missing tick.
- `duration_ms` measures elapsed time between Fabric's start and end callbacks,
  including observer snapshot construction. The telemetry writer's disk
  writes run on a separate thread. Tick duration includes time waiting for the CPU.
- `start_ns` and `end_ns` are monotonic offsets from logger initialization.
  `start_unix_ms` uses the wall clock sampled at initialization to approximately
  align ticks with actions and frames.

The server thread places samples in a fixed 2,048-entry buffer. A background
thread writes batches about once per second and drains the buffer on normal
shutdown. A full buffer drops new samples so gameplay can continue. The exporter
retains readable rows and exits with an error if samples were dropped or the
file was cut short. A disk error disables tick logging for that server.

The big-endian binary format starts with eight ASCII bytes `MCTICK01` and a
signed 64-bit Unix timestamp in milliseconds. Each record contains a signed
32-bit tick and two signed 64-bit offsets in nanoseconds (20 bytes per tick,
about 7.2 MB in five hours at 20 TPS). The final record uses tick `-1` followed
by the counts of written and dropped samples.

## Parallel games

Parallelism follows the ordinary runner configuration: `max_parallel_games`
for the API-key backend, or the configured accounts for account-backed runs.
The Minecraft runtime imposes no additional session limit. The host runtime
creates one shared Docker bridge network for all its Minecraft games. Each game
has separate containers/world volumes, a unique server hostname, and a dynamically
allocated loopback control port. Games share network connectivity; their worlds
and controls remain independent. The runtime records its owned network in
`run_mc/network.json` and removes it after all sessions have been cleaned up.
Closing one session leaves the shared network and other sessions running.
The spectator service serves all sessions on one port. Start conservatively
with one or two games when using software rendering.

Every catalog task starts independently. Later goals do not inherit inventory or
world changes from earlier goals. EnvTraverse currently requires unique task IDs
within one `games` list; repeat an experiment in a separate run root for another
seed or attempt. The run seed is reproducible terrain configuration, not a promise
of identical real-time entity behavior.

## Validation

```bash
python3 -m pytest src/server/environments/minecraft_realtime_v2/tests tests/test_minecraft_realtime_launcher.py
```

The unit tests cover action semantics, formal predicates, latched timeout,
terminal reporting on the next action, atomic publishing, session isolation,
spectator permissions, and cleanup. The live smoke entry point exercises the unchanged EnvTraverse HTTP server,
checks frames and held controls across an idle timeout, and verifies that the
next action returns terminal status. It requires Flask and builds the default images
automatically.

```bash
bash src/server/environments/minecraft_realtime_v2/host_runtime/smoke.sh \
  --run-root /tmp/my-minecraft-smoke --accept-eula
```

To validate actual crafting, start a separate runtime and use:

```bash
PYTHONPATH=src/server/environments python3 -m minecraft_realtime_v2.tests.live_crafting \
  --run-root /path/to/experiment
```

That helper creates its own disposable session, uses operator commands only to
prepare the crafting fixture, then crafts two wooden pickaxes using normal GUI
actions. It verifies that the recipe preview earns no credit and shift-click
crafting credits both outputs. It closes its session afterwards.

To test the client menus against the same runtime, run

```bash
PYTHONPATH=src/server/environments python3 -m minecraft_realtime_v2.tests.live_menu_guard \
  --run-root /path/to/experiment
```

This creates a disposable session, tests the old exit coordinates and keyboard
navigation, then verifies that a server kick still invalidates the attempt.
The session's `menu-validation/` directory contains screenshots and a report.

Validation includes a fresh installation with empty asset storage, actual GUI
crafting, two simultaneous games, and the complete timeout/spectator smoke.
Prepared client assets and server libraries also passed validation with networking
disabled. A fresh-session smoke test reused those assets without installation
or downloads.


If startup fails, inspect `run_mc/sessions/<session>/client-logs/launcher.log`
(the launcher prints its exact path). Exhausted installer failures and stopped
containers are detected promptly. Preserve failed-run artifacts and retry in a
new `--run-root`; the launcher deliberately refuses to overwrite existing runs.
