# Iter ChatGPT accounts

Use one dedicated directory per account with Iter's native ChatGPT login. The
scripts need Linux, Bash, Docker, Python 3.10+, `sha256sum` and `flock`. This
folder also works standalone. Docker installs the pinned
[Iter fork](https://github.com/astroseger/iter/tree/chatgpt-subscription-pr)
using the same checkout as `iter_agent_native_v1`.

## Prepare an account

Run these commands from `envtraverse_v0.1`. Both commands build the helper
image if needed. Login uses Iter's standalone `/opt/iter/chatgpt_cli.py`
inside the container. If you pass `--image IMAGE`, use an image that supports
this login command.

```bash
./iter_chatgpt_accounts/prepare_account.sh iter_chatgpt_accounts/account01
./iter_chatgpt_accounts/check_account.sh iter_chatgpt_accounts/account01 \
    --model gpt-6.1-sol --effort high
```

Open the printed URL in a browser and grant Iter access to your ChatGPT plan.
Login uses host networking to receive the OAuth callback at `127.0.0.1:1455`.
For a remote machine, first run `ssh -L 1455:127.0.0.1:1455 HOST` from your
local computer, then start login on the remote machine. Use `--port PORT`
to choose another port and update the tunnel accordingly. If interrupted,
retry with `--resume` to retain the original registration.

The check calls Iter's ChatGPT provider with a single prompt requesting
`PING`. This consumes subscription quota. The controller runs the same check
with the selected agent image, model and reasoning effort once per reserved
account before scheduling games. Neither operation forwards an API key.
Use `--timeout SECONDS` to adjust the Docker operation timeout (900 seconds
for login, 120 for checks).

## Run an experiment

Start with [run_config_iter.yaml](../run_config_examples/run_config_iter.yaml).
The controller looks for the account names listed in `accounts` under
`<run-root>/iter_chatgpt_accounts`. Use `--accounts-dir DIR` to select a
different parent directory.

```bash
python3 run_controller.py --run-config run_config_examples/run_config_iter.yaml
```

You can also reuse your existing Iter login **in place** if
`~/.config/iter` holds only Iter's default profile. Copy the example YAML
to `run_config.yaml` and set `accounts: [iter]` in that file. Then run

```bash
python3 run_controller.py --accounts-dir "$HOME/.config"
```

Only `~/.config/iter` is mounted. The agent can access all files in that
directory. Use a dedicated account for untrusted tasks. A directory with
additional profiles or unrelated files is rejected to avoid exposing them.
Keep the original credential directory in place because refresh rotates tokens.

## Storage and locks

Each account directory contains `default.json`, `host-id`, and optionally
`default.lock` and `.host-id.lock`. The profile holds plaintext OAuth tokens.
Keep it private. The mount at `/home/user/.config/iter` is read/write so Iter
can replace `default.json` atomically. Game history, tools and memory live in
each game's workspace, so account cleanup between games is unnecessary.

Scripts and the controller take the same sibling lock
`.<account-name>.iter.lock` and reject active Docker users of the account.
The controller passes its lock to the checker using `--lock-fd`. Leave lock
files in place and avoid direct concurrent use of a reserved account. Iter
separately locks the profile during token refresh.

## Offline Docker test

The following test uses synthetic credentials and disables container
networking. The first image build needs network access and sends only the
Dockerfile to Docker.

```bash
ITER_ACCOUNTS_TEST_IMAGE="$(./iter_chatgpt_accounts/build_docker.sh --if-missing)" \
  python3 -B -m unittest tests.test_iter_chatgpt_accounts -v
```
