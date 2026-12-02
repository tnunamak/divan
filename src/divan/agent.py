"""`divan agent setup`: install divan's plugin into each detected agent through that agent's own CLI.

divan never writes an agent's settings files. It runs the agent's documented
plugin commands (marketplace add, plugin install) and nothing else.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .config import ConfigError

SOURCE = "tnunamak/divan"
SOURCE_URL = "https://github.com/tnunamak/divan"
PLUGIN = "divan@divan"
FALLBACK = f"npx skills add {SOURCE} -g"


CODEX_TRUST = ("IMPORTANT: Codex keeps the divan hooks inactive until you approve them. Open Codex, go to "
               "/hooks and trust the divan hooks. Until then the search-first and save-after checks do nothing "
               "in Codex (the skill still works).")


class Client:
    def __init__(self, name, binary, add, remove, note=""):
        self.name, self.binary, self.add, self.remove, self.note = name, binary, add, remove, note

    def cmd(self, *args):
        return [self.binary, *args]

    def installed(self) -> bool | None:
        """True/False from the agent's own listing; None when it cannot be read."""
        try:
            if self.name in ("claude", "antigravity"):
                r = subprocess.run(self.cmd("plugin", "list", "--json"), capture_output=True, text=True, timeout=30)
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
                     add=[["plugin", "marketplace", "add", SOURCE], ["plugin", "install", PLUGIN]],
                     remove=[["plugin", "uninstall", PLUGIN], ["plugin", "marketplace", "remove", "divan"]],
                     note="Start a new Claude Code session to load the hooks."),
    "codex": Client("codex", "codex",
                    add=[["plugin", "marketplace", "add", SOURCE], ["plugin", "add", PLUGIN]],
                    remove=[["plugin", "remove", PLUGIN], ["plugin", "marketplace", "remove", "divan"]],
                    note=CODEX_TRUST),
    "antigravity": Client("antigravity", "agy",
                          add=[["plugin", "install", SOURCE_URL]],
                          remove=[["plugin", "uninstall", "divan"]],
                          note="Start a new Antigravity session to load the hooks."),
}


def plan(remove: bool, only: list[str] | None) -> list[dict]:
    names = only or list(CLIENTS)
    out = []
    for n in names:
        c = CLIENTS[n]
        detected = shutil.which(c.binary) is not None
        inst = c.installed() if detected else None
        if not detected:
            action = "skip"
        elif remove:
            action = "remove" if inst is not False else "none"
        else:
            action = "none" if inst else "install"
        steps = c.remove if remove else c.add
        out.append({"name": n, "detected": detected, "installed": inst, "action": action,
                    "commands": [c.cmd(*s) for s in steps] if action in ("install", "remove") else [],
                    "notice": c.note})
    return out


def _run(cmd: list[str]) -> bool:
    print("$ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    text = (r.stdout + r.stderr).strip()
    if text:
        print("  " + text.replace("\n", "\n  "))
    return r.returncode == 0 or "already" in text.lower()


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
        elif x["action"] == "none":
            print(f"{x['name']}: already {'removed' if remove else 'set up'}")
    if not todo:
        if not remove:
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
        if input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    rc = 0
    for x in todo:
        ok = True
        for c in x["commands"]:
            if not _run(c):
                ok = False
                break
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
