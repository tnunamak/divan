"""Text-level TOML edits that keep the rest of the file exactly as it was."""
import json
import os
import re
import tomllib
from pathlib import Path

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


def write_checked(path: Path, old: str, new: str, expected: dict) -> None:
    """Write `new` only if it parses to exactly `expected`; atomic replace."""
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
