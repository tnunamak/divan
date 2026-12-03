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
from .exe import git_exe
from .tomledit import q as _q, set_key, table_span as _table_span, write_checked, locked

DEFAULT_HOME = "~/divan"


def default_name(url: str) -> str:
    base = re.split(r"[/:\\]", url.rstrip("/\\"))[-1]
    base = re.sub(r"\.git$", "", base)
    name = re.sub(r"[^\w.-]+", "-", base).strip("-.")
    if not name:
        raise ConfigError(f"cannot derive a corpus name from '{url}'; pass --name")
    return name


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


def register(cfg: Path, name: str, path: Path, remote: str, author: str | None) -> list[str]:
    """Add the corpus (and default-profile entry, author) to the config; returns what changed."""
    with locked(cfg):
        return _register_locked(cfg, name, path, remote, author)


def _register_locked(cfg: Path, name: str, path: Path, remote: str, author: str | None) -> list[str]:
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
        key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else _q(name)
        new += sep + f"[corpora.{key}]\npath = {_q(str(path))}\nremote = {_q(remote)}\n"
        done.append("registered corpus")
    prof = before.get("profiles", {}).get("default")
    if prof is not None and name not in prof.get("corpora", []):
        new = _add_to_default_profile(new, name)
        done.append("added to profile 'default'")
    if author and "author" not in before.get("vars", {}):
        new = set_key(new, "vars", "author", _q(author))
        done.append(f"set author = {author}")
    if new == text:
        return done
    exp = json.loads(json.dumps(before))
    exp.setdefault("corpora", {}).setdefault(name, {"path": str(path), "remote": remote})
    if prof is not None and name not in prof.get("corpora", []):
        exp["profiles"]["default"].setdefault("corpora", []).append(name)
    if author and "author" not in before.get("vars", {}):
        exp.setdefault("vars", {})["author"] = author
    write_checked(cfg, text, new, exp)
    return done


def _git(*args, cwd=None, env=None):
    return subprocess.run([git_exe(), *args], cwd=cwd, capture_output=True, text=True, env=env)


_SCP = re.compile(r"^[\w.-]+@[\w][\w.-]*:(?!:)")


def check_url(url: str, allow_local: bool = False) -> None:
    """Only https and ssh, unless the person says --allow-local. Refused here,
    before git runs: `ext::`, `file://`, other transports and bare paths can
    execute commands or read local repositories."""
    if url.startswith("-") or "\n" in url or "\0" in url:
        raise ConfigError("git URL must not start with '-' or contain control characters")
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://([^/]*)", url)
    if m:
        scheme, host = m.group(1).lower(), m.group(2).rsplit("@", 1)[-1]
        if scheme in ("https", "ssh") and not host.startswith("-") and host:
            return
        if scheme == "file" and allow_local:
            return
        raise ConfigError(f"'{scheme}://' URLs are not allowed; use https or ssh"
                          + (" (or --allow-local for file://)" if scheme == "file" else ""))
    if _SCP.match(url):
        return
    if "::" in url.split("/", 1)[0]:
        raise ConfigError("remote-helper URLs (transport::address) are not allowed")
    if allow_local:
        return
    raise ConfigError("not an https or ssh git URL; local paths need --allow-local")


def clone_env(env, allow_local: bool) -> dict:
    """Environment and flags for a clone that cannot run hooks or use other transports."""
    e = dict(env)
    e["GIT_CONFIG_NOSYSTEM"] = "1"
    e["GIT_ALLOW_PROTOCOL"] = "https:ssh" + (":file" if allow_local else "")
    e["GIT_TERMINAL_PROMPT"] = "0"
    return e


def checkout_env(env) -> dict:
    """Environment for the checkout: no global or system git config at all, so no filter,
    smudge or hook defined there can run on files a corpus chooses."""
    e = dict(env)
    e["GIT_CONFIG_NOSYSTEM"] = "1"
    e["GIT_CONFIG_GLOBAL"] = os.devnull
    e.pop("GIT_CONFIG_COUNT", None)
    return e


def clone_flags(allow_local: bool) -> list[str]:
    flags = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
             "-c", "protocol.https.allow=always", "-c", "protocol.ssh.allow=always"]
    if allow_local:
        flags += ["-c", "protocol.file.allow=always"]
    return flags


def join(url: str, path: str | None, name: str | None, author: str | None, env=os.environ,
         allow_local: bool = False) -> int:
    check_url(url, allow_local)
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
        r = _git(*clone_flags(allow_local), "clone", "--no-checkout", "--template=", "--", url, str(dest),
                 env=clone_env(env, allow_local))
        if r.returncode != 0:
            raise ConfigError(f"git clone failed: {r.stderr.strip()}")
        # The clone used your git config (credential helpers). The checkout does not: a corpus's
        # .gitattributes could otherwise select a filter your global config defines.
        r = _git("-c", "core.hooksPath=/dev/null", "reset", "-q", "--hard", cwd=dest, env=checkout_env(env))
        if r.returncode != 0:
            raise ConfigError(f"git checkout failed: {r.stderr.strip()}")
        print(f"cloned {url} to {dest}")
    done = register(cfg, name, dest, url, author)
    print(f"{name}: " + ("; ".join(done) if done else "already set up") + f"  (config: {cfg})")
    return 0
