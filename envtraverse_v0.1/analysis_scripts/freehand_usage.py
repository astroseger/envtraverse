"""Read FreeHand's native usage, including completed requests during a live run."""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import stat
import sys
from typing import NamedTuple


TOKEN_FIELDS = ("input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")
Readable = Callable[[Path], bool]


class Usage(NamedTuple):
    tokens: dict[str, int]
    model_calls: int


def native_tokens(value: object) -> dict[str, int]:
    """Cached input and reasoning output are already included in the totals."""
    if not isinstance(value, dict):
        raise ValueError("FreeHand usage must be an object")
    tokens = {}
    for field in TOKEN_FIELDS:
        count = value.get(field)
        if type(count) is not int or count < 0:
            raise ValueError(f"FreeHand {field} must be a non-negative integer")
        tokens[field] = count
    if tokens["cached_tokens"] + tokens["cache_write_tokens"] > tokens["input_tokens"]:
        raise ValueError("FreeHand cached input exceeds total input")
    if tokens["reasoning_tokens"] > tokens["output_tokens"]:
        raise ValueError("FreeHand reasoning output exceeds total output")
    return tokens


def _optional_file(path: Path, readable: Readable | None) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"FreeHand usage file must be a regular file, not a symlink: {path}")
    if readable is not None and not readable(path):
        raise FileNotFoundError(f"Token usage unavailable: {path}")
    return True


def _directory(path: Path) -> tuple[int, int]:
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"FreeHand usage directory must be a directory, not a symlink: {path}")
    return metadata.st_dev, metadata.st_ino


def _metadata_usage(path: Path, readable: Readable | None) -> Usage | None:
    if not _optional_file(path, readable):
        return None
    # FreeHand atomically replaces this file. Opening it gives one complete
    # version; disappearance after observing it is an error, not missing usage.
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        tokens = native_tokens(value)
        calls = value.get("model_calls")
        if type(calls) is not int or calls < 0:
            raise ValueError("model_calls must be a non-negative integer")
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"Invalid FreeHand usage metadata {path}: {exc}") from None
    return Usage(tokens, calls)


def _journal_usage(path: Path, readable: Readable | None) -> Usage | None:
    if not _optional_file(path, readable):
        return None
    calls: dict[int, dict[str, int]] = {}
    pending = b""
    number = 0
    with path.open("rb") as journal:
        # Bound work to the size seen on open, rather than following a growing
        # journal forever. The final write can be incomplete, including UTF-8.
        remaining = os.fstat(journal.fileno()).st_size
        while remaining:
            chunk = journal.read(min(remaining, 65536))
            if not chunk:
                raise OSError(f"FreeHand usage journal shrank while reading: {path}")
            remaining -= len(chunk)
            rows = (pending + chunk).split(b"\n")
            pending = rows.pop()
            for row in rows:
                number += 1
                try:
                    event = json.loads(row)
                    if not isinstance(event, dict):
                        raise ValueError("journal record must be an object")
                    if event.get("kind") != "model_call":
                        continue
                    request = event.get("request")
                    if type(request) is not int or request < 0:
                        raise ValueError("model-call request must be a non-negative integer")
                    tokens = native_tokens(event)
                    if request in calls and calls[request] != tokens:
                        raise ValueError("conflicting model-call usage for the same request")
                    calls[request] = tokens
                except (ValueError, UnicodeError) as exc:
                    raise ValueError(f"Invalid FreeHand usage journal {path}:{number}: {exc}") from None
    if pending:
        print(f"Warning: {path}: unfinished trailing record ignored; usage includes complete records only",
              file=sys.stderr)
    if not calls:
        return None
    return Usage({key: sum(call[key] for call in calls.values()) for key in TOKEN_FIELDS}, len(calls))


def _session_usage(directory: Path, readable: Readable | None) -> Usage | None:
    for name in (".state", "log"):
        child = directory / name
        try:
            _directory(child)
        except FileNotFoundError:
            pass  # A newly created session may not have runtime directories yet.
    meta = _metadata_usage(directory / ".state" / "meta.json", readable)
    journal = _journal_usage(directory / "log" / "journal.jsonl", readable)
    if journal is not None and (meta is None or journal.model_calls >= meta.model_calls):
        if meta is not None and any(journal.tokens[key] < meta.tokens[key] for key in TOKEN_FIELDS):
            raise ValueError(f"FreeHand journal counters regress from metadata: {directory}")
        return journal
    if meta is None:
        print(f"Warning: {directory}: no completed usage recorded yet; counting zero provisionally", file=sys.stderr)
    return meta


def read_game_usage(sessions_dir: Path, *, readable: Readable | None = None) -> dict[str, int]:
    """Sum each native session once without locks, snapshots, or file writes.

    Journal records cover completed responses and can be newer than metadata
    while a tool runs. A trailing unfinished record is deferred; corrupt complete
    records remain errors. New sessions without recorded usage contribute zero
    provisionally. Counts exclude requests whose usage has not been persisted.

    Sessions are listed once; newly created sessions appear on the next read.
    This is an observation during a scan, not an atomic view of every
    concurrently running session. Missing or disappearing observed data errors
    are never converted to zero. ``readable`` applies to existing native files.
    """
    root_identity = _directory(sessions_dir)
    sessions: dict[str, Usage | None] = {}
    identities: dict[Path, tuple[int, int]] = {}
    for directory in sorted(sessions_dir.iterdir()):
        # Files in the sessions root are not sessions; symlinks are never
        # followed, including broken ones. A vanished listed entry errors.
        metadata = directory.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(f"FreeHand session must not be a symlink: {directory}")
        if not stat.S_ISDIR(metadata.st_mode):
            continue
        identities[directory] = (metadata.st_dev, metadata.st_ino)
        sessions[directory.name] = _session_usage(directory, readable)
    if _directory(sessions_dir) != root_identity:
        raise OSError(f"FreeHand sessions directory changed while reading: {sessions_dir}")
    for directory, identity in identities.items():
        if _directory(directory) != identity:
            raise OSError(f"FreeHand session changed while reading: {directory}")
    summed = {key: sum(item.tokens[key] for item in sessions.values() if item is not None) for key in TOKEN_FIELDS}
    return {"input_tokens": summed["input_tokens"], "cached_input_tokens": summed["cached_tokens"],
            "output_tokens": summed["output_tokens"]}
