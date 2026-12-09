"""`divan agent setup`: install divan's plugin into each detected agent through that agent's own CLI.

divan never writes an agent's settings files. It runs the agent's documented
plugin commands (marketplace add, plugin install) and nothing else.
"""
import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .config import ConfigError
from .exe import find
from .tomledit import locked

SOURCE = "tnunamak/divan"
SOURCE_URL = "https://github.com/tnunamak/divan"
PLUGIN = "divan@divan"
FALLBACK = f"npx skills add {SOURCE} -g"


CODEX_TRUST = ("IMPORTANT: Codex keeps the divan hooks inactive until you approve them. Open Codex, go to "
               "/hooks and trust the divan hooks. Until then the search-first and save-after checks do nothing "
               "in Codex (the skill still works).")


def owned_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "divan" / "agent-setup.json"


def read_owned() -> dict:
    """What `divan agent setup` itself added, per agent: {"claude": ["marketplace", "plugin"]}."""
    try:
        d = json.loads(owned_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


LOCK_TIMEOUT = 120.0  # seconds a second setup waits for the first (DIVAN_SETUP_LOCK_TIMEOUT overrides)


def _write_locked(change) -> None:
    p = owned_path()
    d = read_owned()
    if not change(d):
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1))
    os.replace(tmp, p)


def _update_owned(change, held: bool = False) -> bool:
    """Read, change and write the ownership record. Unless the caller already holds the ledger lock
    (`held`), take it for this update. False if the record could not be written."""
    try:
        if held:
            _write_locked(change)
        else:
            with locked(owned_path()):
                _write_locked(change)
        return True
    except OSError:
        return False


def mark_owned(client: str, kind: str, held: bool = False) -> bool:
    def add(d):
        if kind in d.get(client, []):
            return False
        d[client] = [*d.get(client, []), kind]
        return True
    return _update_owned(add, held)


def unmark_owned(client: str, kind: str, held: bool = False) -> bool:
    def drop(d):
        if kind not in d.get(client, []):
            return False
        d[client] = [k for k in d[client] if k != kind]
        if not d[client]:
            del d[client]
        return True
    return _update_owned(drop, held)


class Client:
    """`add` and `remove` are lists of (kind, args); kind is "marketplace" or "plugin"."""
    def __init__(self, name, binary, add, remove, note=""):
        self.name, self.binary, self.add, self.remove, self.note = name, binary, add, remove, note

    def cmd(self, *args: str) -> list[str] | None:
        binary = find(self.binary)
        return [binary, *args] if binary is not None else None

    def installed(self) -> bool | None:
        """True/False from the agent's own listing; None when it cannot be read."""
        try:
            if self.name in ("claude", "antigravity"):
                cmd = self.cmd("plugin", "list", "--json")
                if cmd is None:
                    return None
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    return False
                key, want = ("id", PLUGIN) if self.name == "claude" else ("name", "divan")
                return any(p.get(key) == want for p in json.loads(r.stdout))
            # `codex plugin list` queries remote marketplaces and can hang for minutes offline,
            # so read the install cache instead (a read, never a write).
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            return (home / "plugins" / "cache" / "divan" / "divan").is_dir()
        except (OSError, ValueError, subprocess.SubprocessError):
            return None


CLIENTS = {
    "claude": Client("claude", "claude",
                     add=[("marketplace", ["plugin", "marketplace", "add", SOURCE]), ("plugin", ["plugin", "install", PLUGIN])],
                     remove=[("plugin", ["plugin", "uninstall", PLUGIN]),
                             ("marketplace", ["plugin", "marketplace", "remove", "divan"])],
                     note="Start a new Claude Code session to load the hooks."),
    "codex": Client("codex", "codex",
                    add=[("marketplace", ["plugin", "marketplace", "add", SOURCE]), ("plugin", ["plugin", "add", PLUGIN])],
                    remove=[("plugin", ["plugin", "remove", PLUGIN]),
                            ("marketplace", ["plugin", "marketplace", "remove", "divan"])],
                    note=CODEX_TRUST),
    "antigravity": Client("antigravity", "agy",
                          add=[("plugin", ["plugin", "install", SOURCE_URL])],
                          remove=[("plugin", ["plugin", "uninstall", "divan"])],
                          note="Start a new Antigravity session to load the hooks."),
}


def remove_steps(c: Client, inst, owned: dict) -> list[tuple[str, list[str]]]:
    """Undo only what divan's own setup added, from its ownership record. A plugin or
    marketplace you installed yourself is left alone."""
    mine = owned.get(c.name, [])
    return [(k, a) for k, a in c.remove if k in mine]


def plan(remove: bool, only: list[str] | None) -> list[dict]:
    names = only or list(CLIENTS)
    owned = read_owned()
    out = []
    for n in names:
        c = CLIENTS[n]
        command_prefix = c.cmd()
        detected = command_prefix is not None
        inst = c.installed() if detected else None
        steps = remove_steps(c, inst, owned) if remove else c.add
        if not detected:
            action = "skip"
        elif remove:
            action = "remove" if steps else "none"
        else:
            action = "none" if inst else "install"
        out.append({"name": n, "detected": detected, "installed": inst, "action": action,
                    "commands": [[*command_prefix, *a] for _, a in steps]
                    if command_prefix is not None and action in ("install", "remove") else [],
                    "kinds": [k for k, _ in steps] if action in ("install", "remove") else [],
                    "notice": c.note})
    return out


