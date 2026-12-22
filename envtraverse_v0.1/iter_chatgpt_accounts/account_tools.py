"""Manage one native Iter ChatGPT profile per account directory, in place."""
from __future__ import annotations

import argparse
import csv
import io
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import uuid

if __package__:
    from . import account_locks
else:
    import account_locks


SCRIPTS = Path(__file__).resolve().parent
DATA_PATH = "/home/user/.config/iter"
ITER_PYTHON = "/opt/iter-venv/bin/python"
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
CREDENTIAL_FILES = ("default.json", "host-id")
LOCK_FILES = ("default.lock", ".host-id.lock")


def validate_model_settings(model: object, reasoning_effort: object) -> None:
    if (not isinstance(model, str) or not model or model.startswith("-")
            or "/" in model or "#" in model or any(c.isspace() for c in model)):
        raise ValueError("Iter model must be a plain ChatGPT model ID without a provider prefix or #variant")
    if reasoning_effort not in EFFORTS:
        raise ValueError("Iter reasoning_effort must be one of " + ", ".join(EFFORTS))


def validate_account_directory(account: Path, *, login: bool = False) -> None:
    """Inspect file types only. Iter itself validates and refreshes the grant."""
    if account.is_symlink() or not account.is_dir():
        raise RuntimeError(f"Expected a dedicated Iter account directory without symlinks: {account}")
    for name in (*CREDENTIAL_FILES, *LOCK_FILES):
        entry = account / name
        required = not login and name in CREDENTIAL_FILES
        if entry.is_symlink() or ((required or entry.exists()) and not entry.is_file()):
            raise RuntimeError(f"Iter account requires a regular {name} file. Run prepare_account.sh for {account}.")
    # The complete directory must be writable for native atomic token rotation.
    # Never expose a second profile through the same mount.
    if any(path.name not in (*CREDENTIAL_FILES, *LOCK_FILES) for path in account.iterdir()):
        raise RuntimeError(f"Use a dedicated Iter directory containing only the default profile: {account}")


def account_args(account: Path) -> list[str]:
    """Docker's --mount accepts CSV and defaults to a read/write bind."""
    mount = io.StringIO()
    csv.writer(mount, lineterminator="").writerow(
        ["type=bind", f"source={account}", f"target={DATA_PATH}"])
    return ["--mount", mount.getvalue(), "-e", f"ITER_CHATGPT_HOME={DATA_PATH}",
            "-e", "ITER_CHATGPT_PROFILE=default"]


def build_image() -> str:
    result = subprocess.run(["bash", str(SCRIPTS / "build_docker.sh"), "--if-missing"],
                            check=True, stdout=subprocess.PIPE, text=True)
    return result.stdout.strip()


# A single provider call checks the configured model and reasoning effort.
# Starting iter.py would enter the autonomous tool loop.
LIVE_CHECK = """import sys, uuid
sys.path.insert(0, '/opt/iter')
from chatgpt_auth import Account, ChatGPTError
from chatgpt_provider import ChatGPT

def fail(message):
    # Reserve stdout for PING or a display-safe error. Docker owns stderr.
    print("ITER_CHECK_ERROR", message)
    raise SystemExit(1)

try:
    client = ChatGPT(Account(), str(uuid.uuid4()), timeout=60, effort=sys.argv[2])
    response, _ = client.complete(
        sys.argv[1], '', messages=[{'role': 'user', 'content': 'Reply with exactly PING and nothing else.'}],
        tools=[], tool_choice='auto')
except ChatGPTError as exc:
    fail(exc)
message = response.choices[0].message
if message.tool_calls or message.refusal or (message.content or '').strip() != 'PING':
    fail("Iter did not return the expected PING.")
print('PING')
"""


def stop_container(name: str) -> None:
    """Stop any surviving check/login container before releasing the lock."""
    previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        result = subprocess.run(["docker", "rm", "--force", name],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode:
            # A container with --rm may already have disappeared.
            remaining = subprocess.run(["docker", "ps", "--all", "--format", "{{.Names}}"],
                                       capture_output=True, text=True, timeout=15)
            if remaining.returncode or name in remaining.stdout.splitlines():
                raise RuntimeError(f"Could not confirm cleanup of {name}. Check it before reusing the account.")
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_container(account: Path, image: str, args: argparse.Namespace) -> None:
    if not image or image.startswith("-") or any(c.isspace() for c in image):
        raise ValueError("Invalid Iter Docker image name.")
    login = args.command == "prepare"
    name = f"iter-account-{uuid.uuid4().hex}"
    command = ["docker", "run", "--rm", "--init", "--pull=never", "--name", name, *account_args(account)]
    if login:
        # The native OAuth callback listens on 127.0.0.1. Share host networking
        # only for this command so a host browser or SSH tunnel can reach it.
        command += ["--network", "host", image, ITER_PYTHON, "/opt/iter/chatgpt_cli.py",
                    "login", "--no-browser", "--port", str(args.port)]
    else:
        command += [image, ITER_PYTHON, "-c", LIVE_CHECK, args.model, args.effort]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                capture_output=not login, timeout=args.timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        stop_container(name)
        raise
    if result.returncode:
        stop_container(name)
        # Iter's ChatGPTError is safe to display. Accept only a single marked line.
        if not login:
            error = re.fullmatch(rb"ITER_CHECK_ERROR ([ -~]{1,1024})\r?\n?", result.stdout)
            if error:
                raise RuntimeError(f"Iter check failed (exit {result.returncode}). {error[1].decode()}")
        # Never forward arbitrary diagnostics, responses or headers to runner logs.
        http = re.search(rb"\bHTTP [1-5][0-9]{2}\b", result.stderr or b"")
        detail = f", {http.group().decode()}" if http else ""
        raise RuntimeError(f"Iter {args.command} failed (exit {result.returncode}{detail}). "
                           "Check the account grant, model and reasoning effort.")
    if not login and result.stdout.strip() != b"PING":
        raise RuntimeError("Iter ChatGPT live check did not return PING.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "check"):
        command = commands.add_parser(name)
        command.add_argument("account", type=Path, help="Dedicated host account directory")
        command.add_argument("--lock-fd", type=int, help="Inherit a controller-held account lock")
        command.add_argument("--image", help="Use a compatible existing Iter image")
        command.add_argument("--timeout", type=float, default=900 if name == "prepare" else 120)
        if name == "prepare":
            command.add_argument("--resume", action="store_true", help="Retry login for this account")
            command.add_argument("--port", type=int, default=1455)
        else:
            command.add_argument("--model", default="gpt-6.1-sol")
            command.add_argument("--effort", choices=EFFORTS, default="high")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a positive finite number of seconds")
    login = args.command == "prepare"
    if login and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    os.umask(0o077)

    def interrupt(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        if not login:
            validate_model_settings(args.model, args.effort)
        account = args.account.expanduser().absolute()
        if login:
            account.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with account_locks.account_lock(account, kind="iter", inherited_fd=args.lock_fd):
            account_locks.ensure_account_not_in_use(account)
            if login:
                if account.exists() and not args.resume:
                    raise RuntimeError("Account already exists. Use --resume to retry login.")
                account.mkdir(mode=0o700, exist_ok=True)
            validate_account_directory(account, login=login)
            run_container(account.resolve(), args.image if args.image is not None else build_image(), args)
            validate_account_directory(account)
        print(f"Iter account prepared: {account}" if login else f"Iter ChatGPT check passed (PING, {args.model}).")
    except subprocess.TimeoutExpired:
        print("Iter account operation timed out.", file=sys.stderr)
        return 124
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Account data was retained.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
