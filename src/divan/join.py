"""`divan join`: clone a corpus repo and register it in the user config.

The config is edited as text so comments and layout survive; the result is
re-parsed and compared with the old config before anything is written.
"""
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

from .config import DEFAULT_CONFIG, ConfigError

DEFAULT_HOME = "~/divan"
HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")


def default_name(url: str) -> str:
    base = re.split(r"[/:\\]", url.rstrip("/\\"))[-1]
    base = re.sub(r"\.git$", "", base)
    name = re.sub(r"[^\w.-]+", "-", base).strip("-.")
    if not name:
        raise ConfigError(f"cannot derive a corpus name from '{url}'; pass --name")
    return name


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _table_span(lines: list[str], table: str):
    """(header_index, end_index) of `[table]`, end exclusive; None if absent."""
    for i, ln in enumerate(lines):
        m = HEADER.match(ln)
        if m and not ln.lstrip().startswith("[[") and m.group(1).replace(" ", "") == table:
            j = i + 1
            while j < len(lines) and not HEADER.match(lines[j]):
                j += 1
            return i, j
    return None


def _array_end(text: str, start: int) -> int:
    """Index of the `]` closing the array whose `[` is at `start` (strings and comments aware)."""
    depth, i, n = 0, start, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            q = ch
            i += 1
            while i < n and text[i] != q:
                i += 2 if (q == '"' and text[i] == "\\") else 1
        elif ch == "#":
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ConfigError("unterminated array in config")


def _add_to_default_profile(text: str, name: str) -> str:
    lines = text.splitlines(keepends=True)
    span = _table_span([l.rstrip("\n") for l in lines], "profiles.default")
    if span is None:
        return text
    h, end = span
    for i in range(h + 1, end):
        m = re.match(r"^(\s*)corpora\s*=\s*\[", lines[i])
        if not m:
            continue
        offset = sum(len(l) for l in lines[:i]) + m.end() - 1
        close = _array_end(text, offset)
        inner = text[offset + 1:close]
        if "\n" in inner and not text[text.rfind("\n", 0, close) + 1:close].strip():
            # multi-line array, `]` on its own line: new element on its own line before it
            at = text.rfind("\n", 0, close) + 1
            prev = text[:at].rstrip("\n").rsplit("\n", 1)[-1]
            pad = re.match(r"\s*", prev).group(0) if prev.strip() not in ("", "[") else "  "
            if "#" not in prev and prev.strip() and not prev.rstrip().endswith(("[", ",")):
                head = text[:at].rstrip("\n") + ",\n"
            else:
                head = text[:at]
            return head + f"{pad}{_q(name)},\n" + text[at:]
        body = text[:close].rstrip()
        if inner.strip() == "":
            return text[:offset + 1] + _q(name) + text[close:]
        sep = " " if body.endswith(",") else ", "
        return body + sep + _q(name) + text[close:]
    lines.insert(h + 1, f"corpora = [{_q(name)}]\n")
    return "".join(lines)


def _add_author(text: str, author: str) -> str:
    lines = text.splitlines(keepends=True)
    span = _table_span([l.rstrip("\n") for l in lines], "vars")
    if span is None:
        sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        return text + sep + f"[vars]\nauthor = {_q(author)}\n"
    lines.insert(span[0] + 1, f"author = {_q(author)}\n")
    return "".join(lines)


def register(cfg: Path, name: str, path: Path, remote: str, author: str | None) -> list[str]:
    """Add the corpus (and default-profile entry, author) to the config; returns what changed."""
    text = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{cfg}: {e}") from e
    done = []
    new = text
    existing = before.get("corpora", {}).get(name)
    if existing is not None:
        if Path(os.path.expanduser(existing.get("path", ""))).resolve() != path.resolve():
            raise ConfigError(f"corpus '{name}' is already registered at {existing.get('path')}; "
                              "pass --name to register this one under another name")
    else:
        sep = "" if not new or new.endswith("\n\n") else ("\n" if new.endswith("\n") else "\n\n")
        new += sep + f"[corpora.{name}]\npath = {_q(str(path))}\nremote = {_q(remote)}\n"
        done.append("registered corpus")
    prof = before.get("profiles", {}).get("default")
    if prof is not None and name not in prof.get("corpora", []):
        new = _add_to_default_profile(new, name)
        done.append("added to profile 'default'")
    if author and "author" not in before.get("vars", {}):
        new = _add_author(new, author)
        done.append(f"set author = {author}")
    if new == text:
        return done
    try:
        after = tomllib.loads(new)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"could not edit {cfg} safely ({e}); add the corpus by hand") from e
    exp = json.loads(json.dumps(before))
    exp.setdefault("corpora", {}).setdefault(name, {"path": str(path), "remote": remote})
    if prof is not None and name not in prof.get("corpora", []):
        exp["profiles"]["default"].setdefault("corpora", []).append(name)
    if author and "author" not in before.get("vars", {}):
        exp.setdefault("vars", {})["author"] = author
    if after != exp:
        raise ConfigError(f"could not edit {cfg} safely; add the corpus by hand")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.with_name(cfg.name + f".{os.getpid()}.tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, cfg)
    return done


def _git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def join(url: str, path: str | None, name: str | None, author: str | None, env=os.environ) -> int:
    if url.startswith("-"):
        raise ConfigError("git URL must not start with '-'")
    name = name or default_name(url)
    if not re.fullmatch(r"[\w.-]+", name):
        raise ConfigError(f"corpus name '{name}' may only use letters, digits, '.', '_' and '-'")
    dest = Path(os.path.expanduser(path or f"{env.get('DIVAN_HOME', DEFAULT_HOME)}/{name}")).resolve()
    cfg = Path(os.path.expanduser(env.get("DIVAN_CONFIG", DEFAULT_CONFIG)))
    if (dest / ".git").exists():
        r = _git("remote", "get-url", "origin", cwd=dest)
        if r.returncode != 0 or r.stdout.strip() != url:
            raise ConfigError(f"{dest} is already a git repo with a different origin; pass --path")
        print(f"using existing clone at {dest}")
    elif dest.exists() and any(dest.iterdir()):
        raise ConfigError(f"{dest} exists and is not empty; pass --path")
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        r = _git("clone", "--", url, str(dest))
        if r.returncode != 0:
            raise ConfigError(f"git clone failed: {r.stderr.strip()}")
        print(f"cloned {url} to {dest}")
    done = register(cfg, name, dest, url, author)
    print(f"{name}: " + ("; ".join(done) if done else "already set up") + f"  (config: {cfg})")
    return 0
