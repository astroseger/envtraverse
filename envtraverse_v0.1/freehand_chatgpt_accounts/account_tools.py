"""Standalone, in-place ChatGPT account tools for the pinned FreeHand harness."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import uuid

if __package__:
    from . import account_locks as shared_account_locks
else:
    import account_locks as shared_account_locks

SCRIPTS = Path(__file__).resolve().parent
DATA_PATH = "/home/user/.freehand"
DEFAULT_MODEL = "gpt-6.1-sol"
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
PRESERVED = frozenset({"auth.json", "host_id", "auth.lock"})
RUNTIME_DIRECTORIES = ("sessions", "trace")
SAFE_SETTINGS = {"provider": "openai-responses", "auth": "chatgpt",
                 "api_base": "https://api.openai.com/v1", "model_catalog_url": None,
                 "hooks": {}, "mcp_servers": {}}
PING_PROMPT = "Do not use tools. Reply with exactly the four uppercase letters PING and nothing else."


class AccountError(Exception):
    def __init__(self, message: str, status: int = 1):
        super().__init__(message)
        self.status = status


def account_path(value: str) -> Path:
    path = Path(value).expanduser().absolute()
    if path.is_symlink():
        raise AccountError("The account directory must not be a symlink.")
    path = path.resolve()
    if path in {Path.home().resolve(), Path.cwd().resolve(), SCRIPTS, *SCRIPTS.parents}:
        raise AccountError("Use a dedicated account directory, not a home or project directory.")
    if path.exists() and (not path.is_dir() or path.is_mount()):
        raise AccountError("The account path must be a regular directory, not a file or mount point.")
    return path


def require_chatgpt_account(account: Path) -> None:
    """Inspect only the native grant shape; never return or log credential values."""
    for name in PRESERVED:
        entry = account / name
        if entry.is_symlink() or (entry.exists() and not entry.is_file()):
            raise AccountError(f"The account's {name} must be a regular file, not a symlink.")
    try:
        data = json.loads((account / "auth.json").read_text(encoding="utf-8"))
        active = data.get("active") if isinstance(data, dict) else None
        accounts = data.get("accounts") if isinstance(data, dict) else None
        record = accounts.get(active) if isinstance(accounts, dict) and isinstance(active, str) else None
        valid = (isinstance(record, dict) and record.get("plan_usage") is True
                 and all(isinstance(record.get(key), str) and record[key]
                         for key in ("refresh_token", "client_id")))
        host_id = (account / "host_id").read_text(encoding="utf-8").strip()
        valid = valid and host_id.startswith("urn:uuid:")
    except (OSError, ValueError, TypeError):
        valid = False
    if not valid:
        raise AccountError("No usable native FreeHand ChatGPT plan grant and host_id. Run prepare_account.sh first.")


@contextmanager
def account_lock(account: Path, inherited_fd: int | None = None):
    try:
        with shared_account_locks.account_lock(account, kind="freehand", inherited_fd=inherited_fd) as fd:
            yield fd
    except shared_account_locks.AccountLockError as exc:
        raise AccountError(str(exc)) from None


def build_image() -> str:
    result = subprocess.run(["bash", str(SCRIPTS / "build_docker.sh"), "--if-missing"],
                            stdout=subprocess.PIPE, text=True)
    if result.returncode:
        raise AccountError("Could not build/find the FreeHand account-tools image.", result.returncode)
    image = result.stdout.strip()
    if not image or any(char.isspace() for char in image):
        raise AccountError("The image builder returned an invalid image name.")
    return image


def bind_mount(account: Path) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="").writerow(
        ["type=bind", f"source={account}", f"target={DATA_PATH}"])
    return buffer.getvalue()


def safe_failure_diagnostics(stdout: bytes | str | None, stderr: bytes | str | None = None) -> str:
    """Classify native failure output without echoing messages, headers, or model text.

    FreeHand puts service errors in result.summary and Python startup/refresh
    failures on stderr. Both can contain secrets. Only fixed categories, known
    native statuses/error codes, and three-digit HTTP statuses may leave here.
    Successful assistant replies and tool output are never diagnostic sources.
    """
    def decode(value):
        if isinstance(value, bytes):
            return value[-131072:].decode("utf-8", "replace")
        return value[-131072:] if isinstance(value, str) else ""

    native_statuses = {"error", "done", "replied", "stopped_usage_limit", "context_full",
                       "stopped_refusal", "stopped_max_turns", "interrupted"}
    terminal_refresh = {"invalid_grant", "invalid_refresh_token", "token_expired",
                        "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}
    known_codes = terminal_refresh | {
        "invalid_client", "invalid_token", "insufficient_quota", "model_not_found",
        "invalid_request_error", "unsupported_parameter", "rate_limit_exceeded",
        "subscription_sharing_usage_limit_exceeded", "context_length_exceeded",
        "account_deactivated", "access_denied", "insufficient_permissions",
    }
    details = [decode(stderr)]
    native_status = None
    structured_http = None
    for line in decode(stdout).splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "result":
            status = event.get("status")
            native_status = status if isinstance(status, str) and status in native_statuses else None
            if native_status not in {"done", "replied"}:
                summary = event.get("summary")
                if isinstance(summary, str):
                    details.append(summary)
        elif kind == "error":
            error = event.get("error", event)
            if isinstance(error, dict):
                for key in ("message", "code", "type"):
                    if isinstance(error.get(key), str):
                        details.append(error[key])
                for key in ("status", "status_code", "http_status"):
                    value = error.get(key)
                    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
                        structured_http = value

    detail = "\n".join(details).lower()
    http_codes = re.findall(r"\bhttp(?:\s+error|\s+status)?[\s:=]+([1-5][0-9]{2})\b", detail)
    http_status = structured_http or (int(http_codes[-1]) if http_codes else None)
    codes = sorted(code for code in known_codes if re.search(r"\b" + re.escape(code) + r"\b", detail))

    stderr_detail = decode(stderr).lower()
    if ("permissionerror" in stderr_detail or re.search(r"\[errno (?:13|30)\]", stderr_detail)
            or "read-only file system" in stderr_detail
            or ("permission denied" in stderr_detail and http_status is None)):
        category = "filesystem_permission_denied"
    elif "modulenotfounderror" in detail or "importerror" in detail:
        category = "harness_dependency_error"
    elif terminal_refresh.intersection(codes):
        category = "authentication_refresh_rejected"
    elif "token refresh failed" in detail:
        category = "authentication_refresh_failed"
    elif ("needlogin" in detail or "not signed in" in detail or "sign-in is no longer valid" in detail
          or http_status == 401 or {"invalid_token", "invalid_client", "account_deactivated"}.intersection(codes)):
        category = "authentication_rejected"
    elif native_status == "stopped_usage_limit" or "subscription_sharing_usage_limit_exceeded" in codes:
        category = "chatgpt_usage_limit"
    elif http_status == 402 or "insufficient_quota" in codes:
        category = "quota_exhausted"
    elif http_status == 403 or {"access_denied", "insufficient_permissions"}.intersection(codes):
        category = "access_denied"
    elif http_status == 404 or "model_not_found" in codes:
        category = "model_or_endpoint_unavailable"
    elif http_status == 429 or "rate_limit_exceeded" in codes:
        category = "rate_limited"
    elif http_status is not None and http_status >= 500:
        category = "service_error"
    elif http_status == 413:
        category = "request_too_large"
    elif http_status in {400, 422} or {"invalid_request_error", "unsupported_parameter"}.intersection(codes):
        category = "invalid_request"
    elif "sslerror" in detail or "certificate verify failed" in detail:
        category = "tls_error"
    elif "gaierror" in detail or "(dns)" in detail or "name or service not known" in detail:
        category = "dns_error"
    elif "timeouterror" in detail or "timed out" in detail or "did not answer in time" in detail:
        category = "network_timeout"
    elif any(text in detail for text in ("urlerror", "connectionerror", "connection failed",
                                         "connection refused", "connection was cut", "no answer from")):
        category = "connection_error"
    elif native_status == "context_full" or "context_length_exceeded" in codes:
        category = "context_limit"
    elif native_status == "stopped_refusal":
        category = "model_refusal"
    elif native_status == "stopped_max_turns":
        category = "turn_limit"
    elif native_status == "interrupted":
        category = "interrupted"
    elif native_status in {"done", "replied"}:
        category = "unexpected_live_check_reply"
    else:
        category = "unclassified_native_failure"

    output = [f"category={category}"]
    if http_status is not None:
        output.append(f"HTTP {http_status}")
    if native_status is not None:
        output.append(f"native_status={native_status}")
    if codes:
        output.append("code=" + ",".join(codes))
    if category == "filesystem_permission_denied":
        output.append("The container user cannot access a required file or directory; check account directory ownership.")
    return "; ".join(output)


class Docker:
    def __init__(self, image: str, timeout: float):
        self.image = image
        self.timeout = timeout

    @staticmethod
    def stop(name: str, operation: str) -> None:
        # Keep account ownership until cleanup finishes, even after a second
        # Ctrl-C/SIGTERM. The --rm container may already have disappeared.
        previous = {number: signal.signal(number, signal.SIG_IGN)
                    for number in (signal.SIGINT, signal.SIGTERM)}
        try:
            try:
                stopped = subprocess.run(["docker", "rm", "--force", name],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                if stopped.returncode == 0:
                    return
                remaining = subprocess.run(["docker", "ps", "--all", "--format", "{{.Names}}"],
                                           capture_output=True, text=True, timeout=15)
                if remaining.returncode == 0 and name not in remaining.stdout.splitlines():
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass
            raise AccountError(f"{operation}: could not stop container {name}. "
                               "Stop it before using this account again.")
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)

    def run(self, account: Path, command: list[str], *, operation: str, login: bool = False):
        name = f"freehand-account-{uuid.uuid4().hex}"
        args = ["docker", "run", "--rm", "--init", "--pull=never", "--name", name,
                "--mount", bind_mount(account), "-e", f"FREEHAND_HOME={DATA_PATH}"]
        if login:
            # FreeHand binds the OAuth callback to loopback. Linux host networking
            # makes that listener reachable by the host browser (or an SSH tunnel).
            args += ["--network", "host", "--interactive"]
            if sys.stdin.isatty() and sys.stdout.isatty():
                args.append("--tty")
        args += [self.image, "bash", "-ec", 'umask 077; exec "$@"', "freehand-account", *command]
        try:
            result = subprocess.run(args, stdin=None if login else subprocess.DEVNULL,
                                    stdout=None if login else subprocess.PIPE,
                                    stderr=None if login else subprocess.PIPE, timeout=self.timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            self.stop(name, operation)
            if isinstance(error, KeyboardInterrupt):
                raise
            raise AccountError(f"{operation} timed out after {self.timeout:g}s.", 124) from None
        if result.returncode:
            self.stop(name, operation)
            diagnostic = safe_failure_diagnostics(result.stdout, result.stderr)
            raise AccountError(f"{operation} failed (exit {result.returncode}): {diagnostic}",
                               result.returncode if result.returncode > 0 else 1)
        return result.stdout


# Pinning the FreeHand package also pins this small use of its native Python API.
# Settings are isolated in memory: checks never overwrite account configuration,
# forward host API keys, load hooks/MCP, or fall back to an API-key credential.
LIVE_CODE = """import json, sys
from pathlib import Path
from freehand import cli, session
settings = json.loads(sys.argv[1])
session.load_settings = lambda: dict(settings)
session.context_block = lambda *args, **kwargs: ''
raise SystemExit(cli.run_print(sys.argv[2], Path.cwd(), settings, as_json=True))
"""


def live_command(model: str, effort: str = "high") -> list[str]:
    if not isinstance(model, str) or not model or any(c.isspace() for c in model) or "/" in model or "#" in model:
        raise AccountError("Use a native OpenAI model name without a provider prefix or variant.", 2)
    if effort not in EFFORTS:
        raise AccountError("Unsupported FreeHand reasoning effort.", 2)
    settings = dict(SAFE_SETTINGS, model=model, reasoning_effort=effort,
                    request_max_retries=0, stream_max_retries=0, retry_budget_s=0,
                    unbounded_connection_retries=False)
    return ["/opt/freehand/bin/python", "-c", LIVE_CODE, json.dumps(settings), PING_PROMPT]


def validate_ping(output: bytes) -> None:
    try:
        events = [json.loads(line) for line in output.decode().splitlines() if line.strip()]
    except (ValueError, UnicodeError):
        raise AccountError("Live check returned invalid JSON output.") from None
    if not events or not all(isinstance(event, dict) for event in events):
        raise AccountError("Live check returned no valid events.")
    results = [event for event in events if event.get("type") == "result"]
    if (len(results) != 1 or events[-1] is not results[0] or results[0].get("status") != "done"
            or results[0].get("summary") != "PING"
            or any(event.get("type") == "error" for event in events)):
        raise AccountError("FreeHand live check did not complete with exactly PING: "
                           + safe_failure_diagnostics(output))


def check(docker: Docker, account: Path, model: str, effort: str = "high") -> None:
    require_chatgpt_account(account)
    ensure_runtime_directories(account)
    print(f"Running a live ChatGPT check with {model}...", file=sys.stderr, flush=True)
    validate_ping(docker.run(account, live_command(model, effort), operation="FreeHand account live check"))
    print(f"Account OK: ChatGPT returned PING ({model}).")


def prepare(docker: Docker, account: Path, port: int = 1455) -> None:
    account.mkdir(mode=0o700, exist_ok=True)
    print("Open the FreeHand sign-in URL below in your browser. Allow ChatGPT plan usage.", flush=True)
    docker.run(account, ["freehand", "login", "chatgpt", "--no-browser", "--port", str(port)],
               operation="FreeHand ChatGPT login", login=True)
    require_chatgpt_account(account)
    print(f"Account prepared: {account}")


def ensure_runtime_directories(account: Path) -> None:
    """Create nested mount targets as the account owner, never as the Docker daemon.

    Older cleanups omitted them, so Docker created empty root-owned directories
    when attaching per-game nested mounts. A later standalone CLI could then no
    longer create sessions. Repair only empty inaccessible directories; never
    remove another owner's recorded session data here. Call under account_lock.
    """
    for name in RUNTIME_DIRECTORIES:
        directory = account / name
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise AccountError(f"FreeHand {name} must be a regular directory, not a symlink.")
        try:
            if (directory.exists() and directory.stat().st_uid != os.getuid()
                    and not os.access(directory, os.R_OK | os.W_OK | os.X_OK)):
                directory.rmdir()  # Parent ownership permits removing an empty root-owned directory.
            directory.mkdir(mode=0o700, exist_ok=True)
        except OSError:
            raise AccountError(f"FreeHand {name} is not writable and could not be repaired safely. "
                               "Restore its ownership to the account's user before retrying; existing data was retained.") from None
        if not os.access(directory, os.R_OK | os.W_OK | os.X_OK):
            raise AccountError(f"FreeHand {name} is not writable by the account's user. "
                               "Restore its permissions before retrying.")


def clean(account: Path) -> None:
    """Delete noncredential state without replacing the account or credential files."""
    require_chatgpt_account(account)
    for entry in account.iterdir():
        if entry.name in PRESERVED:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    config = account / "config.json"
    with config.open("x", encoding="utf-8") as output:
        output.write(json.dumps(SAFE_SETTINGS, indent=2) + "\n")
    config.chmod(0o600)
    # Docker creates missing nested bind-mount targets as root. Preparing them
    # here keeps the next standalone preflight usable after a game container exits.
    ensure_runtime_directories(account)
    print(f"Account cleaned; native credentials and host identity preserved: {account}")


def positive_seconds(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a positive finite number") from None
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("timeout must be a positive finite number")
    return number


def callback_port(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be an integer between 1 and 65535") from None
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("port must be an integer between 1 and 65535")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage native FreeHand ChatGPT accounts in place.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "check", "clean"):
        command = commands.add_parser(name)
        command.add_argument("account", help="host directory mounted at " + DATA_PATH)
        command.add_argument("--lock-fd", type=int, help="inherit the controller-held account lock")
        command.add_argument("--image", help="use an existing compatible image (unused by offline cleanup)")
        command.add_argument("--timeout", type=positive_seconds, default=900 if name == "prepare" else 120)
        if name == "prepare":
            command.add_argument("--resume", action="store_true")
            command.add_argument("--port", type=callback_port, default=1455)
        elif name == "check":
            command.add_argument("--model", default=os.environ.get("FREEHAND_MODEL", DEFAULT_MODEL))
            command.add_argument("--effort", choices=EFFORTS, default="high")
    args = parser.parse_args()
    os.umask(0o077)

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        account = account_path(args.account)
        if args.image is not None and (not args.image or any(char.isspace() for char in args.image)):
            raise AccountError("The image name must be nonempty and contain no whitespace.", 2)
        if args.command == "check":
            live_command(args.model, args.effort)
        if args.command == "prepare":
            account.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        elif not account.is_dir():
            raise AccountError(f"Account directory does not exist: {account}")
        with account_lock(account, inherited_fd=args.lock_fd):
            shared_account_locks.ensure_account_not_in_use(account)
            if args.command == "prepare":
                if account.exists() and not args.resume:
                    raise AccountError("Account already exists. Use --resume to retry its ChatGPT login.")
            else:
                require_chatgpt_account(account)
            if args.command == "clean":
                clean(account)
            else:
                docker = Docker(args.image if args.image is not None else build_image(), args.timeout)
                if args.command == "prepare":
                    prepare(docker, account, args.port)
                else:
                    check(docker, account, args.model, args.effort)
    except (AccountError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return error.status if isinstance(error, AccountError) else 1
    except KeyboardInterrupt:
        print("Interrupted. Account data was retained; use --resume to retry a login.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