# What each agent's CLI prints, with a non-zero exit, when the thing is already there.
ALREADY = {
    "claude": re.compile(r"already (?:exists|installed|added|configured|declared|registered)", re.I),
    "codex": re.compile(r"already (?:exists|installed|added|configured|registered)", re.I),
    "antigravity": re.compile(r"already (?:exists|installed|added|registered)", re.I),
}


def _run(cmd: list[str], client: str) -> tuple[bool, bool]:
    """(succeeded, divan_did_it). Exit 0 with no mention of "already" is divan's doing. Anything
    ambiguous (exit 0 that says "already", or a client-specific "already there" reply) counts as
    success but is not recorded as ours, so --remove will not undo it."""
    print("$ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    text = (r.stdout + r.stderr).strip()
    if text:
        print("  " + text.replace("\n", "\n  "))
    mentions = "already" in text.lower()
    if r.returncode == 0:
        return True, not mentions
    return bool(ALREADY[client].search(text)), False


@contextlib.contextmanager
def _setup_lock(timeout: float):
    """The run-wide ledger lock. If it cannot be taken, stop before any agent CLI call: setup never
    acts (and never writes the record as if it held the lock) without it. A timeout is an error too."""
    cm = locked(owned_path(), timeout=timeout)
    try:
        cm.__enter__()
    except OSError as e:
        raise ConfigError(f"divan could not lock its state folder {owned_path().parent}: {e}; "
                          "nothing was changed") from e
    try:
        yield
    finally:
        cm.__exit__(None, None, None)


def _repair_state_dir() -> None:
    from .hooks import state_dir_check
    msg = state_dir_check(fix=True)
    if msg:
        print(msg)


def setup(status: bool, as_json: bool, client: list[str] | None, yes: bool, remove: bool) -> int:
    for n in client or []:
        if n not in CLIENTS:
            raise ConfigError(f"unknown client '{n}' (choose from {', '.join(CLIENTS)})")
    p = plan(remove, client)
    if client:
        missing = [x["name"] for x in p if not x["detected"]]
        if missing:
            raise ConfigError(f"{', '.join(missing)} not found on PATH")
    if as_json:
        print(json.dumps({"source": SOURCE, "plugin": PLUGIN, "remove": remove, "clients": p,
                          "fallback": None if remove else FALLBACK}, indent=2))
        return 0
    if status:
        for x in p:
            state = ("not installed on this machine" if not x["detected"]
                     else "unknown" if x["installed"] is None
                     else "divan plugin installed" if x["installed"] else "divan plugin not installed")
            print(f"{x['name']}: {state}")
            if x["installed"] and CLIENTS[x["name"]].name == "codex":
                print("  " + CODEX_TRUST.replace("Codex keeps the divan hooks inactive until you approve them.",
                                                 "Unless you already did, Codex keeps the divan hooks inactive until you approve them.", 1))
        return 0
    todo = [x for x in p if x["action"] in ("install", "remove")]
    for x in p:
        if x["action"] == "skip":
            print(f"{x['name']}: not installed on this machine, skipped")
        elif x["action"] == "none" and remove and x["installed"]:
            print(f"{x['name']}: the divan plugin was not installed by `divan agent setup`; left alone")
        elif x["action"] == "none":
            print(f"{x['name']}: already {'removed' if remove else 'set up'}")
    if not todo:
        if not remove:
            _repair_state_dir()
            print(f"Other agents: {FALLBACK}   (installs the skill only)")
        return 0
    print("This runs each agent's own plugin commands:")
    for x in todo:
        for c in x["commands"]:
            print("  " + " ".join(c))
    if not yes:
        if not sys.stdin.isatty():
            print("Not a terminal: re-run with -y to go ahead.", file=sys.stderr)
            return 1
        try:
            reply = input("Go ahead? [y/N] ")
        except EOFError:
            print("Not a terminal: re-run with -y to go ahead.", file=sys.stderr)
            return 1
        if reply.strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    # One exclusive lock for the whole run, from reading the ledger through every agent CLI call to
    # the last ledger write; a second concurrent run waits here. Plan again under the lock, since
    # the ledger and the agents may have changed while we waited or asked.
    if not remove:
        _repair_state_dir()
    timeout = float(os.environ.get("DIVAN_SETUP_LOCK_TIMEOUT") or LOCK_TIMEOUT)
    with _setup_lock(timeout):
        todo = [x for x in plan(remove, client) if x["action"] in ("install", "remove")]
        return _execute(todo, remove)


def _execute(todo: list[dict], remove: bool) -> int:
    rc = 0
    for x in todo:
        ok = True
        for kind, c in zip(x["kinds"], x["commands"]):
            good, did = _run(c, x["name"])
            if not good:
                ok = False
                break
            if remove:
                if not unmark_owned(x["name"], kind, held=True):
                    print(f"divan could not update its record after removing {x['name']} {kind}", file=sys.stderr)
            elif did and not mark_owned(x["name"], kind, held=True):  # recorded at once, so a later failure still leaves a trail
                print(f"divan could not record that it installed {x['name']} {kind}; `--remove` will leave it",
                      file=sys.stderr)
        if ok:
            print(f"{x['name']}: {'removed' if remove else 'installed'}.")
            if not remove and CLIENTS[x["name"]].note:
                print("  " + CLIENTS[x["name"]].note)
        else:
            print(f"{x['name']}: failed (see above)", file=sys.stderr)
            rc = 1
    if not remove:
        print(f"Other agents: {FALLBACK}   (installs the skill only)")
    return rc
