"""Find git (or any program) without ever looking in the current folder.

A cloned corpus is untrusted, and on Windows both `shutil.which` and CreateProcess search the
current folder before PATH, so a `git.exe` inside a corpus would run when you work there. Only
absolute PATH entries are searched.
"""
import os

from .config import ConfigError

def find(name: str) -> str | None:
    """The absolute path of the first `name` on PATH, or None."""
    exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e] if os.name == "nt" else [""]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip('"')
        if not os.path.isabs(entry):
            continue
        for ext in exts:
            path = os.path.join(entry, name + ext)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def git_exe() -> str:
    path = find("git")
    if path is None:
        raise ConfigError("git was not found on PATH")
    return path
