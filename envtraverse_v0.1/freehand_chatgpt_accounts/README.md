# FreeHand ChatGPT accounts

Native FreeHand ChatGPT login tooling, pinned to the PyPI package
`freehand-ai==0.1.5`. Requires Linux, Bash, Python 3.10+,
Docker and `flock`; FreeHand is installed only in Docker. This folder is
self-contained and can be copied without the rest of EnvTraverse.

```bash
./freehand_chatgpt_accounts/build_docker.sh --if-missing
./freehand_chatgpt_accounts/prepare_account.sh /path/to/accounts/freehand01
./freehand_chatgpt_accounts/check_account.sh /path/to/accounts/freehand01
./freehand_chatgpt_accounts/clean_account.sh /path/to/accounts/freehand01
```

Every online command binds the **original complete account directory read/write**
at `/home/user/.freehand`, with `FREEHAND_HOME` set to that path. FreeHand replaces
`auth.json` atomically when refreshing tokens; mounting the directory preserves
those writes. Credentials are never copied into images or into online clones.
Use a dedicated FreeHand account directory: Codex and OpenCode credentials are
different grants and cannot be imported as FreeHand sign-ins.

Preparation runs `freehand login chatgpt --no-browser --port 1455`. Follow the
printed browser URL and allow ChatGPT plan usage. This is a browser callback flow,
not device-code login. The Linux login container uses host networking so its
loopback callback is accessible from the host browser. On a remote machine,
forward the chosen port with SSH (for example `ssh -L 1455:localhost:1455 HOST`)
before opening the URL locally. `--port PORT` selects another callback port; use
the same port for your SSH tunnel. An interrupted login retains the directory:
retry with `prepare_account.sh ACCOUNT --resume`.

Checks require a native ChatGPT plan grant and stable `host_id`, then make a live
request and require a successful final `PING`. They consume subscription quota
and create history. `--model gpt-6.1-sol --effort high` selects the model/effort;
`FREEHAND_MODEL` also sets the standalone check's default model. Checks explicitly
select ChatGPT authentication with the official OpenAI endpoint, isolate settings
in memory, and do not overwrite account configuration. Host API keys are never
forwarded. Failures report a safe category, HTTP status and recognized error codes
when available. Raw error payloads and credentials are never printed.

Cleanup preserves `auth.json`, `host_id` and `auth.lock` in place, without changing
their bytes or inodes. It deletes all other account state, including sessions,
traces, caches and customization, then writes a minimal ChatGPT configuration
with no configured hooks/MCP servers or model-catalog download. It makes no model
request and needs no account-tools image. The controller invokes cleanup before
fresh games; in-game recovery retains the active history. Run artifacts must be
saved by the agent before another fresh-game cleanup.

Cleanup recreates empty `sessions/` and `trace/` directories owned by the host
user before the game mounts its output directories there. This prevents Docker
from creating root-owned mount targets that would block later standalone checks.
Checks also repair an empty, inaccessible directory left by an older run by
removing and recreating that directory under the account lock. They leave
credentials untouched. Nonempty directories with incorrect ownership are
retained and produce an ownership error; repair their ownership before retrying.

All operations take the same exclusive, nonblocking sibling
`.<account-name>.freehand.lock` used by the controller and reject surviving Docker
containers mounting the account. Do not delete lock files to unlock them. Direct
FreeHand use must cooperate with this advisory lock; the native `auth.lock`
separately serializes refresh-token rotation. Account symlinks are rejected.

All commands accept `--lock-fd FD` to inherit a controller-held lock and `--image
IMAGE` to use a compatible existing image (unused by cleanup). `--timeout SECONDS`
limits each online container, defaulting to 900 for login and 120 for checks;
timeout/interruption stops that named container before releasing the lock.

Image tags include the package version and host UID/GID. Builds share a lock, reuse
existing images with `--if-missing`, and send only the Dockerfile as build context.
The CLI is installed in `/opt/freehand` and linked at `/usr/local/bin/freehand`;
the agent image uses the same installation contract. FreeHand itself has no
sandbox or approval prompt. This account-tools image does not add one.

Credential-free tests:

```bash
python3 -B -m unittest discover -s tests -p 'test_freehand_chatgpt_accounts.py' -v
```

An optional Docker test uses synthetic credentials and disables networking. It
checks native token rotation and atomic replacement through the original mount:

```bash
FREEHAND_ACCOUNTS_DOCKER_TESTS=1 python3 -B -m unittest discover \
  -s tests -p 'test_freehand_chatgpt_accounts.py' -v
# FREEHAND_ACCOUNTS_TEST_IMAGE can select an existing compatible image.
```

Upstream: [PyPI release](https://pypi.org/project/freehand-ai/0.1.5/),
[authentication source](https://github.com/microsoft/FreeHand/blob/v0.1.5/src/freehand/runtime/auth.py),
[CLI usage](https://github.com/microsoft/FreeHand/blob/v0.1.5/docs/usage.md).
