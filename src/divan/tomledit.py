"""Text-level TOML edits that keep the rest of the file exactly as it was."""
import contextlib
import json
import os
import re
import time
import tomllib
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from .config import ConfigError

HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def q(s: str) -> str:
    """A TOML basic string."""
    return json.dumps(s, ensure_ascii=False)


def table_span(lines: list[str], table: str):
    """(header_index, end_index) of `[table]`, end exclusive; None if absent."""
    for i, ln in enumerate(lines):
        m = HEADER.match(ln)
        if m and not ln.lstrip().startswith("[[") and m.group(1).replace(" ", "") == table:
            j = i + 1
            while j < len(lines) and not HEADER.match(lines[j]):
                j += 1
            return i, j
    return None


def set_key(text: str, table: str, key: str, literal: str) -> str:
    """Set `key = literal` inside `[table]`: replace the value in place (keeping any trailing
    comment), else add the key under the table header, else append the table."""
    lines = text.splitlines(keepends=True)
    span = table_span([l.rstrip("\n") for l in lines], table)
    if span is None:
        sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        return text + sep + f"[{table}]\n{key} = {literal}\n"
    h, end = span
    pat = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^#\n]*?)(\s*(?:#.*)?)$")
    for i in range(h + 1, end):
        body = lines[i].rstrip("\n")
        m = pat.match(body)
        if m:
            nl = "\n" if lines[i].endswith("\n") else ""
            lines[i] = f"{m.group(1)}{literal}{m.group(3) if m.group(3).strip() else ''}{nl}"
            return "".join(lines)
    if not lines[h].endswith("\n"):
        lines[h] += "\n"
    lines.insert(h + 1, f"{key} = {literal}\n")
    return "".join(lines)


def resolve_config(path: Path) -> Path:
    """The file to lock and edit for `path`. A symlink (e.g. a config stowed from a dotfiles
    repo) resolves to its target, which must exist: a dangling or looping link is refused
    rather than creating a config wherever it points. A missing plain path is fine."""
    path = Path(path)
    if not path.is_symlink():
        return path
    try:
        target = Path(os.path.realpath(path, strict=True))
    except (OSError, RuntimeError) as e:
        raise ConfigError(f"{path} is a symlink to a missing or looping target; fix or remove the link") from e
    if not target.is_file():
        raise ConfigError(f"{path} links to {target}, which is not a file; fix or remove the link")
    return target


@contextlib.contextmanager
def locked(path: Path, timeout: float | None = None):
    """Hold an exclusive lock on a sidecar file while a config is read, edited and
    written, so two divan processes cannot both edit the same original text.
    With `timeout` (seconds), give up with a ConfigError instead of waiting forever.
    A symlinked config (e.g. managed by stow) is locked and edited at its target."""
    path = resolve_config(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a+b") as lk:
        if fcntl is not None:
            if timeout is None:
                fcntl.flock(lk, fcntl.LOCK_EX)
            else:
                deadline = time.monotonic() + timeout
                while True:
                    try:
                        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() > deadline:
                            raise ConfigError(f"another divan process is holding {path.name}.lock; "
                                              f"waited {timeout:g}s. Try again when it finishes") from None
                        time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)
        else:
            lk.seek(0)
            if lk.tell() == 0:
                lk.write(b"\0")
                lk.flush()
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                lk.seek(0)
                try:
                    msvcrt.locking(lk.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if deadline is not None and time.monotonic() > deadline:
                        raise ConfigError(f"another divan process is holding {path.name}.lock; "
                                          f"waited {timeout:g}s. Try again when it finishes") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                lk.seek(0)
                msvcrt.locking(lk.fileno(), msvcrt.LK_UNLCK, 1)


def write_checked(path: Path, old: str, new: str, expected: dict) -> None:
    """Write `new` only if it parses to exactly `expected` and the file still holds
    `old` (the text the edit was computed from); atomic replace. Call inside `locked`.
    A symlink is followed, so the link itself survives the edit."""
    path = resolve_config(path)
    current = path.read_text(encoding="utf-8") if path.is_file() else ""
    if current != old:
        raise ConfigError(f"{path} changed while it was being edited; nothing was written, try again")
    try:
        after = tomllib.loads(new)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"could not edit {path} safely ({e}); edit it by hand") from e
    if after != expected:
        raise ConfigError(f"could not edit {path} safely; edit it by hand")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, path)
