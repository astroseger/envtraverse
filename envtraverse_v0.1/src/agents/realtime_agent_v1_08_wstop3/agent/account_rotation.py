"""Keep one Codex home per game and lend it one credential at a time."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil


def prepare_home(accounts: list[str]) -> Path:
    home = Path(os.environ["CODEX_HOME"])
    if not home.is_absolute() or home.name != ".active" or home.is_symlink():
        raise RuntimeError("Rotation requires a dedicated .active directory under the accounts mount")
    if os.path.lexists(home.parent / "active_account") or os.path.lexists(home / "auth.json"):
        raise RuntimeError("Previous rotation did not finish. Check active_account and .active/auth.json")
    for name in accounts:
        directory = home.parent / name
        if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) or name == "active_account"
                or directory.is_symlink() or not directory.is_dir()):
            raise RuntimeError(f"Invalid Codex account directory: {name!r}")
        require_auth(directory / "auth.json")

    # Only a fresh game resets the history. Recoveries reuse this same directory.
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(mode=0o700)
    shutil.copyfile(home.parent / accounts[0] / "config.toml", home / "config.toml")
    return home


def require_auth(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"Expected a regular credential file at {path}")


@contextmanager
def active_account(home: Path, name: str):
    marker = home.parent / "active_account"
    original = home.parent / name / "auth.json"
    active = home / "auth.json"
    require_auth(original)
    if os.path.lexists(active):
        raise FileExistsError(active)
    # Create the marker first and remove it last. A forced stop leaves the
    # owner visible even when the only current credential is in .active.
    with marker.open("x", encoding="utf-8") as output:
        output.write(name + "\n")
    try:
        original.rename(active)
    except OSError:
        marker.unlink()
        raise
    try:
        yield
    finally:
        # Codex may have replaced auth.json during a token refresh.
        require_auth(active)
        if os.path.lexists(original):
            raise FileExistsError(f"Refusing to overwrite {original}. Check {marker} before restarting")
        active.rename(original)
        marker.unlink()
